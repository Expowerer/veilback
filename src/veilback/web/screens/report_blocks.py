"""Cycle setting «which blocks the 360 report shows, in which order» (migration 0100). Admin only; draft only (the
database refuses later). No JS: a tick and a place per block."""
import uuid

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from veilback.i18n import tr
from veilback.core.report_blocks import ALWAYS, BLOCKS, chosen, comments_unread, from_form
from veilback.web import repo_cycles
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

SCOPE = "surveys_admin"
PATH = "/app/admin/cycles/{cycle_id}/report-blocks"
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

    @app.get(PATH)
    def show(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        cycle = cycle_of(conn, cycle_id)
        shown = chosen(cycle["report_blocks"])
        order = shown + [b for b in BLOCKS if b not in shown]
        return templates.TemplateResponse(request, "report_blocks.html", {
            "csrf": csrf_token(request), "cycle": cycle, "cycle_id": cycle_id, "editable": cycle["status"] == "draft",
            "unread": comments_unread(repo_cycles.get_cycle(conn, cycle_id)),
            "saved": request.query_params.get("saved") == "1", "always": ALWAYS, "count": len(BLOCKS),
            "blocks": [{"key": b, "title": tr(TITLES[b]), "on": b in shown, "place": i + 1} for i, b in enumerate(order)]})

    @app.post(PATH)
    async def save(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        await run_in_threadpool(cycle_of, conn, cycle_id)
        form = await request.form()
        if not await run_in_threadpool(report_repo.set_report_blocks, conn, cycle_id, from_form(form)):
            raise HTTPException(status_code=409, detail="the cycle is not a draft")
        return RedirectResponse(f"/app/admin/cycles/{cycle_id}/report-blocks?saved=1", status_code=303)
