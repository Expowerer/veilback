"""Progress screen (mock «Прогрес», HR admin): who has finished their forms in a cycle. Participation facts only:
done flags (G5) and ballot counts per person; never an answer, never a link from an answer to a person. The
admin scope (R1) opens it. Server-rendered, no script (W5); bar widths are classes because the CSP forbids inline
style."""
import uuid
from datetime import datetime, timezone

from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from veilback.i18n import tr
from veilback.web import dev_fake_fill, labels, launch_jobs, repo_progress
from veilback.web.screens import shell
from veilback.web.screens.holder_code import announce_state
from veilback.web.screens.shell import templates
from veilback.core.rounding import round_half_up

SCOPES = {"surveys_admin", "surveys_hr"}  # Q1: the mock is the HR view; R1 gives progress to surveys_hr
MAX_ROWS = 300
STATUS = {"done": ("ok", "Завершив"), "part": ("warn", "В процесі"), "none": ("bad", "Не почав")}
# L4: exact statuses exist only once the cycle has ended, so an unfinished person is closed, not pending
CLOSED_STATUS = {"done": STATUS["done"], "part": ("warn", "Закрито, частково"), "none": ("bad", "Закрито без відповіді")}


def initials(name: str) -> str:
    return shell.name_initials(name)


def band(pct: int) -> tuple[str, str]:
    """N8: coarse completion band while a cycle is launched: (label, bar class). Never a number inside a band."""
    if pct <= 0:
        return "0%", "w0"
    if pct >= 100:
        return "100%", "w100"
    return ("1-49%", "w25") if pct < 50 else ("50-99%", "w75")


def small_count(n: int) -> str:
    """N8: a count of people, coarse while launched: no exact number below 5."""
    return "0" if n == 0 else "1-4" if n < 5 else "5+"


def percent(done: int, total: int) -> int:
    """Half-up percentage (A4: 1 of 8 = 13%, not Python's half-even 12%); below 100% of the work never shows 100%."""
    if not total:
        return 0
    pct = int(round_half_up(100 * done / total, 0))
    return pct if done >= total else min(pct, 99)


def build(rows, exact: bool = False) -> dict:
    """Tiles + table rows from `reviewer_rows`. Participation of a person = done forms / approved forms.
    `exact=False` (cycle still launched, N8/Q9): only the overall band and the coarse not-started count; NO per-person
    status, band or bar (a per-person chip would show who has submitted and when). Exact only after close."""
    people = []
    for r in rows:
        assigned, done = r["assigned"], r["done"]
        pct = percent(done, assigned)
        state = "done" if assigned and done >= assigned else "none" if done == 0 else "part"
        person = {"name": r["name"], "initials": initials(r["name"]), "team": r["department"] or "-",
                  "left": bool(r.get("left_company")),
                  "pct": None, "label": None, "wcls": None, "full": False, "issued": None, "assigned": None,
                  "chip": None, "status": None}
        if exact:
            person.update(pct=pct, label=f"{pct}%", wcls=f"w{100 if pct == 100 else min(95, 5 * round(pct / 5))}",
                          full=state == "done", issued=r["issued"], assigned=assigned,
                          chip=CLOSED_STATUS[state][0], status=tr(CLOSED_STATUS[state][1]))
        people.append(person)
    total = sum(r["assigned"] for r in rows)
    done_all = sum(r["done"] for r in rows)
    overall = percent(done_all, total)
    not_started = sum(1 for r in rows if r["done"] == 0)
    # a band is decided on the true counts, so 199 of 200 done is "50-99%", never rounded up into "100%"
    banded = band(100 if total and done_all >= total else 0 if done_all == 0 else max(1, min(99, overall)))[0]
    return {"exact": exact, "overall": overall if exact else None,
            "overall_label": f"{overall}%" if exact else banded, "count": len(people),
            "issued": sum(r["issued"] for r in rows) if exact else None,
            "not_started": not_started if exact else small_count(not_started),
            "people": people[:MAX_ROWS]}


def deadline_line(closes_at, now=None, status=None) -> str | None:
    if status in ("closed", "released"):
        return tr("Завершено")
    if status == "abandoned":
        return None  # the chip and the note say it
    if closes_at is None:
        return None
    now = now or datetime.now(timezone.utc)
    days = (closes_at.date() - now.date()).days
    when = closes_at.strftime("%d.%m.%Y")
    if days > 0:
        return tr("Дедлайн {when} · {days} дн. до завершення", when=when, days=days)
    return tr("Дедлайн {when}", when=when) + (tr(" · сьогодні") if days == 0 else tr(" · минув"))


def cycles_link(request) -> bool:
    """The cycle list is for the admin only; HR reads this page without it."""
    return "surveys_admin" in getattr(request.state, "scopes", ())


