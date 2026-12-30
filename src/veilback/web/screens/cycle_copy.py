"""«Копіювати цикл» (any 360 cycle, any status), «Завантажити питання» / «Експортувати питання» and «Шаблони форм».
surveys_admin only. A copy, a question upload and a template only ever write a draft (a template also its own row); an
upload is shown first and saved by a second click."""
import os
import uuid
from functools import partial

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, Response

from veilback.core import question_file
from veilback.i18n import tr
from veilback.jobs import ai_themes
from veilback.web.once import Once
from veilback.web import cycle_access, repo_copy
from veilback.web.screens.cycle_setup import MAX_NAME, MAX_QUESTIONS, ROLES, SCOPE
from veilback.web.screens.nominate import MAX_PEERS
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

SUFFIX = " (копія)"
PREFIX = "/app/admin/cycles/{cycle_id}"
TEXT_LABELS = {"title": "Коротка назва", "note": "Примітка", "text_self": "Для самооцінки",
               "text_manager": "Для керівника", "text_report": "Для підлеглих",
               "competency": "Компетенція"}
ONE_SOURCE = "Вставте текст або виберіть файл: щось одне."
TEMPLATES = "/app/admin/templates"
NAME_TAKEN = "Шаблон із такою назвою вже є."


def default_name(name: str) -> str:
    return name[:MAX_NAME - len(SUFFIX)] + SUFFIX


def coverage_refusal(rows: list[dict]) -> str | None:
    """The combined list obeys the rules of the setup form: not too long, every role has a question."""
    if len(rows) > MAX_QUESTIONS:
        return tr("Разом із наявними питань більше ніж {n}.", n=MAX_QUESTIONS)
    asked = {role for r in rows for role in r["roles"]}
    if missing := [tr(label) for role, label in ROLES.items() if role not in asked]:
        return tr("Кожна роль повинна мати хоча б одне питання. Без питань: {roles}.", roles=", ".join(missing))
    return None


