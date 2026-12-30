"""Progress screen (mock «Прогрес»): the people of a cycle and one wide range of sent forms. The range is stored once a
day by the sender job (0180), from the forms given out at the launch; this page never counts anything itself, during
collection or after it, so no two looks at it tell whether one person has answered. No per-person state at any time: after
the close «who has answered» would say who is inside the «n» of a report. Server-rendered, no script (W5)."""
import uuid
from datetime import datetime, timezone

from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from veilback.i18n import tr
from veilback.web import cycle_access, cycle_frame, dev_fake_fill, labels, launch_jobs, repo_act_as, repo_nominate, repo_progress
from veilback.web.screens.cycle_setup import KYIV
from veilback.web.screens import answer_form, form_changes, shell
from veilback.web.screens.holder_code import announce_state
from veilback.web.screens.shell import templates

SCOPES = {"surveys_admin", "surveys_hr"}  # Q1: the mock is the HR view; R1 gives progress to surveys_hr
MAX_ROWS = 300
RANGES = {"less": "Менше половини", "half": "Близько половини або більше", "low": "40% або менше", "enough": "Понад 40%",
          "few": "Не показується", "none": "Ще не пораховано"}
PARTICIPATION = {"all": "Надіслано всі форми", "not_all": "Надіслано не всі форми", "hidden": "Одна або дві форми: не показано"}


def initials(name: str) -> str:
    return shell.name_initials(name)


def build(rows, fill=None) -> dict:
    """The tiles and the list of people. `fill` = the stored row of `fill_range`, or None before the first count."""
    state = fill["range"] if fill else "none"
    return {"fill": state, "overall_label": tr(RANGES[state]), "counted_on": fill["day"] if fill else None,
            "count": len(rows),
            "people": [{"name": r["name"], "initials": initials(r["name"]), "team": r["department"] or "-",
                        "left": bool(r.get("left_company"))} for r in rows[:MAX_ROWS]]}


def deadline_line(closes_at, now=None, status=None) -> str | None:
    if status in ("closed", "released"):
        return tr("Завершено")
    if status == "abandoned":
        return None  # the chip and the note say it
    if closes_at is None:
        return None
    now = now or datetime.now(timezone.utc)
    closes_at = closes_at.astimezone(KYIV)  # the date people see is the Kyiv one, like the time they were given
    days = (closes_at.date() - now.astimezone(KYIV).date()).days
    when = closes_at.strftime("%d.%m.%Y")
    if days > 0:
        return tr("Дедлайн {when} · {days} дн. до завершення", when=when, days=days)
    return tr("Дедлайн {when}", when=when) + (tr(" · сьогодні") if days == 0 else tr(" · минув"))


def cycles_link(request) -> bool:
    """The cycle list is for the admin only; HR reads this page without it."""
    return "surveys_admin" in getattr(request.state, "scopes", ())


