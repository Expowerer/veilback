"""HR support screen (RULES L4 mark done, L5 re-issue of a lost ballot). Scope `surveys_hr` only. Two audited
actions on the rows of one person found by exact full email (L4: audited,no prefix search, no listing); it never
shows done/issued state, an answer, a ballot or a signature, and every action ends in the same neutral text.
Server-rendered, no script (W5)."""
import uuid

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from veilback.i18n import tr
from veilback.web import repo_reissue as repo_reissue_default
from veilback.web.screens.answer_form import ROLE_TITLES
from veilback.web.screens.shell import templates
from veilback.web.screens.view_as import ViewAsReadOnly, who_label
from veilback.web.security import csrf_token

SCOPE = "surveys_hr"
FLASH = {  # one fixed text per action (F-a): the result never tells whether the form was done, issued or re-issued
    "no-done": ("warn", "У цьому циклі форму не позначають виконаною."),
    "ok": ("ok", "Запит оброблено. Якщо дія була можлива, її виконано й записано в журнал."),
    "ok-reissue": ("ok", "Запит оброблено. Чи щось змінено, тут навмисно не показано: це видало б, чи людина вже відповіла. "
                      "Повторний доступ зʼявляється лише тоді, коли форму ще не надіслано, доступ уже видавався, повторно "
                      "його ще не давали і дедлайн не минув. В інших випадках нічого не змінено."),
}


def register(app, repo, get_conn, signed_in_email, repo_reissue=repo_reissue_default):
    def hr(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if SCOPE not in repo.get_scopes(conn, email):
            raise HTTPException(status_code=403, detail="not allowed")
        return conn

    def back(cycle_id, msg):
        return RedirectResponse(f"/app/admin/support?cycle={cycle_id}&msg={msg}", status_code=303)

    def show(request, conn, email, cycle: str = "", q: str = "", msg: str = "", asked: bool = False, status_code=200):
        """The searched address comes in a form body and is answered on the same page: it is never part of an address."""
        cycles = repo_reissue.list_launched(conn)
        chosen = next((c for c in cycles if str(c["id"]) == cycle), cycles[0] if cycles else None)
        gone = bool(cycle) and chosen is not None and str(chosen["id"]) != cycle  # closed meanwhile: never search another one
        q = "" if gone else q.strip()[:200]
        if q and request.session.get("view_as"):  # W7.3: a lookup writes a cycle_audit row (L4), so none while viewing
            raise ViewAsReadOnly(who_label(request))
        wave = chosen is not None and dict(chosen).get("kind") == "pulse"
        find = repo_reissue.find_wave_person if wave else repo_reissue.find_rows
        rows = find(conn, chosen["id"], q, email) if chosen is not None and q else []  # audited
        return templates.TemplateResponse(request, "support.html", {
            "csrf": csrf_token(request), "cycles": cycles, "cycle": chosen, "q": q, "rows": rows,
            "searched": bool(q), "blank": asked and not q and not gone, "gone": gone, "wave": wave,
            "flash": (FLASH[msg][0], tr(FLASH[msg][1])) if msg in FLASH else None,
            "role_titles": {role: tr(title) for role, title in ROLE_TITLES.items()}}, status_code=status_code)

    @app.get("/app/admin/support")
    def page(request: Request, cycle: str = "", msg: str = "", email: str = Depends(signed_in_email), conn=Depends(hr)):
        return show(request, conn, email, cycle, msg=msg)

    @app.post("/app/admin/support/search")
    async def search(request: Request, email: str = Depends(signed_in_email), conn=Depends(hr)):
        form = await request.form()
        return await run_in_threadpool(show, request, conn, email, str(form.get("cycle", "")), str(form.get("q", "")),
                                       "", True)

    async def read(request):
        form = await request.form()
        try:
            cycle_id = uuid.UUID(str(form.get("cycle", "")))
        except ValueError:
            raise HTTPException(status_code=400, detail="bad request") from None
        role = str(form.get("role", ""))
        if role not in ROLE_TITLES:
            raise HTTPException(status_code=400, detail="bad request")
        return cycle_id, str(form.get("reviewer", "")), str(form.get("reviewee", "")), role

    @app.post("/app/admin/support/reissue-wave")
    async def reissue_wave(request: Request, email: str = Depends(signed_in_email), conn=Depends(hr)):
        form = await request.form()
        try:
            cycle_id = uuid.UUID(str(form.get("cycle", "")))
        except ValueError:
            raise HTTPException(status_code=400, detail="bad request") from None
        try:
            await run_in_threadpool(repo_reissue.reissue_wave, conn, cycle_id, str(form.get("person", "")), email)
        except repo_reissue.Refused:  # F-a: a refusal would say whether a ballot was taken
            pass
        return back(cycle_id, "ok-reissue")

    @app.post("/app/admin/support/reissue")
    async def reissue(request: Request, email: str = Depends(signed_in_email), conn=Depends(hr)):
        cycle_id, reviewer, reviewee, role = await read(request)
        try:
            await run_in_threadpool(repo_reissue.reissue, conn, cycle_id, reviewer, reviewee, role, email)
        except repo_reissue.Refused:  # F-a: a refusal says whether the form was done, so it looks like success
            pass
        return back(cycle_id, "ok-reissue")

    @app.post("/app/admin/support/done")
    async def done(request: Request, email: str = Depends(signed_in_email), conn=Depends(hr)):
        cycle_id, reviewer, reviewee, role = await read(request)
        try:
            await run_in_threadpool(repo_reissue.mark_done, conn, cycle_id, reviewer, reviewee, role, email)
        except repo_reissue.NoMarkDone:
            return back(cycle_id, "no-done")
        return back(cycle_id, "ok")
