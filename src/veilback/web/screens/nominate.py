"""Nomination screen (RULES N1-N7): a reviewee proposes peers, the manager approves or removes, an admin sees all.
The cycle's `reviewer_mode` changes who does what: `admin` (only an admin picks), `manager` (only the manager or an
admin adds), `approver` (the reviewee proposes, the person in `cycle.peer_approver` decides instead of the manager).
Server-rendered, no script (W5). Pure rules at the top; routes below; SQL in `veilback.web.repo_nominate`."""
import uuid

import psycopg
from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from veilback.i18n import tr
from veilback.web import labels, repo_nominate
from veilback.web.screens.answer_form import closes_label
from veilback.web.screens import shell
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

ADMIN_SCOPE = "surveys_admin"
MIN_PEERS, MAX_PEERS = 3, 6  # N2: the mock's "3-6"


def resolve_colleague(text: str, people: list[dict], me: str) -> tuple[str | None, str | None]:
    """N2: the typed text -> (email, None) or (None, error). Matches an email exactly or a display name
    (case-insensitive, must be unique); never yourself."""
    text = (text or "").strip().lower()
    if not text:
        return None, tr("Оберіть колегу зі списку.")
    hits = [p["work_email"].lower() for p in people
            if p["work_email"].lower() == text or p["display_name"].strip().lower() == text]
    hits = sorted(set(hits))
    if not hits:
        return None, tr("Такої людини немає в довіднику.")
    if len(hits) > 1:
        return None, tr("Імені відповідає кілька людей: введіть робочу пошту.")
    if hits[0] == me.lower():
        return None, tr("Себе пропонувати не потрібно.")
    return hits[0], None


def check_add(colleague: str, current: list[str]) -> str | None:
    """N2: no duplicates, at most MAX_PEERS."""
    if colleague in current:
        return tr("Цю людину вже запропоновано.")
    if len(current) >= MAX_PEERS:
        return tr("Не більше {n} колег.", n=MAX_PEERS)
    return None


PEER_CONFLICT = ("Ця людина вже є керівником або підлеглим цієї особи в циклі, тому не може бути колегою: "
                 "інакше її відповідь можна буде впізнати (анонімність).")


REMOVE_FIXED = "Не вилучено: після запуску циклу затвердженого колегу вилучити не можна. Оновіть сторінку, щоб побачити поточний список."


ADMIN_ONLY = "У цьому циклі колег для оцінки призначає адміністратор: пропонувати й затверджувати їх тут не можна."


def admin_picks(cycle: dict) -> bool:
    """Admin-picks mode (0049): only a surveys_admin writes peer rows; proposals and manager approval are off."""
    return cycle.get("reviewer_mode") == "admin"


LAUNCHED_FIXED = ("Цикл уже запущено: список колег зафіксовано, нікого додати чи затвердити не можна. "
                  "Забуту людину може додати адміністратор на сторінці «Додати людей».")


def may_propose_own(cycle: dict, is_admin: bool) -> bool:
    """Nothing enters a list after the launch (the same rule is in the SQL of `add_peer` and in the database). In a draft
    an admin who assigns the peers adds to any list, their own included."""
    if cycle["status"] != "draft":
        return False
    if is_admin and cycle.get("reviewer_mode") in ("admin", "manager"):
        return True
    return cycle.get("reviewer_mode") not in ("admin", "manager")


def preparing(cycle: dict) -> bool:
    """A draft only admins may see: peer choice is not open yet (0083), or the admin picks the peers there."""
    return cycle["status"] == "draft" and (admin_picks(cycle) or not cycle.get("peers_open"))


MODE_LABELS = {"employee": "працівник пропонує, керівник затверджує", "admin": "колег призначає адміністратор",
               "manager": "колег додає керівник", "approver": "працівник пропонує, затверджує призначена людина"}


def is_approver(cycle: dict, me: str) -> bool:
    """Approver mode, and `me` (lowercase work email) is the person the cycle names."""
    return cycle.get("reviewer_mode") == "approver" and (cycle.get("peer_approver") or "").lower() == me


