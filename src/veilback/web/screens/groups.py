"""«Групи»: named lists of people, for `surveys_admin` and `surveys_hr`, to add the same people to many draft cycles
(screens/people). Choosing members reads the directory copy only. Groups give no rights and appear in no report, export
or progress page. Server-rendered, no script; every change is a POST."""
import uuid

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from veilback.i18n import tr
from veilback.web import repo_groups, repo_people
from veilback.web.screens.shell import templates

SCOPES = {"surveys_admin", "surveys_hr"}
MAX_FIELDS = 20000  # one checkbox per person; the form parser's own default is 1000


def register(app, repo, get_conn, signed_in_email):
    def allowed(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if not SCOPES & set(repo.get_scopes(conn, email)):
            raise HTTPException(status_code=403, detail="not allowed")
        return conn

    def show(request, conn, group_id=None, error=None, confirm=False):
        groups = repo_groups.listing(conn)
        group = next((g for g in groups if g["id"] == str(group_id)), None)
        if group_id is not None and group is None:
            raise HTTPException(status_code=404)
        context = {"groups": groups, "group": group, "error": error, "confirm": confirm,
                   "saved": request.query_params.get("saved") == "1"}
        if group:
            directory = [d for d in repo_people.directory(conn) if d["key"]]
            here = {d["key"] for d in directory}
            context.update(directory=directory, ticked={m["key"] for m in group["members"]},
                           gone=[m for m in group["members"] if m["key"] not in here])
        return templates.TemplateResponse(request, "groups.html", context, status_code=400 if error else 200)

    def clean(name):
        return " ".join((name or "").split())[:repo_groups.NAME_MAX]

    @app.get("/app/admin/groups")
    def index(request: Request, conn=Depends(allowed)):
        return show(request, conn)

    @app.post("/app/admin/groups")
    async def create(request: Request, conn=Depends(allowed)):
        name = clean((await request.form()).get("name"))

        def act():
            if not name:
                return show(request, conn, error=tr("Вкажіть назву групи."))
            new = repo_groups.create(conn, name, request.session["email"])
            if new is None:
                return show(request, conn, error=tr("Група з такою назвою вже є."))
            return RedirectResponse(f"/app/admin/groups/{new}", status_code=303)

        return await run_in_threadpool(act)

    @app.get("/app/admin/groups/{group_id}")
    def one(group_id: uuid.UUID, request: Request, conn=Depends(allowed)):
        return show(request, conn, group_id)

    @app.post("/app/admin/groups/{group_id}")
    async def save(group_id: uuid.UUID, request: Request, conn=Depends(allowed)):
        form = await request.form(max_fields=MAX_FIELDS)
        name, keys = clean(form.get("name")), form.getlist("member")

        def act():
            if not name:
                return show(request, conn, group_id, error=tr("Вкажіть назву групи."))
            result = repo_groups.save(conn, group_id, name, keys, request.session["email"])
            if result == "gone":
                raise HTTPException(status_code=404)
            if result == "taken":
                return show(request, conn, group_id, error=tr("Група з такою назвою вже є."))
            return RedirectResponse(f"/app/admin/groups/{group_id}?saved=1", status_code=303)

        return await run_in_threadpool(act)

    @app.post("/app/admin/groups/{group_id}/delete")
    async def delete(group_id: uuid.UUID, request: Request, conn=Depends(allowed)):
        confirmed = (await request.form()).get("confirm") == "1"

        def act():
            if not confirmed:
                return show(request, conn, group_id, confirm=True)
            repo_groups.delete(conn, group_id, request.session["email"])
            return RedirectResponse("/app/admin/groups", status_code=303)

        return await run_in_threadpool(act)
