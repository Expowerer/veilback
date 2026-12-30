"""An administrator sees and manages only the cycles they created or were added to (0207). The rule is one database
function, `administers(actor, cycle)`; this module is the one place the web app asks it.

`ROUTES` says for every route that takes a cycle what the administrator right is worth there, and `gate` (an app-wide
dependency) answers 404 before the route runs, the same answer as for a cycle that does not exist. A test fails when a
route takes a cycle and is not listed. Pages that LIST cycles pass their rows through `only`."""
import uuid

from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool

from veilback.core import trial
from veilback.i18n import tr
from veilback.web.security import SAFE_METHODS

ADMIN = "surveys_admin"
HR = "surveys_hr"
PULSE = "surveys_pulse"
RIGHTS = frozenset({ADMIN, PULSE})  # the administrator rights; `administers` asks for the one of the cycle's kind (0285)

# What a route is. A frozenset: the administrator right opens the route only for the person's own cycles; a holder of one
# of the named other rights passes without that check (the route's own check then decides).
MINE = frozenset()                                  # only the administrator right opens it
HR_TOO = frozenset({HR})
HR_EXEC_TOO = frozenset({HR, "surveys_exec"})
OPEN = "open"        # the administrator right opens nothing here (the person, recipients, managers, key holders, HR)
SCREEN = "screen"    # the screen asks by itself

