"""«Змінити або скасувати»: delete a draft, rename, move the deadline, cancel (360 cycles and pulse waves), delete a
series, delete a finished test cycle from the archive (0142), close and reopen the access to the reports of a finished
cycle (0270, every run mode, real cycles too). surveys_admin only. Rename and cancel: test and dev run modes only, never a real cycle. A draft that is not a real
run can be deleted in every run mode (it has no answers and no keys). A launched real 360 cycle, in real mode, has one
change: its deadline moves later (migration 0091). An archived test cycle can be deleted in every run mode, a real one
never (0270). The SQL (0076, 0091) refuses on its own; this screen adds the run
mode, which the database does not know."""
import uuid
from datetime import datetime, timezone

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from veilback.core import cycle_kind, notify
from veilback.i18n import tr
from veilback.web import cycle_access, cycle_frame, repo_act_as, repo_manage, repo_pulse, repo_team_report
from veilback.web.screens.cycle_setup import closes_input, closes_raw_of, parse_closes_at
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

PREFIX = "/app/admin/manage"
REAL_REFUSED = "Для справжнього циклу та в реальному режимі ця дія з порталу недоступна."
REFUSALS = {
    "not_found": "Цього вже немає: можливо, його щойно видалили.",
    "real": REAL_REFUSED,
    "status": "Стан уже змінився, і ця дія тепер неможлива. Нічого не змінено.",
    "not_finished": "Видалити можна лише завершений цикл: опублікований або скасований. Нічого не змінено.",
    "not_archived": "Спершу перенесіть цикл в архів. Нічого не змінено.",
    "name": "Назва не збігається. Введіть її точно так, як показано. Нічого не змінено.",
    "bad_name": "Назва обовʼязкова, до 200 символів.",
    "past": "Дедлайн має бути в майбутньому.",
    "too_early": "Новий дедлайн має бути не раніше завтрашнього дня.",
    "earlier": "Дедлайн справжнього циклу можна лише відсунути: нова дата має бути пізнішою за теперішню.",
    "earlier_test": "Дедлайн можна лише відсунути: нова дата має бути пізнішою за теперішню.",
    "denied": "Дедлайн продовжують адміністратор або HR. Нічого не змінено.",
    "too_far": "Новий дедлайн має бути не пізніше ніж за 180 днів від сьогодні.",
    "already": "Скасування вже замовлено.",
    "opened": "Результати вже відкрито, цикл не скасовується.",
    "opening": "Зараз відкрите вікно відкриття результатів: спершу скасуйте його. Нічого не змінено.",
    "reason": "Вкажіть причину (до 500 символів).",
}
DONE = {"renamed": "Назву змінено.", "deadline": "Дедлайн змінено: учасники бачать нову дату.",
        "access_closed": "Доступ до звітів закрито.", "access_open": "Доступ до звітів повернуто.",
        "cancel": "Скасування замовлено. Службова задача знищить відповіді непрочитаними."}
NAME_KEEPS_TEST = "У тестовому режимі назва запущеного циклу має починатися з TEST."


PAST_ORIGINALS = ("Дедлайн не змінено. Оригінали коментарів для порівняння зберігають лише до {date}, і цю дату не "
                  "змінити. Оберіть дедлайн раніше за неї.")


def originals_until(conn, cycle_id):
    row = conn.execute("SELECT n.kept_until AS day FROM comment_notice(%s) n", (cycle_id,)).fetchone()
    return row["day"] if row else None


