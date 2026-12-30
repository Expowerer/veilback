"""«Зупинка опитування» (migration 0350): HR of a cycle's list asks, with a reason, to stop a whole running real cycle;
a different person confirms (another one of that list, or the security owner). It cannot be undone. The database checks
who may, refuses while acting as somebody, after the deadline and after an opening; `jobs.lifecycle` destroys the
answers. A stopped cycle is copied by its administrators (the usual «Копіювати цикл») and, here, by the HR of its list:
the copy is a draft nobody can set up until an administrator takes it over (0207)."""
import uuid
from functools import partial

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from veilback.i18n import tr
from veilback.web import cycle_access, repo_copy, repo_manage
from veilback.web.once import Once
from veilback.web.screens.cycle_copy import default_name
from veilback.web.screens.cycle_setup import MAX_NAME
from veilback.web.screens.nominate import MAX_PEERS
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

PAGE = "/app/cycle-stop"
REFUSALS = {
    "denied": "У вас немає на це права. Нічого не змінено.",
    "status": "Цей цикл уже не можна зупинити. Нічого не змінено.",
    "deadline": "Дедлайн уже минув: зупинити цикл не можна. Нічого не змінено.",
    "name": "Назва не збігається. Введіть її точно так, як показано. Нічого не змінено.",
    "reason": "Вкажіть причину (до 500 символів).",
    "twice": "Прохання вже є, воно чекає на підтвердження.",
    "changed": "Стан уже змінився. Нічого не змінено.",
    "own": "Підтвердити має інша людина. Нічого не змінено.",
    "sure": "Позначте, що розумієте: це незворотно. Нічого не змінено.",
    "copy_name": "Вкажіть коротшу назву копії. Нічого не створено.",
}
DONE = {"asked": "Прохання записано. Скажіть людині, яка має його підтвердити.",
        "stopped": "Опитування зупинено. Відповіді буде знищено непрочитаними.",
        "refused": "Прохання прибрано, опитування триває.",
        "copied": "Копію створено як чернетку. Налаштувати й запустити її має адміністратор опитувань: нехай забере її собі."}


def register(app, repo, get_conn, signed_in_email, store=repo_manage, copies=repo_copy):
    once = Once()

    def show(request, conn, email, status_code=200, error=None):
        cycles = store.stop_list(conn, email)
        if not cycles and not error:
            raise HTTPException(status_code=404)
        admin = cycle_access.ADMIN in repo.get_scopes(conn, email)
        mine = cycle_access.administered(conn, email) if admin else set()
        done = DONE.get(request.query_params.get("done"))
        return templates.TemplateResponse(request, "cycle_stop.html", {
            "csrf": csrf_token(request), "cycles": cycles, "copyable": mine, "default_name": default_name,
            "error": error and tr(error), "done": done and tr(done)}, status_code=status_code)

    def result(request, conn, email, code, done):
        if code == "ok":
            return RedirectResponse(f"{PAGE}?done={done}", status_code=303)
        status = {"denied": 403, "copy_name": 400, "name": 400, "reason": 400, "sure": 400}.get(code, 409)
        return show(request, conn, email, status, REFUSALS[code])

    @app.get(PAGE)
    def page(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        return show(request, conn, email)

    @app.post(PAGE + "/{cycle_id}/ask")
    async def ask(cycle_id: uuid.UUID, request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        form = await request.form()
        code = await run_in_threadpool(store.ask_stop, conn, cycle_id, email,
                                       str(form.get("confirm_name") or "").strip(), str(form.get("reason") or "").strip())
        return await run_in_threadpool(result, request, conn, email, code, "asked")

    @app.post(PAGE + "/{cycle_id}/copy")
    async def copy(cycle_id: uuid.UUID, request: Request, email: str = Depends(signed_in_email),
                   conn=Depends(get_conn)):
        form = await request.form()
        name = str(form.get("name") or "").strip()
        people = form.get("people") if form.get("people") in copies.PEOPLE else copies.PEOPLE[0]
        cycles = await run_in_threadpool(store.stop_list, conn, email)
        if not any(c["cycle_id"] == cycle_id and c["stopped"] and c["may"] == "hr" for c in cycles):
            return await run_in_threadpool(result, request, conn, email, "denied", "")
        if not name or len(name) > MAX_NAME:
            return await run_in_threadpool(result, request, conn, email, "copy_name", "")
        done = await run_in_threadpool(once, (email, cycle_id, name, people),
                                       partial(copies.copy_cycle, conn, cycle_id, name, people, email, MAX_PEERS, False,
                                               request.app.state.run_mode == "real"))
        return await run_in_threadpool(result, request, conn, email, "ok" if done else "status", "copied")

    @app.post(PAGE + "/{cycle_id}/decide")
    async def decide(cycle_id: uuid.UUID, request: Request, email: str = Depends(signed_in_email),
                     conn=Depends(get_conn)):
        form = await request.form()
        yes = form.get("yes") == "1"
        if yes and form.get("sure") != "1":
            return await run_in_threadpool(result, request, conn, email, "sure", "")
        code = await run_in_threadpool(store.decide_stop, conn, cycle_id, email, yes)
        return await run_in_threadpool(result, request, conn, email, code, "stopped" if yes else "refused")
