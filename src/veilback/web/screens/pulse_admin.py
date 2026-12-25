"""Pulse admin screens (slice 1): series from the fixed catalogue, waves, launch, close, results and CSV. Builder, launch
and close need `surveys_admin`; the series list, a wave's counts and the results are also open to `surveys_hr`.
Counts only, never a name or a list of who answered (P14). Launch needs what a 360 launch needs (three holders with an
active key, a TEST cycle in test mode, any cycle on dev). Real run mode never launches a wave."""
import contextvars
import csv
import io
import os
import uuid
from datetime import datetime, timezone
from functools import partial

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, Response

from veilback.core import notify
from veilback.core.pulse_aggregate import trend_total
from veilback.core.run_mode import DEV, TEST, mode_for
from veilback.i18n import tr
from veilback.web import cycle_access, dev_fake_fill, holders as holders_repo, launch_jobs, repo_act_as, repo_cycles, repo_pulse, testkeys
from veilback.web.demo import pulse as geometry
from veilback.web.once import Once
from veilback.web.screens.launch import signer_key_bits
from veilback.web.screens.report_export import safe
from veilback.web.screens.shell import templates
from veilback.web.settings import pulse_segments_enabled
from veilback.web.security import csrf_token

ADMIN, HR = "surveys_admin", "surveys_hr"
PREFIX = "/app/pulse"
NOT_AGGREGATED = "Результат з'явиться після закриття хвилі й підсумку."
REAL_OFF = "У реальному режимі пульс вимкнено: хвилі запускаються лише в тестовому режимі."


HIDDEN_CELL = "приховано"
SEGMENTS_OFF = "Розбивку результатів на цьому сервері вимкнено."
# dimension -> (CSV column, heading on the results page)
BY = {"department": ("department", "За підрозділами"), "location": ("location", "За локацією"),
      "tenure": ("tenure", "За стажем роботи")}


def issued_label(wave) -> str:
    """Ballots issued before aggregation: nothing while the wave is launched, not even a range, because any figure that
    moves tells a watcher who just took a ballot (N8). Exact once it is closed."""
    return tr("буде видно після закриття") if wave["status"] == "launched" else str(wave["issued_live"])


