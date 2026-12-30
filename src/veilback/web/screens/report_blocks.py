"""Cycle setting «which blocks the 360 report shows, in which order» (migration 0100) and whether the person confirms
reading it (0120). Admin only; draft only (the
database refuses later). No JS: a tick and a place per block. Below: the topic of every question, the same field as in
the form."""
import uuid

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from veilback.i18n import tr
from veilback.core.report_blocks import ALWAYS, BLOCKS, chosen, comments_unread, from_form
from veilback.core import competency
from veilback.web import cycle_frame, repo_cycles, repo_report_followup
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

SCOPE = "surveys_admin"
PATH = "/app/admin/cycles/{cycle_id}/report-blocks"
TOPICS_PATH = "/app/admin/cycles/{cycle_id}/report-topics"  # REP-6
TOPIC_MAX = 100  # as in the form (0093)
TITLES = {"scores": "Порівняння оцінок", "radar": "Радар", "trend": "Порівняння з попереднім циклом",
          "tips": "Поради для розвитку", "comments": "Відгуки"}


def register(app, repo, report_repo, get_conn, signed_in_email):
    def admin(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if SCOPE not in repo.get_scopes(conn, email):
            raise HTTPException(status_code=403, detail="not allowed")
        return conn

    def cycle_of(conn, cycle_id):
        cycle = report_repo.get_block_setting(conn, cycle_id)  # 360 cycles only
        if cycle is None:
            raise HTTPException(status_code=404)
        return cycle

    def page(request, conn, cycle_id, topics_error=None, posted=None):
        cycle = cycle_of(conn, cycle_id)
        questions = report_repo.get_questions(conn, cycle_id)
        topics = [{**q, "competency": posted.get(q["question_id"], q["competency"])} for q in questions] if posted else questions
        shown = chosen(cycle["report_blocks"])
        order = shown + [b for b in BLOCKS if b not in shown]
        return templates.TemplateResponse(request, "report_blocks.html", {
            "csrf": csrf_token(request), "frame": cycle_frame.build(request, conn, {**cycle, "id": cycle_id}, "rules"), "cycle": cycle, "cycle_id": cycle_id, "editable": cycle["status"] == "draft",
            "ack": cycle["ack_enabled"],
            "unread": comments_unread(repo_cycles.get_cycle(conn, cycle_id)),
            "saved": request.query_params.get("saved") == "1", "always": ALWAYS, "count": len(BLOCKS),
            "blocks": [{"key": b, "title": tr(TITLES[b]), "on": b in shown, "place": i + 1} for i, b in enumerate(order)],
            "topics": topics, "topics_form": report_repo.topics_form(questions), "topics_error": topics_error,
            "topic_names": [name for name, _ in competency.arrange(questions) if name],
            "follow": repo_report_followup.settings(conn, cycle_id)},
            status_code=409 if topics_error else 200)

    @app.get(PATH)
    def show(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        return page(request, conn, cycle_id)

    @app.post(TOPICS_PATH)
    async def save_topics(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        if (await run_in_threadpool(cycle_of, conn, cycle_id))["status"] != "draft":
            raise HTTPException(status_code=409, detail="the cycle is not a draft")
        form = await request.form()
        topics = {key[6:]: " ".join(str(v).split()) or None for key, v in form.items() if key.startswith("topic_")}
        if any(v and (len(v) > TOPIC_MAX or "\x00" in v) for v in topics.values()):
            raise HTTPException(status_code=400, detail="bad request")
        if not await run_in_threadpool(report_repo.set_topics, conn, cycle_id, str(form.get("form", "")), topics):
            return await run_in_threadpool(page, request, conn, cycle_id, tr(
                "Питання форми щойно змінилися, тому теми не збережено. Перевірте список і збережіть ще раз."), topics)
        return RedirectResponse(f"/app/admin/cycles/{cycle_id}/report-blocks?saved=1", status_code=303)

    @app.post(PATH)
    async def save(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        await run_in_threadpool(cycle_of, conn, cycle_id)
        form = await request.form()
        if not await run_in_threadpool(report_repo.set_report_blocks, conn, cycle_id, from_form(form),
                                       form.get("ack") == "1"):
            raise HTTPException(status_code=409, detail="the cycle is not a draft")
        await run_in_threadpool(repo_report_followup.save_settings, conn, cycle_id, form.get("tips_in_report") == "1",
                                form.get("low_reminder") == "1", 7 if form.get("low_reminder_days") == "7" else 3)
        return RedirectResponse(f"/app/admin/cycles/{cycle_id}/report-blocks?saved=1", status_code=303)