def may_decide(cycle: dict, me: str, reviewee: str, action: str, is_admin: bool) -> bool:
    """Route guard of approver mode (the same rule is in the SQL). Other modes leave the decision to the SQL."""
    if cycle.get("reviewer_mode") != "approver":
        return True
    if reviewee == me and is_approver(cycle, me):
        return action == "remove"  # the named approver never decides on their own list, admin or not
    if is_admin:
        return True
    if reviewee == me:
        return action == "remove"  # withdrawing an own pending pick; never approving it
    return is_approver(cycle, me)


def status_of(row: dict, mode: str | None = None) -> tuple[str, str]:
    """(chip class, label) of one nomination, N3."""
    if not row["approved"]:
        return "warn", tr("Очікує рішення")
    if row["nominated_by"] and row["nominated_by"].lower() != row["reviewee"].lower():
        # approver mode: only an admin can add for someone else
        return "brand", tr("Додано адміністратором") if mode == "approver" else tr("Додано керівником")
    return "ok", tr("Затверджено")


REJECTED_LABELS = {"manager": "Відхилено керівником", "approver": "Відхилено", "hr": "Відхилено HR"}


def initials(name: str) -> str:
    return shell.name_initials(name)


def register(app, repo, get_conn, signed_in_email, nrepo=repo_nominate):
    """Mounts the routes. `repo` = the web repo (grant copy); `nrepo` = SQL of this screen (fakes in unit tests)."""

    def shown_cycles(conn, me, is_admin):
        """The open cycles this person has something to do in; an admin, all. A draft the admin is still preparing is
        not named to anybody else."""
        return [c for c in nrepo.open_cycles(conn, me)
                if is_admin or ((c.get("takes_part") or c.get("to_decide") or c.get("leads"))
                                and not admin_picks(c) and not preparing(c))]

    def switcher(conn, me, is_admin):
        """The cycles to switch between, each with its status; one cycle needs no switcher."""
        cycles = shown_cycles(conn, me, is_admin)
        return [dict(c, status_label=labels.cycle_chip(c)[1]) for c in cycles] if len(cycles) > 1 else []

    def ctx(request, conn, email, cycle_id=None):
        """Everything the page needs, or an HTTP error. Rights: any signed-in person for their own list (N1), their
        direct reports' lists as manager (N4), everything with the admin scope (N5)."""
        cycle = nrepo.pick_cycle(conn, cycle_id)
        if cycle is None:
            raise HTTPException(status_code=404, detail="no open cycle")
        is_admin = ADMIN_SCOPE in repo.get_scopes(conn, email)
        if not is_admin and preparing(cycle):  # as if it did not exist, reads and writes alike
            raise HTTPException(status_code=404, detail="no open cycle")
        return cycle, is_admin

    def build(request, conn, email, cycle, is_admin, error=None, status_code=200):
        me = email.lower()
        everyone = nrepo.reviewees(conn, cycle["id"], None)
        in_cycle = any(r["work_email"] == me for r in everyone)  # N1: only a person with a self row nominates
        if admin_picks(cycle) and not is_admin:  # the assignment is not shown to the people concerned
            everyone, in_cycle = [], False
        mode = cycle.get("reviewer_mode") or "employee"
        approver = is_approver(cycle, me)
        if is_admin:  # N4 / N5: whose lists this person works on
            team = everyone
        elif mode == "approver":
            team = everyone if approver else []
        else:
            team = [] if admin_picks(cycle) else nrepo.reviewees(conn, cycle["id"], me)
        team = [t for t in team if t["work_email"] != me]
        rows = nrepo.list_nominations(conn, cycle["id"], [me] + [t["work_email"] for t in team])             if not (admin_picks(cycle) and not is_admin) else []
        mine_rows = [dict(r, chip=status_of(r, mode), initials=initials(r["name"])) for r in rows if r["reviewee"] == me]
        rejected = [] if admin_picks(cycle) and not is_admin else [
            dict(r, label=tr(REJECTED_LABELS[r["by_role"]]), initials=initials(r["name"]))
            for r in nrepo.list_rejected(conn, cycle["id"], me)]
        groups = [{"person": t, "rows": [dict(r, chip=status_of(r, mode), initials=initials(r["name"]))
                                         for r in rows if r["reviewee"] == t["work_email"]]} for t in team]
        approver_row = nrepo.get_person(conn, cycle["peer_approver"]) if mode == "approver" else None
        person = nrepo.get_person(conn, me)
        # nobody above an admin without a manager: the list is approved by the admin, here
        own_decide = is_admin and mode != "approver" and not (person or {}).get("manager_name")
        return templates.TemplateResponse(request, "nominate.html", {
            "csrf": csrf_token(request), "cycle": cycle, "person": person, "in_cycle": in_cycle, "own_decide": own_decide,
            "access": nrepo.manager_access(conn, cycle["id"], me) if in_cycle and conn is not None else {},
            "switcher": switcher(conn, me, is_admin),
            "people": nrepo.directory_people(conn), "mine": mine_rows, "rejected": rejected, "groups": groups, "is_admin": is_admin, "admin_picks": admin_picks(cycle), "admin_only": tr(ADMIN_ONLY),
            "status": labels.cycle_chip(cycle), "mode": mode, "mode_label": tr(MODE_LABELS[mode]), "approver": approver,
            "approver_name": (approver_row or {}).get("display_name"),
            "can_add_own": may_propose_own(cycle, is_admin), "can_add_others": cycle["status"] == "draft" and (mode != "approver" or is_admin),
            "closes": closes_label(cycle["closes_at"]), "min_peers": MIN_PEERS, "max_peers": MAX_PEERS, "error": error, "me": me, "initials": initials, "saved": request.query_params.get("saved")}, status_code=status_code)

    @app.get("/app/nominate")
    def page(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        cid = request.query_params.get("cycle")
        try:
            cycle_id = uuid.UUID(cid) if cid else None
        except ValueError:
            raise HTTPException(status_code=404) from None
        if cycle_id is None:
            chosen = repo_nominate.choose_cycle(shown_cycles(conn, email.lower(), ADMIN_SCOPE in repo.get_scopes(conn, email)))
            if chosen is None:
                # an admin-picks cycle is in no list above: say who chooses instead of "no cycle". Launched only,
                # a draft being prepared is still not named to anybody (0083)
                picked = [c["name"] for c in nrepo.open_cycles(conn, email.lower())
                          if admin_picks(c) and c.get("status") == "launched" and (c.get("takes_part") or c.get("leads"))]
                return templates.TemplateResponse(request, "nominate.html", {
                    "csrf": csrf_token(request), "cycle": None, "picked": picked, "admin_only": tr(ADMIN_ONLY)})
            cycle_id = chosen["id"]
        cycle, is_admin = ctx(request, conn, email, cycle_id)
        if not is_admin and not any(c.get("takes_part") or c.get("to_decide") or c.get("leads")
                                    for c in nrepo.open_cycles(conn, email.lower()) if c["id"] == cycle["id"]):
            raise HTTPException(status_code=404, detail="no open cycle")  # a cycle is not named to people outside it
        return build(request, conn, email, cycle, is_admin)

    @app.post("/app/nominate/open")
    async def open_choice(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        """0083: the admin's button «Відкрити вибір колег» and the way back. No mail goes out."""
        form = await request.form()
        try:
            cycle_id = uuid.UUID(form.get("cycle") or "")
        except ValueError:
            raise HTTPException(status_code=404) from None
        if ADMIN_SCOPE not in await run_in_threadpool(repo.get_scopes, conn, email):
            raise HTTPException(status_code=403, detail="not allowed")
        if not await run_in_threadpool(nrepo.set_peers_open, conn, cycle_id, email, form.get("open") == "1"):
            raise HTTPException(status_code=409, detail="the cycle is not a draft")
        return RedirectResponse(f"/app/nominate?cycle={cycle_id}&saved=1", status_code=303)

    @app.post("/app/nominate/add")
    async def add(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        form = await request.form()
        try:
            cycle_id = uuid.UUID(form.get("cycle") or "")
        except ValueError:
            raise HTTPException(status_code=404) from None
        cycle, is_admin = await run_in_threadpool(ctx, request, conn, email, cycle_id)
        me = email.lower()
        if admin_picks(cycle) and not is_admin:
            raise HTTPException(status_code=403, detail="not allowed")
        reviewee = (form.get("reviewee") or me).strip().lower()
        mode = cycle.get("reviewer_mode")
        by_manager = reviewee != me
        if mode == "manager" and not by_manager and not is_admin:  # no self-proposals in this mode
            raise HTTPException(status_code=403, detail="not allowed")
        if not by_manager and not may_propose_own(cycle, is_admin):
            return await run_in_threadpool(build, request, conn, email, cycle, is_admin, tr(LAUNCHED_FIXED), 400)
        if by_manager:  # N4: a manager adds for a direct report, an admin for anyone
            # approver mode: a manager's add is stored approved, so it would be an approval: admin only
            allowed = is_admin or (mode != "approver" and any(
                r["work_email"] == reviewee
                for r in await run_in_threadpool(nrepo.reviewees, conn, cycle["id"], me)))
            if not allowed:
                raise HTTPException(status_code=403, detail="not allowed")
        if cycle["status"] != "draft":  # the list is fixed at launch, for every role
            return await run_in_threadpool(build, request, conn, email, cycle, is_admin, tr(LAUNCHED_FIXED), 400)
        people = await run_in_threadpool(nrepo.directory_people, conn)
        colleague, error = resolve_colleague(form.get("colleague"), people, reviewee)
        if error is None:
            current = [r["reviewer"] for r in await run_in_threadpool(nrepo.list_nominations, conn, cycle["id"], [reviewee])]
            error = check_add(colleague, current)
        if error is None and await run_in_threadpool(nrepo.holds_fixed_role, conn, cycle["id"], reviewee, colleague):
            error = tr(PEER_CONFLICT)  # W4
        if error is None:
            ok = await run_in_threadpool(nrepo.add_peer, conn, cycle["id"], reviewee, colleague, me,
                                         by_manager or admin_picks(cycle) or mode == "manager",
                                         MAX_PEERS, mode)
            if not ok:
                raise HTTPException(status_code=409, detail="cannot add")  # N6: closed, not in the cycle, or raced
            return RedirectResponse(f"/app/nominate?cycle={cycle['id']}&saved=1", status_code=303)
        return await run_in_threadpool(build, request, conn, email, cycle, is_admin, error, 400)

    @app.post("/app/nominate/decide")
    async def decide(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        form = await request.form()
        action = form.get("action")
        try:
            cycle_id = uuid.UUID(form.get("cycle") or "")
        except ValueError:
            raise HTTPException(status_code=404) from None
        if action not in ("approve", "remove"):
            raise HTTPException(status_code=400)
        cycle, is_admin = await run_in_threadpool(ctx, request, conn, email, cycle_id)
        if admin_picks(cycle) and not is_admin:
            raise HTTPException(status_code=403, detail="not allowed")
        reviewee_in, reviewer_in = form.get("reviewee") or "", form.get("reviewer") or ""
        if not may_decide(cycle, email.lower(), reviewee_in.lower(), action, is_admin):
            raise HTTPException(status_code=403, detail="not allowed")
        if action == "approve" and cycle["status"] != "draft":
            return await run_in_threadpool(build, request, conn, email, cycle, is_admin, tr(LAUNCHED_FIXED), 400)
        if action == "approve" and await run_in_threadpool(nrepo.holds_fixed_role, conn, cycle["id"], reviewee_in,
                                                           reviewer_in):
            return await run_in_threadpool(build, request, conn, email, cycle, is_admin, tr(PEER_CONFLICT), 400)  # W4
        fn = nrepo.approve if action == "approve" else nrepo.remove
        try:
            ok = await run_in_threadpool(fn, conn, cycle["id"], reviewee_in, reviewer_in, email, is_admin)
        except psycopg.errors.RaiseException:  # the delete trigger's refusal (N6): same answer as the SQL refusal below
            ok = False
        if not ok and action == "remove" and cycle["status"] == "launched":
            # N6: one fixed answer, whether or not the peer has a ballot; the row stays
            return await run_in_threadpool(build, request, conn, email, cycle, is_admin, tr(REMOVE_FIXED), 400)
        if not ok:
            raise HTTPException(status_code=403, detail="not allowed")  # not your report / already gone / cycle closed
        return RedirectResponse(f"/app/nominate?cycle={cycle['id']}&saved=1", status_code=303)
