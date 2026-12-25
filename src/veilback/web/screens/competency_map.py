"""«Назви компетенцій» (0170): HR says which old competency name means which new one, so that two cycles can be
compared. `surveys_hr` only. Server-rendered, no script; every change is a POST and can be undone."""
import uuid

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from veilback.core import competency_map
from veilback.i18n import tr
from veilback.web import repo_competency_map
from veilback.web.screens.shell import templates

URL = "/app/admin/competencies"


def why_text(why: str) -> str:
    return {"unknown": tr("Оберіть обидві назви зі списку: інших назв немає в жодній анкеті."),
            "same": tr("Стара й нова назви однакові."),
            "taken": tr("Ця стара назва вже має відповідник. Спершу скасуйте його."),
            "circle": tr("Так вийшло б коло: нова назва вже веде до цієї старої."),
            "gone": tr("Цього відповідника вже немає в списку.")}[why]


def register(app, repo, get_conn, signed_in_email):
    def allowed(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if "surveys_hr" not in repo.get_scopes(conn, email):
            raise HTTPException(status_code=403, detail="not allowed")
        return conn

    def show(request, conn, error=None, old="", new=""):
        names, forms = repo_competency_map.forms(conn)
        rows = repo_competency_map.in_force(conn)
        links = {r["old_key"]: r["new_key"] for r in rows}
        spelled = {**{r["new_key"]: r["new_name"] for r in rows}, **names}
        for r in rows:
            r.update(competency_map.notes(links, forms, r["old_key"]))
            r["end_name"] = spelled[r["end"]] if r["end"] != r["new_key"] else None
        choice = sorted(names.items(), key=lambda n: n[0])
        return templates.TemplateResponse(request, "competency_map.html", {
            "rows": rows, "history": repo_competency_map.withdrawn(conn), "choice": choice,
            "free": [n for n in choice if n[0] not in links], "error": error, "old": old, "new": new,
            "saved": request.query_params.get("saved") == "1"}, status_code=400 if error else 200)

    def done(request, conn, why, old="", new=""):
        if why:
            return show(request, conn, why_text(why), old, new)
        return RedirectResponse(f"{URL}?saved=1", status_code=303)

    @app.get(URL)
    def index(request: Request, conn=Depends(allowed)):
        return show(request, conn)

    @app.post(URL)
    async def add(request: Request, conn=Depends(allowed)):
        form = await request.form()
        old, new = competency_map.key(str(form.get("old") or "")), competency_map.key(str(form.get("new") or ""))
        return await run_in_threadpool(lambda: done(
            request, conn, repo_competency_map.add(conn, old, new, request.session["email"]), old, new))

    @app.post(URL + "/{link_id}/remove")
    def remove(link_id: uuid.UUID, request: Request, conn=Depends(allowed)):
        return done(request, conn, None if repo_competency_map.remove(conn, link_id, request.session["email"])
                    else "gone")

    @app.post(URL + "/{link_id}/restore")
    def restore(link_id: uuid.UUID, request: Request, conn=Depends(allowed)):
        return done(request, conn, repo_competency_map.restore(conn, link_id, request.session["email"]))
