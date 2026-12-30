"""Add people to a launched 360 cycle (migration 0087): HR forgot someone, or somebody joined. Admin scope. Two steps,
both server-rendered, no script (W5): choose, then read what will happen and type the confirmation word. The database
function does the checks and the threshold; this screen only words them."""
import uuid
from datetime import datetime, timezone

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from veilback.core.rule_switches import is_on
from veilback.core.cycle_kind import step_refusal
from veilback.i18n import tr
from veilback.web import cycle_frame, repo_cycles, repo_late, repo_nominate, repo_report
from veilback.web.screens.nominate import PEER_CONFLICT
from veilback.web.screens.answer_form import K_MIN
from veilback.web.screens.nominate import MAX_PEERS, MIN_PEERS
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

SCOPE = "surveys_admin"
CONFIRM = "ДОДАТИ"
GROUP_NAMES = {"peer": "Колеги", "report": "Підлеглі"}
ROLE_NAMES = {"self": "Самооцінка", "manager": "Керівник", "manager2": "Другий керівник", "peer": "Колега",
              "report": "Підлеглий"}
REFUSALS = {
    "status": "Людей додають лише в запущений цикл, який не скасовують.",
    "deadline": "Дедлайн уже минув: додати нікого не можна.",
    "people": "Додати можна лише людей із довідника (не зовнішніх рецензентів).",
    "shape": "Список заповнено неправильно: перевірте, кого й у якій ролі ви обрали.",
    "twice": "Одна людина не може бути двічі серед тих, хто оцінює цього працівника.",
    "reviewee": "Нова людина вже є в циклі, або обраної людини серед оцінюваних немає.",
    "manager": "У цієї людини вже є керівник у циклі: другий сховав би відповіді обох.",
    "second": "Другий керівник і людина, якою він керує, не можуть оцінювати одне одного як колеги.",
    "peers": "Забагато колег для однієї людини.",
    "held": "Список колег цієї людини ще не погоджено. Додайте колегу до списку на сторінці «Обрати колег для оцінки»: "
            "форми отримають усі одночасно.",
}


def group_needs(rows, assigned, extras, new: bool) -> list:
    """Per peer / report group the step touches: assigned now, answers needed to be shown after the step, and `short`
    when that is more than the group will have. Assigned numbers only. A reviewer added to a person already under review
    raises the need by one; a new person's group needs K_MIN."""
    out = []
    for role in ("peer", "report"):
        added = sum(r == role for _, r in rows)
        if not added:
            continue
        now = 0 if new else assigned.get(role, 0)
        need = K_MIN if new else K_MIN + extras.get(role, 0) + added
        out.append({"title": tr(GROUP_NAMES[role]), "now": now, "after": now + added, "need": need,
                    "short": need > now + added})
    return out


def register(app, repo, get_conn, signed_in_email, mode, cycles=repo_cycles, late=repo_late, people=repo_nominate):
    def admin(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if SCOPE not in repo.get_scopes(conn, email):
            raise HTTPException(status_code=403, detail="not allowed")
        return conn

    def cycle_or_404(conn, cycle_id):
        cycle = cycles.get_cycle(conn, cycle_id)
        if cycle is None or cycle["kind"] != "360":
            raise HTTPException(status_code=404)
        if refusal := step_refusal(cycle, mode):
            raise HTTPException(status_code=409, detail=refusal)
        return cycle

    def page(request, conn, cycle, status_code=200, **ctx):
        closes = cycle.get("closes_at")
        open_ = cycle["status"] == "launched" and not cycle.get("cancelling") and (
            closes is None or closes > datetime.now(timezone.utc))
        directory = people.directory_people(conn)
        reviewees = people.reviewees(conn, cycle["id"])
        taken = {r["work_email"] for r in reviewees}
        return templates.TemplateResponse(request, "add_people.html", {
            "csrf": csrf_token(request), "frame": cycle_frame.build(request, conn, cycle, "people"), "cycle": cycle, "open": open_, "directory": directory, "reviewees": reviewees,
            "new_people": [p for p in directory if p["work_email"] not in taken],
            "word": tr(CONFIRM), "error": None, "summary": None, "added": None,
            "small": conn is not None and is_on(conn, cycle["id"], "small_groups"), **ctx}, status_code=status_code)

    @app.get("/app/admin/cycles/{cycle_id}/add-people")
    def show(cycle_id: uuid.UUID, request: Request, added: int = 0, conn=Depends(admin)):
        return page(request, conn, cycle_or_404(conn, cycle_id), added=added if added > 0 else None)

    @app.post("/app/admin/cycles/{cycle_id}/add-people")
    async def submit(cycle_id: uuid.UUID, request: Request, email: str = Depends(signed_in_email), conn=Depends(admin)):
        cycle = await run_in_threadpool(cycle_or_404, conn, cycle_id)
        form = await request.form()
        kind = form.get("kind")
        reviewee = str(form.get("reviewee") or "").strip().lower()
        if kind == "new":
            rows = [(reviewee, "self")]
            if manager := str(form.get("manager") or "").strip().lower():
                rows.append((manager, "manager"))
            for role, field in (("report", "reports"), ("peer", "peers")):
                rows += [(str(v).strip().lower(), role) for v in form.getlist(field) if str(v).strip()]
        elif kind == "one":
            rows = [(str(form.get("reviewer") or "").strip().lower(), str(form.get("role") or ""))]
        else:
            raise HTTPException(status_code=400, detail="bad request")
        typed = str(form.get("confirm") or "").strip()
        sure = typed == tr(CONFIRM)

        def run():
            if any(role == "peer" and people.holds_fixed_role(conn, cycle_id, reviewee, who) for who, role in rows):  # W4
                return page(request, conn, cycle, 409, error=tr(PEER_CONFLICT))
            try:
                n = late.add(conn, cycle_id, reviewee, rows, kind == "new", email, MAX_PEERS, preview=not sure)
            except late.Refused as e:
                return page(request, conn, cycle, 409, error=tr(REFUSALS.get(e.code, REFUSALS["shape"])))
            if sure:
                return RedirectResponse(f"/app/admin/cycles/{cycle_id}/add-people?added={n}", status_code=303)
            names = {p["work_email"]: p["display_name"] for p in people.directory_people(conn)}
            summary = {"kind": kind, "reviewee": reviewee, "reviewee_name": names.get(reviewee, reviewee),
                       "rows": [{"email": e, "name": names.get(e, e), "role": r, "role_name": tr(ROLE_NAMES[r])}
                                for e, r in rows if not (r == "self" and late.no_self_forms(conn, cycle_id))],
                       "thin": kind == "new" and sum(r == "peer" for _, r in rows) < MIN_PEERS}
            fresh = kind == "new"
            summary["groups"] = group_needs(rows, {} if fresh else repo_report.assigned_roles(conn, cycle_id, reviewee),
                                            {} if fresh else late.group_extras(conn, cycle_id, reviewee), fresh)
            error = tr("Щоб підтвердити, введіть слово {word}.", word=tr(CONFIRM)) if typed else None
            return page(request, conn, cycle, 400 if typed else 200, summary=summary, error=error)

        return await run_in_threadpool(run)