def register(app, repo, get_conn, signed_in_email, master_key=None, dev_launch=False, connect=None, test_fill=False):
    def admin(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if not SCOPES & set(repo.get_scopes(conn, email)):
            raise HTTPException(status_code=403, detail="not allowed")
        return conn

    def cycle_360(conn, cycle_id):
        """(the started 360 cycle of this id, the list of all started ones), else 404. `get_cycle` does not check `kind`;
        `list_cycles` holds neither drafts nor pulse waves."""
        cycles = repo_progress.list_cycles(conn)
        cycle = repo_progress.get_cycle(conn, cycle_id)
        if cycle is None or cycle["status"] == "draft" or all(c["id"] != cycle_id for c in cycles):
            raise HTTPException(status_code=404)
        return cycle, cycles

    @app.get("/app/admin/progress")
    def latest(request: Request, conn=Depends(admin)):
        cycles = repo_progress.list_cycles(conn)
        if not cycles:  # nothing has started yet: the empty page
            return templates.TemplateResponse(request, "progress.html", {"cycle": None, "cycles": [], "cycles_link": cycles_link(request)})
        return RedirectResponse(f"/app/admin/progress/{cycles[0]['id']}", status_code=303)

    @app.get("/app/admin/progress/{cycle_id}")
    def show(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        if launch_jobs.is_running(cycle_id):
            starting = repo_progress.get_cycle(conn, cycle_id)
            if starting is not None and starting["status"] == "draft":
                return templates.TemplateResponse(request, "progress.html", {
                    "cycle": None, "cycles": [], "cycles_link": cycles_link(request), "starting": starting})
        cycle, cycles = cycle_360(conn, cycle_id)
        data = build(repo_progress.reviewer_rows(conn, cycle_id), exact=cycle["status"] != "launched")  # N8
        return templates.TemplateResponse(request, "progress.html", {
            "cycle": cycle, "cycles": [dict(c, status_label=labels.status_chip(c["status"])[1]) for c in cycles],
            "status": labels.status_chip(cycle["status"]), "cycles_link": cycles_link(request),
            "warning": repo_progress.answers_warning(conn, cycle_id) if cycle["status"] == "launched" else None,
            "deadline": deadline_line(cycle["closes_at"], status=cycle["status"]),
            "announce": announce_state(conn, cycle_id) if cycle["status"] == "launched" else None,
            "dev_fill": dev_launch and test_fill and cycle["status"] == "launched", "shares": dev_fake_fill.SHARES,
            "default_share": dev_fake_fill.DEFAULT_SHARE,
            "fill_result": dev_fake_fill.last_result(cycle_id), **data})

    def fillable(conn, cycle_id):
        """The launched 360 cycle a fill may work on, with issuance configured."""
        cycle = repo_progress.get_cycle(conn, cycle_id)
        if cycle is None:
            raise HTTPException(status_code=404)
        if cycle["status"] != "launched":
            raise HTTPException(status_code=409, detail="the cycle is not launched")
        cycle_360(conn, cycle_id)  # a launched pulse wave has no 360 forms to fill

    def start(cycle_id, plan, audit):
        if master_key is None or connect is None:
            raise HTTPException(status_code=503, detail="issuance is not configured")
        base = f"/app/admin/progress/{cycle_id}"
        if dev_fake_fill.is_running(cycle_id):
            return RedirectResponse(f"{base}?fakefill=running", status_code=303)
        todo = plan()
        audit(len(todo))
        dev_fake_fill.start_background(connect, master_key, cycle_id, todo)
        return RedirectResponse(f"{base}?fakefill=started", status_code=303)

    if dev_launch and test_fill:  # Q10: the routes do not exist off dev or with SURVEYS_TEST_FILL off (404)
        @app.post("/app/admin/progress/{cycle_id}/fake-fill")
        def fake_fill(cycle_id: uuid.UUID, share: int = Form(), email: str = Depends(signed_in_email),
                      conn=Depends(admin)):
            fillable(conn, cycle_id)
            if share not in dev_fake_fill.SHARES:
                raise HTTPException(status_code=400, detail="bad share")
            return start(cycle_id, lambda: dev_fake_fill.plan(conn, cycle_id, share),
                         lambda n: dev_fake_fill.audit(conn, cycle_id, email, share, n))

        @app.post("/app/admin/progress/{cycle_id}/fake-fill-others")
        def fake_fill_others(cycle_id: uuid.UUID, email: str = Depends(signed_in_email), conn=Depends(admin)):
            fillable(conn, cycle_id)
            return start(cycle_id, lambda: dev_fake_fill.plan_others(conn, cycle_id),
                         lambda n: dev_fake_fill.audit_others(conn, cycle_id, email, n))