_C = "/app/admin/cycles/{cycle_id}"
_M = "/app/admin/manage/{cycle_id}"
_W = "/app/pulse/waves/{cycle_id}"
_P = "/app/admin/progress/{cycle_id}"
_R = "/app/reports/{cycle_id}/{report_key}"
ROUTES = {
    **{_C + tail: MINE for tail in (
        "", "/archive", "/preview", "/participants", "/guest", "/close", "/notify-closed", "/launch", "/copy", "/copied",
        "/questions", "/questions/preview", "/questions/add", "/questions/from", "/questions.json", "/guest-invite",
        "/guest-revoke", "/add-people", "/people", "/report-blocks", "/report-topics", "/access")},
    **{_M + tail: MINE for tail in ("/rename", "/cancel", "/delete", "/delete-finished", "/report-access")},
    _C + "/reports": HR_TOO,                        # the states of the reports: names, no figure
    _M: HR_TOO, _M + "/deadline": HR_TOO,        # HR extends the deadline of any cycle (0197)
    _C + "/administrators": SCREEN,
    _C + "/team-intro": SCREEN,                     # administrators of the cycle and its HR (team_report screen)
    _C + "/administrators/add": SCREEN,
    _C + "/administrators/remove": SCREEN,
    _C + "/administrators/take": SCREEN,
    "/app/admin/trial": OPEN,                       # start on yourself: the route asks for the right and the owner
    "/app/admin/trial/{cycle_id}": SCREEN,
    "/app/admin/trial/{cycle_id}/{step}": SCREEN,
    "/app/admin/templates": MINE,                   # ?cycle= and the form field: saving a template from a cycle
    "/app/admin/templates/{template_id}/delete": MINE,  # the form names the cycle of the page to go back to
    "/app/admin/cycles": OPEN,                      # the list (rows pass `only`) and a new cycle, the creator's own
    "/app/admin/progress": HR_TOO, _P: HR_TOO, _P + "/remind": HR_TOO, _P + "/fake-fill": HR_TOO,
    _P + "/fake-fill-others": HR_TOO,
    _P + "/participation": OPEN,                    # the HR list of the cycle only (0206), asked by the route
    _W: HR_TOO, _W + "/remind": HR_TOO, _W + "/results": HR_TOO, _W + "/results.csv": HR_TOO,
    _W + "/launch": MINE, _W + "/close": MINE, _W + "/fake-fill": MINE,
    "/app/pulse/series/{series_id}": OPEN,          # a series is not a cycle: its page lists the reader's waves only
    "/app/pulse/series/{series_id}/waves": OPEN,    # a new wave, the creator's own
    "/app/admin/manage/series/{series_id}": MINE,   # manage / delete a series: all its waves
    "/app/admin/manage/series/{series_id}/delete": MINE,
    "/app/unlock/{cycle_id}/open": MINE, "/app/unlock/{cycle_id}/cancel": MINE, "/app/unlock/{cycle_id}/test-keys": MINE,
    "/app/unlock/{cycle_id}/window": OPEN, "/app/unlock/{cycle_id}/share": OPEN,      # seated holders (never an admin)
    "/app/results": HR_EXEC_TOO, "/app/results/calibrate": HR_TOO, "/app/results/access": HR_TOO,
    "/app/results/release": HR_TOO,
    "/app/results/check": HR_TOO, "/app/results/export.csv": HR_TOO,
    "/app/results/report-access": HR_TOO,               # HR closes one report (0310)
    "/app/heatmap": HR_EXEC_TOO, "/app/heatmap/potential": HR_TOO,
    "/app/admin/support": HR_TOO, "/app/admin/support/search": HR_TOO, "/app/reviews/submitted": OPEN, "/app/admin/support/reissue-wave": HR_TOO, "/app/admin/support/reissue": HR_TOO,
    "/app/admin/support/done": HR_TOO,
    "/app/nominate": SCREEN, "/app/nominate/add": SCREEN, "/app/nominate/decide": SCREEN, "/app/nominate/confirm": SCREEN,
    "/app/nominate/approve-list": SCREEN, "/app/nominate/open": MINE,
    "/app/nominate/pick": SCREEN, "/app/nominate/late-add": SCREEN, "/app/nominate/late-decide": SCREEN,
    "/app/form-changes": SCREEN, "/app/form-changes/ask": SCREEN, "/app/form-changes/decide": SCREEN,
    "/app/form-changes/undo/ask": SCREEN, "/app/form-changes/undo/decide": SCREEN,
    "/app/cycle-stop/{cycle_id}/ask": SCREEN, "/app/cycle-stop/{cycle_id}/decide": SCREEN,  # 0350: HR list, security
    "/app/cycle-stop/{cycle_id}/copy": SCREEN,                                         # HR list of a stopped cycle
    **{path: OPEN for path in (
        "/app/", "/app/signin", "/app/team", "/app/team/report", "/app/pulse", "/app/reports", "/app/shared/{share_id}",
        _R, _R + "/ack", _R + "/share", _R + "/share/{share_id}/withdraw", _R + "/check", _R + "/recommendations", _R + "/followup-tips",
        _R + "/own-share", _R + "/own-share/{share_id}/withdraw", "/app/own-shared/{share_id}", "/app/own-shared/{share_id}/live",
        "/app/own-shared/{share_id}/export.csv", "/app/own-shared/{share_id}/print", "/app/report-files/{cycle_id}",
        _R + "/problem",  # 0311
        *("/app/comparison/" + x for x in ("open", "rate", "readers/add", "readers/remove", "delete")),  # 0334
        _R + "/meeting-link", _R + "/meeting-confirm", _R + "/print", _R + "/export.csv",
        "/app/cycles/{cycle_id}/done", "/app/cycles/{cycle_id}/keys", "/app/cycles/{cycle_id}/ballots",
        "/app/cycles/{cycle_id}/receipts", "/app/reviews", "/app/reviews/a/{handle}", "/app/reviews/a/{handle}/decline",
        "/app/reviews/a/{handle}/take-back", "/app/reviews/{cycle_id}/hpke-key",
        "/app/pulse/answer/{cycle_id}", "/app/pulse/answer/{cycle_id}/keys", "/app/pulse/answer/{cycle_id}/ballot",
        "/app/holder/code/{cycle_id}/keys", "/app/holder/code/{cycle_id}/announced",
        "/app/guest/i/enter", "/app/guest/i/verify", "/app/guest/form", "/app/guest/keys", "/app/guest/hpke-key",
        "/app/guest/ballots", "/app/guest/done")},
}
_FIELDS = ("cycle", "source")        # query and form fields that carry a cycle id
CREATES = frozenset({"/app/admin/cycles", _C + "/copy", "/app/admin/templates/{template_id}/use", "/app/pulse/series",
                     "/app/pulse/series/{series_id}/waves", "/app/admin/trial"})  # the POSTs that make a cycle (0207)
NO_PERSON = "Створити цикл може лише людина, яка є в довіднику. Вашого запису там немає."


def reader(request: Request) -> str:
    """The address the page is rendered for (after `signed_in_email`): the viewed one while viewing as someone."""
    noted = getattr(request.state, "reader", None)  # what the screen's own dependency was given by `signed_in_email`
    return noted or (getattr(request.state, "view_as", None) or {}).get("email") or request.session.get("email") or ""


def administers(conn, actor, cycle_id) -> bool:
    return bool(conn.execute("SELECT administers(%s, %s) AS ok", (actor, cycle_id)).fetchone()["ok"])


def administered(conn, actor) -> set:
    """The ids of the cycles the person administers."""
    return {r["id"] for r in conn.execute("SELECT id FROM cycle WHERE administers(%s, id)", (actor,)).fetchall()}