def register(app, repo, get_conn, signed_in_email, test_mode, master_key=None, dev_launch=False,
             bits=None, pulse=repo_pulse, holders=holders_repo, cycles=repo_cycles, today=None, test_keys=None, segments=None,
             *, connect, test_fill=False):
    mode = mode_for(test_mode, dev_launch)
    # None = the deployment setting (load_settings refuses it in real mode, and real mode launches no wave at all)
    segments = pulse_segments_enabled(os.environ) if segments is None else bool(segments)

    def tk_enabled() -> bool:  # None = the setting as screens.launch recorded it (web.py wires it there)
        return bool(test_keys) if test_keys is not None else testkeys.enabled_on(app)
    bits = bits if bits is not None else signer_key_bits(mode)
    today = today or (lambda: notify.today_kyiv(datetime.now(timezone.utc)))

    once = Once()

    def staff(allowed):
        def dep(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
            if not set(allowed) & set(repo.get_scopes(conn, email)):
                raise HTTPException(status_code=403, detail="not allowed")
            request.state.reader = email
            return conn
        return dep

    admin, viewer = staff((ADMIN,)), staff((ADMIN, HR))

    def page(request, name, conn, status=200, **ctx):
        can_edit = ADMIN in repo.get_scopes(conn, signed_in_email(request, conn))
        return templates.TemplateResponse(request, name, {
            "csrf": csrf_token(request), "can_edit": can_edit, "p": pulse, "thresholds": pulse.THRESHOLDS,
            "error": None, **ctx}, status_code=status)

    def wave_or_404(conn, cycle_id, request):
        w = pulse.get_wave(conn, cycle_id)
        if w is None or cycle_access.hidden_draft(conn, cycle_id, w, cycle_access.reader(request)):
            raise HTTPException(status_code=404)
        return w

    @app.get(PREFIX + "/new")
    def builder(request: Request, conn=Depends(admin)):
        return page(request, "pulse_builder.html", conn, series=pulse.list_series(conn), catalogue=pulse.CATALOGUE)

    @app.get(PREFIX + "/results")
    def series_list(request: Request, conn=Depends(viewer)):
        return page(request, "pulse_builder.html", conn, series=pulse.list_series(conn), catalogue=pulse.CATALOGUE)

    @app.post(PREFIX + "/series")
    async def create_series(request: Request, email: str = Depends(signed_in_email), conn=Depends(admin)):
        form = await request.form()
        try:
            key = await run_in_threadpool(pulse.person_key, conn, email)
            if key is None:
                raise pulse.Refused(tr("Вас немає в довіднику."), 403)
            name, template = form.get("name"), form.get("template")
            sid = await run_in_threadpool(once, (key, "series", (name or "").strip(), template),
                                          partial(pulse.create_series, conn, name, template, key))
        except pulse.Refused as e:
            return page(request, "pulse_builder.html", conn, e.status, error=tr(e.message),
                        series=pulse.list_series(conn), catalogue=pulse.CATALOGUE)
        return RedirectResponse(f"{PREFIX}/series/{sid}", status_code=303)

    def series_ctx(request, conn, series_id, **extra):
        series = pulse.get_series(conn, series_id)
        if series is None:
            raise HTTPException(status_code=404)
        results = pulse.series_results(conn, series_id)
        qs = pulse.CATALOGUE[series["template_code"]]["questions"]
        email = cycle_access.reader(request)
        waves = cycle_access.only(conn, email, repo.get_scopes(conn, email),
                                  pulse.list_waves(conn, series_id), cycle_access.HR_TOO, "cycle_id")
        shown = {w["wave_no"] for w in waves}
        results = [r for r in results if r[0] in shown]
        return {"series": series, "waves": waves, "min_close": pulse.earliest_close(today(), mode == "real"), "real_mode": mode == "real",
                "options": mode != "real", "segments_on": segments, "test_mode": test_mode,
                "departments": pulse.department_counts(conn), "form": None,
                "trends": [{"code": c, "scale": s, "points": trend_total(results, c)} for c, s in qs], **extra}

    @app.get(PREFIX + "/series/{series_id}")
    def series_page(series_id: uuid.UUID, request: Request, conn=Depends(viewer)):
        return page(request, "pulse_series.html", conn, **series_ctx(request, conn, series_id))

    @app.post(PREFIX + "/series/{series_id}/waves")
    async def draft_wave(series_id: uuid.UUID, request: Request, conn=Depends(admin)):
        form = await request.form()
        try:
            closes_on = pulse.parse_close_date(form.get("closes_on"), today(), mode == "real")
            dimension = form.get("dimension") or "none"  # no choice offered or made: no breakdown
            open_question = form.get("open_question") == "1"
            if mode == "real" and (open_question or dimension != "none"):  # both are test and dev only
                raise pulse.Refused(tr(REAL_OFF))
            if dimension != "none" and not segments:
                raise pulse.Refused(tr(SEGMENTS_OFF))
            name = form.get("name")
            audience = form.get("audience") or "all"
            picks = await run_in_threadpool(pulse.audience_picks, conn, audience, form.getlist("department"),
                                            form.get("people_list") or "")
            cid = await run_in_threadpool(
                once, (series_id, (name or "").strip(), closes_on, dimension, open_question, audience, tuple(picks)),
                partial(pulse.draft_wave, conn, series_id, name, closes_on, dimension, open_question, audience, picks,
                        actor=cycle_access.reader(request)))
        except pulse.Refused as e:
            kept = {"audience": form.get("audience") or "all", "departments": form.getlist("department"),
                    "people_list": form.get("people_list") or ""}
            return page(request, "pulse_series.html", conn, e.status,
                        **series_ctx(request, conn, series_id, error=tr(e.message), form=kept, typed=dict(form)))
        return RedirectResponse(f"{PREFIX}/waves/{cid}", status_code=303)

    def wave_ctx(conn, wave, **extra):
        draft = wave["status"] == "draft"
        system = not draft and testkeys.is_flagged(conn, wave["cycle_id"])  # the flag alone decides the warning
        extra = {"test_keys_option": draft and tk_enabled(), "system_keys": system, "no_anonymity": tr(testkeys.NO_ANONYMITY),
                 "system_holder": tr(testkeys.SYSTEM_HOLDER),
                 "acted_note": None if draft else repo_act_as.note(conn, wave["cycle_id"]), **extra}
        picks = pulse.audience_labels(conn, wave["cycle_id"]) if wave["audience_kind"] != "all" else []
        asked = tr(pulse.AUDIENCES[wave["audience_kind"]])
        if picks:
            asked += ": " + (", ".join(picks) if wave["audience_kind"] == "departments" else str(len(picks)))
        return {"wave": wave, "questions": pulse.wave_questions(conn, wave["cycle_id"]), "asked": asked,
                "candidates": holders.list_candidates(conn) if draft else [], "dev_launch": dev_launch,
                "launching": draft and launch_jobs.is_running(wave["cycle_id"]),
                "error": launch_jobs.failure(wave["cycle_id"]) if draft else None,
                "issued": None if draft else issued_label(wave),
                "real_off": mode == "real", "test_mode": test_mode, "segments_on": segments,
                "overlap": pulse.overlap_warning(conn, wave["cycle_id"]) if draft and segments and mode != "real" else None,
                "code": pulse.launched_code(conn, wave["cycle_id"]) if wave["status"] == "launched" else None,
                "frozen": [{**dict(h), "fp": holders.display_fp(h["fingerprint"])}
                           for h in holders.list_cycle_holders(conn, wave["cycle_id"])] if wave["status"] != "draft" else [], **extra}

    @app.get(PREFIX + "/waves/{cycle_id}")
    def wave_page(cycle_id: uuid.UUID, request: Request, conn=Depends(viewer)):
        wave = wave_or_404(conn, cycle_id, request)
        return page(request, "pulse_wave.html", conn, fill=test_fill and mode != "real" and wave["status"] == "launched" and wave["test_keys"],
                    reminded=request.query_params.get("reminded"), fill_state=request.query_params.get("fakefill"), fill_result=dev_fake_fill.last_result(cycle_id),
                    **wave_ctx(conn, wave))

    @app.post(PREFIX + "/waves/{cycle_id}/launch")
    async def launch(cycle_id: uuid.UUID, request: Request, email: str = Depends(signed_in_email), conn=Depends(admin)):
        wave = wave_or_404(conn, cycle_id, request)
        form = await request.form()
        picks = [form.get(f"holder{i}") or "" for i in (1, 2, 3)]
        if launch_jobs.is_running(cycle_id):  # a second click while the first one works
            return RedirectResponse(f"{PREFIX}/waves/{cycle_id}", status_code=303)
        try:
            if mode == "real":  # the real-mode gate is Python, not SQL (design: Modes)
                raise pulse.Refused(tr(REAL_OFF))
            if master_key is None:
                raise pulse.Refused(tr("Запуск не налаштовано (немає майстер-ключа)."), 503)
            ctx = contextvars.copy_context()  # the launch thread starts without the request language
            if form.get("test_keys") == "1":  # system-held keys: the same three admissions as a 360 cycle, then one transaction
                testkeys.require_admission({"name": wave["name"], "status": wave["status"]}, test_mode, dev_launch, tk_enabled())
                await launch_jobs.run(cycle_id, connect, lambda c: ctx.run(
                    testkeys.launch_wave, c, cycle_id, email, master_key, bits, partial(pulse.launch_wave, segments=segments)))
                return RedirectResponse(f"{PREFIX}/waves/{cycle_id}", status_code=303)
            active = {r["email"]: r for r in await run_in_threadpool(holders.list_candidates, conn)}
            admins = await run_in_threadpool(holders.admin_emails, conn)
            # the 360 rule set, unchanged: TEST name in test mode, any name on dev
            probe = {"name": wave["name"], "status": wave["status"]}
            try:
                rows = holders.check_launch(probe, test_mode, picks, active, admins, allow_two=dev_launch)
            except holders.Refused as e:
                raise pulse.Refused(e.message, e.status) from None
            holders.check_keys_intact(rows, master_key)
            keys = holders.build_keys(cycle_id, rows)
            await launch_jobs.run(cycle_id, connect, lambda c: ctx.run(
                pulse.launch_wave, c, cycle_id, email, rows, master_key, bits, keys, segments=segments))
        except (pulse.Refused, holders.Refused) as e:
            if e.message in (tr("Хвиля вже не чернетка."), holders.NOT_DRAFT, tr(holders.NOT_DRAFT)):  # a second click on a launch that went through
                return RedirectResponse(f"{PREFIX}/waves/{cycle_id}", status_code=303)
            return page(request, "pulse_wave.html", conn, e.status, **wave_ctx(conn, wave, error=tr(e.message)))
        return RedirectResponse(f"{PREFIX}/waves/{cycle_id}", status_code=303)

    @app.post(PREFIX + "/waves/{cycle_id}/close")
    async def close(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        wave_or_404(conn, cycle_id, request)
        if not await run_in_threadpool(cycles.close_cycle, conn, cycle_id):
            raise HTTPException(status_code=409, detail="the wave is not launched")
        return RedirectResponse(f"{PREFIX}/waves/{cycle_id}", status_code=303)

    if test_fill and mode != "real":  # no route in real mode or with SURVEYS_TEST_FILL off (404), like the 360 fill
        @app.post(PREFIX + "/waves/{cycle_id}/fake-fill")
        def fake_fill(cycle_id: uuid.UUID, request: Request, email: str = Depends(signed_in_email), conn=Depends(admin)):
            wave = wave_or_404(conn, cycle_id, request)
            if wave["status"] != "launched":
                raise HTTPException(status_code=409, detail="the wave is not launched")
            if not wave["test_keys"]:  # the canned texts would single out the real ones; only this form says "no anonymity"
                raise HTTPException(status_code=409, detail="only a wave with system-held keys is filled")
            if master_key is None:
                raise HTTPException(status_code=503, detail="issuance is not configured")
            base = f"{PREFIX}/waves/{cycle_id}"
            if dev_fake_fill.is_running(cycle_id):
                return RedirectResponse(f"{base}?fakefill=running", status_code=303)
            todo = dev_fake_fill.plan_wave(conn, cycle_id)
            holders.audit(conn, cycle_id, dev_fake_fill.ACTION, email, f"за тих, хто не відповідав: форм {len(todo)}")
            dev_fake_fill.start_background(connect, master_key, cycle_id, todo, run=dev_fake_fill.run_wave_fill,
                                           modes=(mode,))
            return RedirectResponse(f"{base}?fakefill=started", status_code=303)

    @app.post(PREFIX + "/waves/{cycle_id}/remind")
    async def remind(cycle_id: uuid.UUID, request: Request, email: str = Depends(signed_in_email), conn=Depends(viewer)):
        """K9/X7, as for a 360 cycle: one reminder to the whole audience at the next slot, at most once a day. The answer
        is the same whoever has answered; nothing is counted or logged about it."""
        wave = await run_in_threadpool(wave_or_404, conn, cycle_id, request)
        if wave["status"] != "launched":
            raise HTTPException(status_code=409, detail="the wave is not launched")
        queued = await run_in_threadpool(holders.record_reminders, conn, cycle_id, email)
        return RedirectResponse(f"{PREFIX}/waves/{cycle_id}?reminded={'queued' if queued else 'already'}", status_code=303)

    def aggregated_result(conn, cycle_id, request):
        wave = wave_or_404(conn, cycle_id, request)
        res = pulse.wave_result(conn, cycle_id) if wave["status"] != "launched" and wave["aggregated"] else None
        if res is None:  # P18: nothing before close + aggregation
            raise HTTPException(status_code=409, detail=tr(NOT_AGGREGATED))
        return wave, res

    @app.get(PREFIX + "/waves/{cycle_id}/results")
    def results(cycle_id: uuid.UUID, request: Request, conn=Depends(viewer)):
        wave, res = aggregated_result(conn, cycle_id, request)
        cards = []
        for q in res.questions:
            card = {"code": q.code, "shown": q.shown, "q": q, "gauge": None}
            if q.shown and q.enps is not None:
                card["gauge"] = geometry.gauge(q.enps.score)
            cards.append(card)
        rows = pulse.segment_results(conn, cycle_id)
        column, heading = BY.get(wave.get("seg_dim"), BY["department"])
        return page(request, "pulse_results.html", conn, wave=wave, res=res, cards=cards,
                    open_question=bool(wave.get("open_question")),
                    texts=pulse.open_answers(conn, cycle_id) if wave.get("open_question") else [], by=(column, tr(heading)),
                    segments=rows,
                    no_anonymity=tr(testkeys.NO_ANONYMITY) if testkeys.is_flagged(conn, cycle_id) else None,
                    acted_note=repo_act_as.note(conn, cycle_id),
                    series=pulse.get_series(conn, wave["series_id"]))

    @app.get(PREFIX + "/waves/{cycle_id}/results.csv")
    def results_csv(cycle_id: uuid.UUID, request: Request, email: str = Depends(signed_in_email), conn=Depends(viewer)):
        wave, res = aggregated_result(conn, cycle_id, request)
        out = io.StringIO()
        w = csv.writer(out, lineterminator="\n")
        w.writerow(["wave_no", "question", "metric", "value"])
        for q, metric, value in pulse.shown_cells(res):
            w.writerow([wave["wave_no"], q, metric, value])
        by_segment = pulse.segment_results(conn, cycle_id)
        if by_segment:  # a second table; a hidden cell has no n and no score
            w.writerow([])
            w.writerow(["wave_no", "question", BY.get(wave.get("seg_dim"), BY["department"])[0], "n", "score"])
            for q in res.questions:
                if not q.shown:
                    continue
                for label, cells in by_segment:
                    n, score = cells.get(q.code, (HIDDEN_CELL, ""))
                    w.writerow([wave["wave_no"], q.code, safe(label), n, score])
        texts = pulse.open_answers(conn, cycle_id) if wave.get("open_question") else []
        if texts:  # its own table: never beside a score or a label
            w.writerow([])
            w.writerow(["wave_no", "open_answer"])
            w.writerows([wave["wave_no"], safe(t)] for t in texts)
        holders.audit(conn, cycle_id, "pulse_export", email, "csv")
        return Response(out.getvalue(), media_type="text/csv; charset=utf-8", headers={
            "Content-Disposition": f'attachment; filename="pulse-wave-{wave["wave_no"]}.csv"', "Cache-Control": "no-store"})
