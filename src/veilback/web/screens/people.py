"""Screen «Учасники» of a draft cycle: who is REVIEWED (everyone, chosen departments, named people), what each reviewed
person's report will show at the threshold of 3, and removing a person or one reviewer. Admin scope. Test and dev run
modes only: in real mode both routes refuse. Server-rendered, no script (W5); the search posts, so no name is in a URL."""
import uuid

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from veilback.core import people as outlook
from veilback.core.run_mode import REAL, mode_for
from veilback.web import repo_cycles, repo_people
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

SCOPE = "surveys_admin"
REAL_OFF = "У робочому режимі цей екран вимкнено."
MESSAGES = {"added": ("ok", "Додано людей на оцінювання: {n}."),
            "none": ("warn", "Нікого не додано: усі обрані вже є серед оцінюваних або нікого не обрано."),
            "removed": ("ok", "Прибрано."),
            "gone": ("warn", "Такого рядка вже немає.")}


def register(app, repo, get_conn, signed_in_email, test_mode=False, dev_launch=False, cycles=repo_cycles):
    mode = mode_for(test_mode, dev_launch)

    def admin(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if SCOPE not in repo.get_scopes(conn, email):
            raise HTTPException(status_code=403, detail="not allowed")
        if mode == REAL:
            raise HTTPException(status_code=403, detail=REAL_OFF)
        return conn

    def cycle_360(conn, cycle_id):
        cycle = cycles.get_cycle(conn, cycle_id)
        if cycle is None or cycle["kind"] != "360":
            raise HTTPException(status_code=404)
        return cycle

    def page(request, conn, cycle, found=None, query="", confirm=None):
        status = request.query_params.get("m")
        msg = MESSAGES.get(status)
        n = request.query_params.get("n", "")
        return templates.TemplateResponse(request, "cycle_setup/people.html", {
            "csrf": csrf_token(request), "cycle": cycle, "editable": cycle["status"] == "draft",
            "departments": repo_people.departments(conn), "found": found, "query": query, "confirm": confirm,
            "msg": (msg[0], msg[1].format(n=n if n.isdigit() else "0")) if msg else None,
            **outlook.build(repo_people.rows(conn, cycle["id"]))})

    @app.get("/app/admin/cycles/{cycle_id}/people")
    def show(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        return page(request, conn, cycle_360(conn, cycle_id))

    @app.post("/app/admin/cycles/{cycle_id}/people")
    async def change(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        cycle = await run_in_threadpool(cycle_360, conn, cycle_id)
        if cycle["status"] != "draft":
            raise HTTPException(status_code=409, detail="the cycle is not a draft")
        form = await request.form()
        action = form.get("action")
        actor = request.session["email"]  # `admin` ran signed_in_email, so the session holds it
        base = f"/app/admin/cycles/{cycle_id}/people"

        def back(query):
            return RedirectResponse(f"{base}?{query}", status_code=303)

        if action == "search":
            text = (form.get("q") or "").strip()[:100]
            found = await run_in_threadpool(repo_people.search, conn, cycle_id, text) if text else []
            return await run_in_threadpool(page, request, conn, cycle, found, text)
        if action in ("all", "departments", "named"):
            chosen = None
            if action == "departments":
                chosen = await run_in_threadpool(repo_people.in_departments, conn, form.getlist("department"))
            elif action == "named":
                chosen = form.getlist("person")
            added = await run_in_threadpool(repo_cycles.generate_participants, conn, cycle_id, actor, chosen)
            if added is None:
                raise HTTPException(status_code=409, detail="the cycle is not a draft")
            return back(f"m=added&n={added['self']}" if added["self"] else "m=none")
        if action in ("remove_person", "remove_reviewer"):
            reviewee = (form.get("reviewee") or "").strip().lower()
            reviewer, role = (form.get("reviewer") or "").strip().lower(), form.get("role") or ""
            if form.get("confirm") != "1":  # ask first: nothing is removed on the first press
                names = {r["reviewee"].lower(): r["reviewee_name"] for r in
                         await run_in_threadpool(repo_people.rows, conn, cycle_id)}
                names.update({r["reviewer"].lower(): r["reviewer_name"] for r in
                              await run_in_threadpool(repo_people.rows, conn, cycle_id)})
                confirm = {"action": action, "reviewee": reviewee, "reviewer": reviewer, "role": role,
                           "reviewee_name": names.get(reviewee, reviewee),
                           "reviewer_name": names.get(reviewer, reviewer), "title": outlook.GROUP_TITLES.get(role, "")}
                return await run_in_threadpool(page, request, conn, cycle, None, "", confirm)
            if action == "remove_person":
                result = await run_in_threadpool(repo_people.remove_person, conn, cycle_id, reviewee, actor)
            else:
                result = await run_in_threadpool(repo_people.remove_reviewer, conn, cycle_id, reviewee, reviewer, role, actor)
            if result == "not_draft":
                raise HTTPException(status_code=409, detail="the cycle is not a draft")
            return back("m=removed" if result == "ok" else "m=gone")
        raise HTTPException(status_code=400, detail="bad action")