def hidden_draft(conn, cycle_id, cycle, actor) -> bool:
    """Another right (HR, executive) reaches a cycle from its launch on: a draft is its administrators' alone, and a
    page that answers HR says «not found» to everybody else."""
    return cycle.get("status") == "draft" and not administers(conn, actor, cycle_id)


def limited(scopes, also=MINE) -> bool:
    """This reader reaches cycles here through the administrator right alone."""
    return bool(RIGHTS & set(scopes)) and not set(scopes) & also


def only(conn, actor, scopes, rows, also=MINE, key="id") -> list:
    """`rows` without the cycles of other administrators, for a reader who has no other right to them."""
    rows = list(rows)
    if not rows or not limited(scopes, also):
        return rows
    mine = administered(conn, actor)
    return [r for r in rows if r[key] in mine]


def series_waves(conn, series_id) -> list:
    return [r["cycle_id"] for r in conn.execute("SELECT cycle_id FROM pulse_wave WHERE series_id = %s", (series_id,)).fetchall()]


def without_administrator(conn) -> list:
    """The cycles nobody administers any more: name and id, nothing else."""
    return conn.execute("SELECT id, name FROM cycle WHERE trial_owner IS NULL AND cycle_without_administrator(id) ORDER BY name, id").fetchall()


def trial_owners(conn, cycles) -> list:
    """The owners of the trial cycles (0231) among these ids."""
    return [r["trial_owner"] for r in conn.execute(
        "SELECT trial_owner FROM cycle WHERE id = ANY(%s) AND trial_owner IS NOT NULL", (cycles,)).fetchall()]


def creator_key(conn, email) -> str | None:
    """The person_key to store as `created_by` for the person at this address."""
    row = conn.execute("SELECT person_key FROM directory WHERE lower(work_email) = lower(%s)", (email,)).fetchone()
    return row["person_key"] if row else None


def _uuid(value):
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


async def referenced(request: Request) -> tuple[list, list]:
    """(cycle ids, series ids) this request names, in the path, the query or a form."""
    cycles = [request.path_params.get("cycle_id"), *(request.query_params.get(f) for f in _FIELDS)]
    if request.method not in SAFE_METHODS:  # the framework says what a form is, as for the route itself, never a header
        form = await request.form()
        cycles += [form.get(f) for f in _FIELDS]
    series = [request.path_params.get("series_id")]
    return ([i for i in map(_uuid, filter(None, cycles)) if i], [i for i in map(_uuid, filter(None, series)) if i])


def gate(connect, identity, repo):
    """The app-wide dependency. `identity(request, conn)` = the address the page is rendered for, or None."""
    def trial_check(request, path, cycles):
        """A trial cycle (0231) exists for its owner only, whatever other right the reader has, and only on the pages of
        `trial.route_allowed`; everywhere else it is not found. With SURVEYS_TRIAL off its own screen still asks here and
        answers for itself (screens/trial.py: removal only)."""
        with connect() as conn:
            owners = trial_owners(conn, cycles)
            if not owners:
                return
            email = identity(request, conn)
            if email is None:
                return            # the route's own sign-in answers
            key = creator_key(conn, email)
            if not trial.route_allowed(path) or any(o != key for o in owners):
                raise HTTPException(status_code=404)
            request.state.trial = True

    def check(request, rule, cycles, series):
        with connect() as conn:
            email = identity(request, conn)
            scopes = None if email is None else repo.get_scopes(conn, email)
            if email is None or not limited(scopes, rule):
                return            # the route's own checks answer
            request.state.scopes = scopes  # a refusal below still draws this person's menu
            for series_id in series:
                cycles = cycles + series_waves(conn, series_id)
            if not all(administers(conn, email, c) for c in cycles):
                raise HTTPException(status_code=404)

    def creator(request):
        with connect() as conn:
            email = identity(request, conn)
            if email is not None and RIGHTS & set(repo.get_scopes(conn, email)) and not creator_key(conn, email):
                raise HTTPException(status_code=403, detail=tr(NO_PERSON))

    async def dependency(request: Request) -> None:
        path = getattr(request.scope.get("route"), "path", None)
        if request.method == "POST" and path in CREATES:
            await run_in_threadpool(creator, request)
        rule = ROUTES.get(path)
        if rule is None:
            return
        cycles, series = await referenced(request)
        if cycles:
            await run_in_threadpool(trial_check, request, path, cycles)
        if not isinstance(rule, frozenset):
            return
        if cycles or series:
            await run_in_threadpool(check, request, rule, cycles, series)

    return dependency
