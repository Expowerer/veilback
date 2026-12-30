"""«Бібліотека рекомендацій» (0160): the texts HR writes, approves, takes back and retires. `surveys_hr` only, on every
route. The page holds texts and their conditions, nothing of any report. Server-rendered, no script; changes are POSTs."""
import uuid

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from veilback.core import competency_map
from veilback.core import tip_library as lib
from veilback.i18n import tr
from veilback.web import repo_competency_map, repo_report
from veilback.web import repo_tip_library as store
from veilback.web.screens.shell import templates

SCOPE = "surveys_hr"
PATH = "/app/admin/recommendations"
LIBRARY = "/app/library"  # materials with links (0290): HR writes, everybody who has a report reads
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

    def hr(conn, email) -> bool:
        return SCOPE in repo.get_scopes(conn, email)

    def library(request, conn, email, error=None, typed=None):
        edits = hr(conn, email)
        reads = edits or bool(repo_report.list_visible(conn, email, False))
        items = store.materials(conn) if reads else []
        groups = {}
        for i in items:
            groups.setdefault(i["competency_key"], (i["competency"], []))[1].append(i)
        names = []
        if edits:
            spelled = {**{k: d["name"] for k, d in repo_competency_map.descriptions(conn).items()},
                       **repo_competency_map.forms(conn)[0]}
            names = [spelled[k] for k in sorted(spelled)]
        saved = request.query_params.get("saved")
        return templates.TemplateResponse(request, "library.html", {
            "edits": edits, "reads": reads, "groups": list(groups.values()), "names": names, "error": error,
            "typed": typed, "saved": tr("Матеріал прибрано.") if saved == "removed" else
            tr("Матеріал збережено.") if saved == "1" else None}, status_code=400 if error else 200)

    def keep(request, conn, item_id, form):
        email = request.session["email"]
        typed = {k: str(form.get(k) or "").strip() for k in ("title", "url", "competency")}
        typed["id"] = str(item_id) if item_id else None
        title, competency = " ".join(typed["title"].split()), competency_map.clean(typed["competency"])
        if not (0 < len(title) <= 200 and 0 < len(competency) <= 100):
            return library(request, conn, email, tr("Вкажіть назву (до 200 символів) і компетенцію (до 100)."), typed)
        url = competency_map.https_url(typed["url"])
        if url is None:
            return library(request, conn, email, tr("Посилання має починатися з https://, без пробілів, до 500 символів."),
                           typed)
        if not store.keep_material(conn, item_id, title, url, competency, competency_map.key(competency), email):
            return library(request, conn, email, tr("Цього матеріалу вже немає."), typed)
        return RedirectResponse(f"{LIBRARY}?saved=1", status_code=303)

    @app.get(LIBRARY)
    def read_library(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        return library(request, conn, email)

    @app.post(LIBRARY)
    async def add_material(request: Request, conn=Depends(allowed)):
        form = await request.form()
        return await run_in_threadpool(lambda: keep(request, conn, None, form))

    @app.post(LIBRARY + "/{item_id}")
    async def change_material(item_id: uuid.UUID, request: Request, conn=Depends(allowed)):
        form = await request.form()
        return await run_in_threadpool(lambda: keep(request, conn, item_id, form))

    @app.post(LIBRARY + "/{item_id}/remove")
    def drop_material(item_id: uuid.UUID, request: Request, conn=Depends(allowed)):
        if not store.remove_material(conn, item_id):
            return library(request, conn, request.session["email"], tr("Цього матеріалу вже немає."))
        return RedirectResponse(f"{LIBRARY}?saved=removed", status_code=303)