def register(app, repo, get_conn, signed_in_email, master_key=None, dev_launch=False, connect=None, test_fill=False):
    def admin(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        scopes = set(repo.get_scopes(conn, email))
        if not SCOPES & scopes:
            raise HTTPException(status_code=403, detail="not allowed")
        request.state.reader = email
        request.state.scopes = scopes  # `cycles_link`: the next-step buttons follow what this route was checked with
        return conn

    def cycle_360(conn, cycle_id):
        """(the started 360 cycle of this id, the list of all started ones), else 404. `get_cycle` does not check `kind`;
        `list_cycles` holds neither drafts nor pulse waves."""
        cycles = repo_progress.list_cycles(conn)
        cycle = repo_progress.get_cycle(conn, cycle_id)
        if cycle is None or cycle["status"] == "draft" or all(c["id"] != cycle_id for c in cycles):
            raise HTTPException(status_code=404)
        return cycle, cycles

    def own(request, conn, cycles):
        """0207: without the HR right, the administrator's own cycles only."""
        return cycle_access.only(conn, cycle_access.reader(request), request.state.scopes, cycles, cycle_access.HR_TOO)

    @app.get("/app/admin/progress")
    def latest(request: Request, conn=Depends(admin)):
        cycles = own(request, conn, repo_progress.list_cycles(conn))
        if not cycles:  # nothing has started yet: the empty page
            return templates.TemplateResponse(request, "progress.html", {
                "cycle": None, "cycles": [], "cycles_link": cycles_link(request),
                "orphans": cycle_access.without_administrator(conn)})
        return RedirectResponse(f"/app/admin/progress/{cycles[0]['id']}", status_code=303)

    @app.get("/app/admin/progress/{cycle_id}")
    def show(cycle_id: uuid.UUID, request: Request, email: str = Depends(signed_in_email), conn=Depends(admin)):
        if launch_jobs.is_running(cycle_id):
            starting = repo_progress.get_cycle(conn, cycle_id)
            if starting is not None and starting["status"] == "draft":
                return templates.TemplateResponse(request, "progress.html", {
                    "cycle": None, "cycles": [], "cycles_link": cycles_link(request), "starting": starting})
        cycle, cycles = cycle_360(conn, cycle_id)
        by_name = bool(cycle.get("owner_rules")) and not request.session.get("view_as") \
            and repo_progress.participation_access(conn, email, cycle_id)
        cycles = own(request, conn, cycles)
        # the admin's buttons only where the admin pages would open (0207)
        links = cycles_link(request) and cycle_access.administers(conn, cycle_access.reader(request), cycle_id)
        data = build(repo_progress.reviewer_rows(conn, cycle_id), repo_progress.fill_range(conn, cycle_id))  # N8
        return templates.TemplateResponse(request, "progress.html", {
            "cycle": cycle, "cycles": [dict(c, status_label=labels.status_chip(c["status"])[1]) for c in cycles],
            "status": labels.status_chip(cycle["status"]), "cycles_link": links, "orphans": cycle_access.without_administrator(conn),
            "acted_note": repo_act_as.note(conn, cycle_id),  # 0216
            "warning": repo_progress.answers_warning(conn, cycle_id) if cycle["status"] == "launched" else None,
            "dev_launch": dev_launch,
            "lists_wait": sum(w["waits"] for w in repo_nominate.peer_lists(conn, cycle_id).values()) if links else 0,
            "deadline": deadline_line(cycle["closes_at"], status=cycle["status"]),
            "deadline_past": answer_form.past_deadline(cycle),  # no «Нагадати» then: the sender drops the letter
            "announce": announce_state(conn, cycle_id) if cycle["status"] == "launched" else None,
            "dev_fill": dev_launch and test_fill and cycle["status"] == "launched", "shares": dev_fake_fill.SHARES,
            "default_share": dev_fake_fill.DEFAULT_SHARE,
            "fill_result": dev_fake_fill.last_result(cycle_id), "by_name": by_name,
            "frame": cycle_frame.build(request, conn, cycle, "progress"),
            "may_remove": cycle["status"] == "launched" and bool(cycle.get("owner_rules")) and form_changes.has_work(conn, cycle_id, email.lower()),
            "changes_wait": form_changes.waiting_count(conn, cycle_id, email.lower()) if cycle["status"] == "launched" else 0, **data})

    @app.get("/app/admin/progress/{cycle_id}/participation")
    def participation(cycle_id: uuid.UUID, request: Request, email: str = Depends(signed_in_email), conn=Depends(admin)):
        """Who sent all their forms, after the answers are destroyed, for the HR list of the cycle only. Never while viewing
        as somebody else: the log has to name the person who read it."""
        cycle, _ = cycle_360(conn, cycle_id)
        if request.session.get("view_as") or not repo_progress.participation_access(conn, email, cycle_id):
            raise HTTPException(status_code=404)  # as for a cycle that does not exist
        rows = [{"name": r["name"], "state": tr(PARTICIPATION[r["state"]])}
                for r in repo_progress.participation(conn, email, cycle_id)]
        return templates.TemplateResponse(request, "participation.html", {"cycle": cycle, "people": rows,
                                                          "frame": cycle_frame.build(request, conn, cycle, "progress")})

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
