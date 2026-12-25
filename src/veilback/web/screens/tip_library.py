"""«Бібліотека рекомендацій» (0160): the texts HR writes, approves, takes back and retires. `surveys_hr` only, on every
route. The page holds texts and their conditions, nothing of any report. Server-rendered, no script; changes are POSTs."""
import uuid

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from veilback.core import tip_library as lib
from veilback.i18n import tr
from veilback.web import repo_tip_library as store
from veilback.web.screens.shell import templates

SCOPE = "surveys_hr"
PATH = "/app/admin/recommendations"
STATE_TITLES = {"draft": "Чернетка", "approved": "Затверджено", "retired": "Не використовується"}
ROLE_TITLES = {"any": "Будь-хто", "employee": "Співробітник", "manager": "Керівник"}
GROUP_TITLES = {"any": "Будь-хто", "manager": "Керівник", "peer": "Колеги", "report": "Підлеглі"}
STEP_TITLES = {"created": "Створено", "changed": "Змінено", "approved": "Затверджено", "taken_back": "Затвердження знято",
               "retired": "Прибрано з ужитку", "restored": "Повернено"}
EMPTY = {"competency": "", "score_from": "1.0", "score_to": "3.0", "person_role": "any", "low_group": "any",
         "text_uk": "", "text_en": ""}


def _errors(field):
    if field == "competency":
        return tr("Вкажіть компетенцію, до {n} символів.", n=lib.MAX_COMPETENCY)
    if field in ("score_from", "score_to"):
        return tr("Бал: від 1.0 до 3.0, один знак після крапки, «від» не більше за «до».")
    if field in ("text_uk", "text_en"):
        return tr("Текст українською обовʼязковий; у кожному тексті до {n} рядків, у рядку до {m} символів.",
                  n=lib.MAX_LINES, m=lib.MAX_LINE)
    return tr("Виберіть значення зі списку.")


REFUSED = {"taken": "Такий текст для тих самих умов уже є.",
           "moved": "Поки сторінка була відкрита, цей текст змінили. Перегляньте його ще раз."}


def _version(form) -> int:
    value = str(form.get("version") or "")
    if not value.isascii() or not value.isdigit() or len(value) > 9:
        raise HTTPException(status_code=400, detail="bad request")
    return int(value)


def register(app, repo, get_conn, signed_in_email):
    def allowed(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if SCOPE not in repo.get_scopes(conn, email):
            raise HTTPException(status_code=403, detail="not allowed")
        return conn

    def titles(names):
        return {k: tr(v) for k, v in names.items()}

    def form_page(request, conn, item, values, error=None, status=200, theirs=False):
        steps = titles(STEP_TITLES)
        return templates.TemplateResponse(request, "tip_library_item.html", {
            "item": item, "v": values, "error": error, "theirs": theirs, "saved": request.query_params.get("saved") == "1",
            "states": titles(STATE_TITLES), "roles": titles(ROLE_TITLES), "groups": titles(GROUP_TITLES),
            "competencies": store.form_competencies(conn), "max_line": lib.MAX_LINE, "max_lines": lib.MAX_LINES,
            "history": [{**h, "title": steps[h["action"]]} for h in store.history(conn, item["id"])] if item else []},
            status_code=status)

    def one(conn, item_id):
        item = store.get(conn, item_id)
        if item is None:
            raise HTTPException(status_code=404)
        return item

    @app.get(PATH)
    def index(request: Request, conn=Depends(allowed)):
        items = store.listing(conn)
        chosen = request.query_params.get("state")
        chosen = chosen if chosen in lib.STATES else None
        ready = {lib.topic_key(i["competency"]) for i in items if i["state"] == "approved"}
        missing = {lib.topic_key(c): c for c in store.form_competencies(conn) if lib.topic_key(c) not in ready}
        return templates.TemplateResponse(request, "tip_library.html", {
            "items": [i for i in items if i["state"] == chosen or (chosen is None and i["state"] != "retired")],
            "counts": {s: sum(i["state"] == s for i in items) for s in lib.STATES}, "chosen": chosen,
            "missing": list(missing.values()),
            "states": titles(STATE_TITLES), "roles": titles(ROLE_TITLES), "groups": titles(GROUP_TITLES)})

    @app.get(PATH + "/new")
    def new(request: Request, conn=Depends(allowed)):
        return form_page(request, conn, None, EMPTY)

    @app.post(PATH)
    async def create(request: Request, conn=Depends(allowed)):
        form = await request.form()

        def act():
            try:
                made = store.create(conn, lib.parse(form), request.session["email"])
            except lib.BadText as bad:
                return form_page(request, conn, None, form, _errors(bad.field), 400)
            if made is None:
                return form_page(request, conn, None, form, tr(REFUSED["taken"]), 409)
            return RedirectResponse(f"{PATH}/{made}?saved=1", status_code=303)

        return await run_in_threadpool(act)

    @app.get(PATH + "/{item_id}")
    def show(item_id: uuid.UUID, request: Request, conn=Depends(allowed)):
        item = one(conn, item_id)
        return form_page(request, conn, item, item)

    def answer(request, conn, item_id, result, typed=None):
        if result == "ok":
            return RedirectResponse(f"{PATH}/{item_id}?saved=1", status_code=303)
        item = one(conn, item_id)  # 404 when it is not there at all
        return form_page(request, conn, item, typed or item, tr(REFUSED[result]), 409,
                         theirs=result == "moved" and typed is not None and item["state"] != "retired")

    @app.post(PATH + "/{item_id}")
    async def save(item_id: uuid.UUID, request: Request, conn=Depends(allowed)):
        form = await request.form()

        def act():
            item, version = one(conn, item_id), _version(form)
            try:
                values = lib.parse(form)
            except lib.BadText as bad:
                return form_page(request, conn, item, form, _errors(bad.field), 400)
            return answer(request, conn, item_id, store.save(conn, item_id, version, values, request.session["email"]), form)

        return await run_in_threadpool(act)

    @app.post(PATH + "/{item_id}/step")
    async def step(item_id: uuid.UUID, request: Request, conn=Depends(allowed)):
        form = await request.form()
        name = form.get("step")
        if name not in store.STEPS:
            raise HTTPException(status_code=400, detail="bad request")
        version = _version(form)
        return await run_in_threadpool(lambda: answer(
            request, conn, item_id, store.step(conn, item_id, version, name, request.session["email"])))