def register(app, repo, get_conn, signed_in_email, mode: str, store=repo_manage, today=None):
    today = today or (lambda: notify.today_kyiv(datetime.now(timezone.utc)))

    def admin(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if not cycle_access.RIGHTS & repo.get_scopes(conn, email):  # which of the two counts: `cycle_access.gate`
            raise HTTPException(status_code=403, detail="not allowed")
        return conn

    def mover(request: Request, cycle_id: uuid.UUID, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        """An administrator of this cycle; or HR, who on this screen only extends the deadline of a running cycle with
        the new rules (also an HR person who administers other cycles)."""
        scopes = repo.get_scopes(conn, email)
        if not cycle_access.RIGHTS & scopes or ("surveys_hr" in scopes
                                             and not cycle_access.administers(conn, email, cycle_id)):  # 0207
            cycle = store.get_cycle(conn, cycle_id) if "surveys_hr" in scopes else None
            if not (cycle and extends(cycle)):
                raise HTTPException(status_code=403, detail="not allowed")
            request.state.deadline_only = True
        return conn

    def extends(cycle) -> bool:
        """The deadline of this cycle is extended by an administrator or HR (0197)."""
        return cycle["kind"] == "360" and cycle["status"] == "launched" and bool(cycle.get("owner_rules"))

    def series_admin(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if cycle_access.PULSE not in repo.get_scopes(conn, email):  # a series without waves has no cycle to ask about
            raise HTTPException(status_code=403, detail="not allowed")
        return conn

    def cycle_or_404(conn, cycle_id):
        cycle = store.get_cycle(conn, cycle_id)
        if cycle is None:
            raise HTTPException(status_code=404)
        return cycle

    def series_or_404(conn, series_id):
        series = store.get_series(conn, series_id)
        if series is None:
            raise HTTPException(status_code=404)
        return series

    def page(request, template, status_code=200, error=None, **ctx):
        done = DONE.get(request.query_params.get("done"))
        return templates.TemplateResponse(request, template, {
            "csrf": csrf_token(request), "error": tr(error), "done": done and tr(done), **ctx},
            status_code=status_code)

    def cycle_page(request, conn, cycle_id, status_code=200, error=None):
        cycle = cycle_or_404(conn, cycle_id)
        return page(request, "manage.html", status_code, error, cycle=cycle, extends=extends(cycle),
                    frame=None if cycle.get("kind") == "pulse" else cycle_frame.build(request, conn, cycle, "rules"),
                    deadline_only=getattr(request.state, "deadline_only", False),
                    team_intro_link=repo_team_report.may_edit_intro(
                        conn, cycle_access.reader(request), repo.get_scopes(conn, cycle_access.reader(request)), cycle_id,
                        getattr(request.app.state, "team_reports", False)),
                    acted_note=repo_act_as.note(conn, cycle_id),
                    allowed=changeable(cycle), deletable=deletable(cycle), real_deadline=real_deadline(cycle), erase=erase_state(cycle),
                    closes_value=closes_input(cycle["closes_at"]), reason=getattr(request.state, "reason", ""),
                    min_close=repo_pulse.earliest_close(today(), mode == "real"))

    def series_page(request, conn, series_id, status_code=200, error=None):
        return page(request, "manage_series.html", status_code, error, series=series_or_404(conn, series_id),
                    allowed=mode != "real")

    def refuse(code: str) -> int:
        return {"not_found": 404, "name": 400, "bad_name": 400, "past": 400, "too_early": 400, "earlier": 400, "too_far": 400,
                "earlier_test": 400, "denied": 403,
                "reason": 400}.get(code, 409)

    def changeable(cycle) -> bool:
        return mode != "real" and not cycle["real_run"]

    def deletable(cycle) -> bool:
        return cycle["status"] == "draft" and not cycle["real_run"]

    def erase_state(cycle) -> str | None:
        """'ready' = may be deleted here, 'archive' = after it is archived, None = not a finished 360 cycle of this mode."""
        if cycle["kind"] != "360" or cycle["status"] not in ("released", "abandoned") or cycle["real_run"]:
            return None
        return "ready" if cycle.get("archived_at") else "archive"

    def real_deadline(cycle) -> bool:
        return mode == "real" and cycle["real_run"] and cycle["kind"] == "360" and cycle["status"] == "launched"

    async def act(request: Request, conn, cycle_id, also=lambda cycle: False):
        """Common part of every cycle action: the mode and real-run gate (`also` = what else this action may do)."""
        cycle = await run_in_threadpool(cycle_or_404, conn, cycle_id)
        if not (changeable(cycle) or also(cycle)):
            return await run_in_threadpool(cycle_page, request, conn, cycle_id, 409, tr(REAL_REFUSED))
        return cycle, await request.form()

    async def result(request, conn, cycle_id, code, done):
        if code != "ok":
            return await run_in_threadpool(cycle_page, request, conn, cycle_id, refuse(code), tr(REFUSALS[code]))
        return RedirectResponse(f"{PREFIX}/{cycle_id}?done={done}", status_code=303)

    @app.get(PREFIX + "/{cycle_id}")
    def manage_page(cycle_id: uuid.UUID, request: Request, conn=Depends(mover)):
        return cycle_page(request, conn, cycle_id)

    @app.post(PREFIX + "/{cycle_id}/rename")
    async def rename(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        got = await act(request, conn, cycle_id)
        if not isinstance(got, tuple):
            return got
        cycle, form = got
        name = (form.get("name") or "").strip()
        # a test-mode cycle must keep a test name after launch, or close and results would be refused for it
        if mode == "test" and cycle["status"] != "draft" and not cycle_kind.is_test_cycle(name):
            return await run_in_threadpool(cycle_page, request, conn, cycle_id, 400, tr(NAME_KEEPS_TEST))
        code = await run_in_threadpool(store.rename, conn, cycle_id, request.session["email"], name)
        return await result(request, conn, cycle_id, code, "renamed")

    @app.post(PREFIX + "/{cycle_id}/deadline")
    async def deadline(cycle_id: uuid.UUID, request: Request, conn=Depends(mover)):
        got = await act(request, conn, cycle_id, real_deadline)
        if not isinstance(got, tuple):
            return got
        cycle, form = got
        if cycle["kind"] == "pulse":  # a date, by the same earliest-date rule as a new wave
            try:
                day = repo_pulse.parse_close_date(form.get("closes_on"), today(), mode == "real")
            except repo_pulse.Refused as e:
                return await run_in_threadpool(cycle_page, request, conn, cycle_id, e.status, e.message)
            closes = parse_closes_at(f"{day.isoformat()}T23:59")
        else:
            closes = parse_closes_at(closes_raw_of(form))
        kept = None if conn is None or closes is None else await run_in_threadpool(originals_until, conn, cycle_id)
        if kept and closes.date() >= kept:  # nothing would be stored (0334), although people were told it is kept
            return await run_in_threadpool(cycle_page, request, conn, cycle_id, 409,
                                           tr(PAST_ORIGINALS, date=kept.strftime("%d.%m.%Y")))
        if cycle["real_run"]:  # typed confirmation; the database checks "only later, not before tomorrow"
            code = await run_in_threadpool(store.move_real_deadline, conn, cycle_id, request.session["email"], closes,
                                           (form.get("confirm_name") or "").strip())
        else:
            code = await run_in_threadpool(store.move_deadline, conn, cycle_id, request.session["email"], closes)
            code = "earlier_test" if code == "earlier" else code
        return await result(request, conn, cycle_id, code, "deadline")

    @app.post(PREFIX + "/{cycle_id}/cancel")
    async def cancel(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        got = await act(request, conn, cycle_id)
        if not isinstance(got, tuple):
            return got
        _, form = got
        request.state.reason = form.get("reason") or ""  # a refused cancel keeps it
        code = await run_in_threadpool(store.request_cancel, conn, cycle_id, request.session["email"],
                                       (form.get("confirm_name") or "").strip(), (form.get("reason") or "").strip())
        return await result(request, conn, cycle_id, code, "cancel")

    @app.post(PREFIX + "/{cycle_id}/delete")
    async def delete(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        got = await act(request, conn, cycle_id, deletable)
        if not isinstance(got, tuple):
            return got
        cycle, form = got
        code = await run_in_threadpool(store.delete_draft, conn, cycle_id, request.session["email"],
                                       (form.get("confirm_name") or "").strip())
        if code != "ok":
            return await result(request, conn, cycle_id, code, "")
        back = f"/app/pulse/series/{cycle['series_id']}" if cycle["kind"] == "pulse" else "/app/admin/cycles"
        return RedirectResponse(back, status_code=303)

    @app.post(PREFIX + "/{cycle_id}/report-access")
    async def report_access(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        await run_in_threadpool(cycle_or_404, conn, cycle_id)
        form = await request.form()
        closed = form.get("action") != "open"
        request.state.reason = form.get("reason") or ""
        code = await run_in_threadpool(store.set_access_closed, conn, cycle_id, request.session["email"], closed,
                                       request.state.reason.strip())
        return await result(request, conn, cycle_id, code, "access_closed" if closed else "access_open")

    @app.post(PREFIX + "/{cycle_id}/delete-finished")
    async def delete_finished(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        got = await act(request, conn, cycle_id, lambda cycle: erase_state(cycle) is not None)
        if not isinstance(got, tuple):
            return got
        _, form = got
        code = await run_in_threadpool(store.delete_finished, conn, cycle_id, request.session["email"],
                                       (form.get("confirm_name") or "").strip())
        if code != "ok":
            return await result(request, conn, cycle_id, code, "")
        return RedirectResponse("/app/admin/cycles?view=archive&deleted=1", status_code=303)

    @app.get(PREFIX + "/series/{series_id}")
    def manage_series(series_id: uuid.UUID, request: Request, conn=Depends(series_admin)):
        return series_page(request, conn, series_id)

    @app.post(PREFIX + "/series/{series_id}/delete")
    async def delete_series(series_id: uuid.UUID, request: Request, conn=Depends(series_admin)):
        await run_in_threadpool(series_or_404, conn, series_id)
        if mode == "real":
            return await run_in_threadpool(series_page, request, conn, series_id, 409, tr(REAL_REFUSED))
        form = await request.form()
        code = await run_in_threadpool(store.delete_series, conn, series_id, request.session["email"],
                                       (form.get("confirm_name") or "").strip())
        if code != "ok":
            return await run_in_threadpool(series_page, request, conn, series_id, refuse(code), tr(REFUSALS[code]))
        return RedirectResponse("/app/pulse/results", status_code=303)