def register(app, repo, get_conn, signed_in_email, test_mode, cycles, copies=repo_copy, dev_launch=False):
    def ai_allowed() -> bool:  # the same rule as the setup screen (P3)
        if bool(test_mode) or bool(getattr(app.state, "pulse_demo", False)):
            return True
        return bool(dev_launch) and (ai_themes.fake_selected(os.environ)
                                     or ai_themes.openrouter_selected(os.environ))

    once = Once()

    def admin(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if SCOPE not in repo.get_scopes(conn, email):
            raise HTTPException(status_code=403, detail="not allowed")
        request.state.reader = email
        return conn

    def cycle_360(conn, cycle_id):
        cycle = cycles.get_cycle(conn, cycle_id)
        if cycle is None or all(c["id"] != cycle_id for c in cycles.list_cycles(conn)):
            raise HTTPException(status_code=404)
        return cycle

    def draft_360(conn, cycle_id):
        cycle = cycle_360(conn, cycle_id)
        if cycle["status"] != "draft":
            raise HTTPException(status_code=409, detail="the cycle is not a draft")
        return cycle

    def page(request, template, status_code=200, **ctx):
        return templates.TemplateResponse(request, f"copy/{template}", {"csrf": csrf_token(request), "roles": {k: tr(v) for k, v in ROLES.items()},
                                                                    "error": None, **ctx}, status_code=status_code)

    @app.get(PREFIX + "/copy")
    def copy_form(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        cycle = cycle_360(conn, cycle_id)
        return page(request, "copy.html", cycle=cycle, name=default_name(cycle["name"]), people="none")

    @app.post(PREFIX + "/copy")
    async def copy(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        cycle = await run_in_threadpool(cycle_360, conn, cycle_id)
        form = await request.form()
        name = str(form.get("name") or "").strip()
        people = form.get("people") if form.get("people") in copies.PEOPLE else copies.PEOPLE[0]
        if not name or len(name) > MAX_NAME:
            return page(request, "copy.html", 400, cycle=cycle, name=name, people=people,
                        error=tr("Назва обовʼязкова, до {n} символів.", n=MAX_NAME))
        actor = request.session["email"]
        done = await run_in_threadpool(once, (actor, "copy", cycle_id, name, people),
                                       partial(copies.copy_cycle, conn, cycle_id, name, people, actor, MAX_PEERS,
                                               ai_allowed(), request.app.state.run_mode == "real"))
        if done is None:
            raise HTTPException(status_code=404)
        query = "&".join(f"{k}={int(done[k])}" for k in ("people", "gone", "peers", "skipped_peers", "approver_gone", "proposed"))
        if people != "none":  # ids only: the names of the people left out are read again by the page, never in a URL
            query += f"&source={cycle_id}&mode={people}"
        return RedirectResponse(f"/app/admin/cycles/{done['id']}/copied?{query}", status_code=303)

    @app.get(PREFIX + "/copied")
    def copied(cycle_id: uuid.UUID, request: Request, people: int = 0, gone: int = 0, peers: int = 0,
               skipped_peers: int = 0, approver_gone: int = 0, proposed: int = 0, source: uuid.UUID | None = None,
               mode: str = "", conn=Depends(admin)):
        cycle = cycle_360(conn, cycle_id)
        left, managers = {"people": [], "reviewers": []}, []
        if source:  # it names people of the source: only for somebody who administers that cycle too
            actor = request.session["email"]
            if source not in cycle_access.administered(conn, actor):
                raise HTTPException(status_code=404)
            left = copies.left_behind(conn, source, mode == "peers")
            managers = copies.not_carried(conn, source, cycle_id, actor)
        return page(request, "copied.html", cycle=cycle, people=people, gone=gone, peers=peers,
                    skipped_peers=skipped_peers, approver_gone=approver_gone, proposed=proposed, left=left,
                    managers=managers)

    def questions_page(request, conn, cycle, status_code=200, **ctx):
        return page(request, "questions.html", status_code, cycle=cycle,
                    existing=cycles.list_questions(conn, cycle["id"]), max_questions=MAX_QUESTIONS,
                    max_kb=question_file.MAX_BYTES // 1024, **ctx)

    @app.get(PREFIX + "/questions")
    def questions_form(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        return questions_page(request, conn, draft_360(conn, cycle_id), saved=request.query_params.get("added"))

    @app.post(PREFIX + "/questions/preview")
    async def preview(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        cycle = await run_in_threadpool(draft_360, conn, cycle_id)
        form = await request.form()
        text, upload = str(form.get("text") or ""), form.get("file")
        data, filename = b"", ""
        if upload is not None and not isinstance(upload, str) and upload.filename:
            data, filename = await upload.read(question_file.MAX_BYTES + 1), upload.filename
        if bool(filename) == bool(text.strip()):
            items, errors = [], [tr(ONE_SOURCE)]
        elif filename:
            items, errors = question_file.parse_file(filename, data)
        else:
            items, errors = question_file.parse_lines(text)
        if not errors:
            existing = await run_in_threadpool(cycles.list_questions, conn, cycle_id)
            if refusal := coverage_refusal([*existing, *items]):
                errors = [refusal]
        if errors:
            return await run_in_threadpool(questions_page, request, conn, cycle, 400, errors=errors, text=text)
        known = {q["text"] for q in await run_in_threadpool(cycles.list_questions, conn, cycle_id)}
        return await run_in_threadpool(
            questions_page, request, conn, cycle, items=items, payload=question_file.dump_json(items),
            texts={k: tr(v) for k, v in TEXT_LABELS.items()},
            known=known, dropped=not cycle["free_text"] and any(q["has_comment"] for q in items),
            has_open=any(not q.get("scored", True) for q in items))

    @app.post(PREFIX + "/questions/add")
    async def add(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        cycle = await run_in_threadpool(draft_360, conn, cycle_id)
        form = await request.form()
        items, errors = question_file.parse_json(str(form.get("payload") or ""))  # checked again
        if not errors:
            result, refusal = await run_in_threadpool(copies.add_questions, conn, cycle_id, items, coverage_refusal,
                                                      form.get("enable") == "1")
            if result == "not_draft":
                raise HTTPException(status_code=409, detail="the cycle is not a draft")
            errors = [refusal] if refusal else []
        if errors:
            return await run_in_threadpool(questions_page, request, conn, cycle, 400, errors=errors)
        return RedirectResponse(f"/app/admin/cycles/{cycle_id}?added={len(items)}&step=f", status_code=303)

    def from_page(request, conn, cycle, source_id, status_code=200, **ctx):
        """«Додати з попереднього циклу»: the other 360 cycles that have questions, and the chosen one's list."""
        sources = [c for c in cycle_access.only(conn, cycle_access.reader(request), repo.get_scopes(conn, cycle_access.reader(request)),
                                                     cycles.list_cycles(conn))
                   if c["id"] != cycle["id"] and c["question_count"]]
        source = next((c for c in sources if str(c["id"]) == source_id), None)
        return page(request, "from.html", status_code, cycle=cycle, sources=sources, source=source,
                    questions=cycles.list_questions(conn, source["id"]) if source else [],
                    known={q["text"] for q in cycles.list_questions(conn, cycle["id"])},
                    max_questions=MAX_QUESTIONS, **{"ticked": set(), "ask_text": False, **ctx})

    @app.get(PREFIX + "/questions/from")
    def from_form(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        return from_page(request, conn, draft_360(conn, cycle_id), request.query_params.get("source"))

    @app.post(PREFIX + "/questions/from")
    async def from_add(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        cycle = await run_in_threadpool(draft_360, conn, cycle_id)
        form = await request.form()
        source_id, ticked = str(form.get("source") or ""), set(form.getlist("pick"))
        sources = await run_in_threadpool(cycles.list_cycles, conn)  # 360 cycles only
        source = next((c for c in sources if str(c["id"]) == source_id and c["id"] != cycle_id), None)
        if source is None:
            raise HTTPException(status_code=404)
        items = [dict(q) for q in await run_in_threadpool(cycles.list_questions, conn, source["id"])
                 if str(q["position"]) in ticked]
        enable = form.get("enable") == "1"
        errors, ask_text = [], False
        if not items:
            errors = [tr("Позначте хоча б одне питання.")]
        elif not cycle["free_text"] and not enable and any(q["has_comment"] for q in items):
            ask_text = True  # a comment or an open question needs the free text: ask, do not drop it
        else:
            result, refusal = await run_in_threadpool(copies.add_questions, conn, cycle_id, items, coverage_refusal,
                                                      enable)
            if result == "not_draft":
                raise HTTPException(status_code=409, detail="the cycle is not a draft")
            errors = [refusal] if refusal else []
        if errors or ask_text:
            return await run_in_threadpool(partial(from_page, request, conn, cycle, source_id, 400, errors=errors,
                                                   ticked=ticked, ask_text=ask_text))
        return RedirectResponse(f"/app/admin/cycles/{cycle_id}?added={len(items)}&step=f", status_code=303)

    def templates_page(request, conn, cycle=None, status_code=200, **ctx):
        saved = [{**t, "count": len(question_file.parse_json(t["questions"])[0])} for t in copies.list_templates(conn)]
        return page(request, "templates.html", status_code, cycle=cycle, saved_templates=saved,
                    **{"name": "", "done": None, **ctx})

    def bad_name(name):
        return tr("Назва обовʼязкова, до {n} символів.", n=MAX_NAME) if not name or len(name) > MAX_NAME else None

    @app.get(TEMPLATES)
    def template_list(request: Request, cycle: uuid.UUID | None = None, conn=Depends(admin)):
        return templates_page(request, conn, cycle_360(conn, cycle) if cycle else None,
                              done=request.query_params.get("saved"))

    @app.post(TEMPLATES)
    async def template_save(request: Request, conn=Depends(admin)):
        form = await request.form()
        try:
            cycle_id = uuid.UUID(str(form.get("cycle") or ""))
        except ValueError:
            raise HTTPException(status_code=404) from None
        cycle = await run_in_threadpool(cycle_360, conn, cycle_id)
        name = str(form.get("name") or "").strip()
        error = bad_name(name)
        if not error:
            actor = request.session["email"]
            result, error = await run_in_threadpool(once, (actor, "template-save", cycle_id, name), partial(
                copies.save_template, conn, cycle_id, name, actor, coverage_refusal))
            if result == "name_taken":
                error = tr(NAME_TAKEN)
        if error:
            return await run_in_threadpool(partial(templates_page, request, conn, cycle, 400, error=error, name=name))
        return RedirectResponse(f"{TEMPLATES}?cycle={cycle_id}&saved=1", status_code=303)

    @app.post(TEMPLATES + "/{template_id}/use")
    async def template_use(template_id: uuid.UUID, request: Request, conn=Depends(admin)):
        name = str((await request.form()).get("name") or "").strip()
        error = bad_name(name)
        if not error:
            actor = request.session["email"]
            result, value = await run_in_threadpool(once, (actor, "template", template_id, name), partial(
                copies.create_from_template, conn, template_id, name, coverage_refusal, actor=actor))
            if result == "gone":
                raise HTTPException(status_code=404)
            if result == "ok":
                return RedirectResponse(f"/app/admin/cycles/{value}?step=f", status_code=303)
            error = value
        return await run_in_threadpool(partial(templates_page, request, conn, None, 400, error=error))

    @app.post(TEMPLATES + "/{template_id}/delete")
    async def template_delete(template_id: uuid.UUID, request: Request, conn=Depends(admin)):
        came_from = (await request.form()).get("cycle")  # the page was opened from a cycle: stay with its way back
        await run_in_threadpool(copies.delete_template, conn, template_id)
        try:
            query = f"?cycle={uuid.UUID(str(came_from))}" if came_from else ""
        except ValueError:
            query = ""
        return RedirectResponse(TEMPLATES + query, status_code=303)

    @app.get(PREFIX + "/questions.json")
    def export(cycle_id: uuid.UUID, conn=Depends(admin)):
        cycle_360(conn, cycle_id)
        body = question_file.dump_json(cycles.list_questions(conn, cycle_id))
        return Response(body, media_type="application/json; charset=utf-8", headers={
            "Content-Disposition": 'attachment; filename="questions.json"'})
