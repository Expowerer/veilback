"""Launch of a 360 cycle (RULES K1, K3, K4, K7) and the queued all-participants reminder (K9/X7; the sender container
mails it). Admin scope (R1). The launch picks 3 holders that each have an active key (K3), wraps one Shamir share to
each (K4) and shows the frozen fingerprints (K7). Which cycle may launch is core/cycle_kind.launch_refusal: a TEST cycle in
test mode, any cycle on dev (K10, K10.1), a real 360 cycle only in real mode with the deployment setting on."""
import os
import uuid
from datetime import datetime, timezone

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from veilback.core.rule_switches import is_on
from veilback.core.report_blocks import comments_unread
from veilback.core.run_mode import REAL, mode_for
from veilback.i18n import tr
from veilback.web import access, comment_summaries, cycle_frame, holders as holders_repo, launch_jobs, repo_cycles, repo_rules, repo_scores, testkeys
from veilback.web.screens import answer_form
from veilback.web.screens.holder_code import announce_state
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

SCOPE = "surveys_admin"
REMIND_SCOPES = {"surveys_admin", "surveys_hr"}
ENV_KEY_BITS = "SURVEYS_SIGNER_KEY_BITS"
TEST_KEY_BITS = 2048  # test and dev modes: fast, the cycle holds demo data only
REAL_KEY_BITS = 2048  # real mode: 4096-bit safe primes take far too long inside a request; a deployment may still ask for them
MIN_KEY_BITS = 2048


def signer_key_bits(mode: str, env=None) -> int:
    """Modulus size of the per-cycle signing keys: env SURVEYS_SIGNER_KEY_BITS, else 2048 in every mode. A value
    that is not a multiple of 16 in 2048..8192 refuses to start."""
    env = os.environ if env is None else env
    raw = (env.get(ENV_KEY_BITS) or "").strip()
    if not raw:
        return REAL_KEY_BITS if mode == "real" else TEST_KEY_BITS
    try:
        bits = int(raw)
    except ValueError:
        bits = 0
    if bits < MIN_KEY_BITS or bits > 8192 or bits % 16:
        raise RuntimeError(f"{ENV_KEY_BITS} must be a multiple of 16 between {MIN_KEY_BITS} and 8192")
    return bits


AFTER_DEADLINE = "Дедлайн минув: продовжте його або закрийте збір."


def register(app, repo, get_conn, signed_in_email, test_mode, master_key=None, cycles=repo_cycles, holders=holders_repo,
             bits=None, dev_launch=False, test_keys=False, *, connect):
    mode = mode_for(test_mode, dev_launch)
    if bits is None:
        bits = signer_key_bits(mode)
    app.state.test_keys = bool(test_keys)  # read by the other screens of a flagged cycle (testkeys.enabled_on)
    def admin(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if SCOPE not in repo.get_scopes(conn, email):
            raise HTTPException(status_code=403, detail="not allowed")
        return conn

    def remind_staff(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        # K9: HR presses «Нагадати» too; same scopes as the progress page (Q1/R1)
        if not REMIND_SCOPES & set(repo.get_scopes(conn, email)):
            raise HTTPException(status_code=403, detail="not allowed")
        return conn

    def page(request, status_code=200, **ctx):
        for name in ("error", "refused", "no_anonymity", "system_holder"):  # stored texts, translated as they are shown
            if ctx.get(name):
                ctx[name] = tr(ctx[name])
        if ctx.get("candidates") is not None:
            ctx["candidates"] = marked(ctx["candidates"], ctx.get("ready"))
        rated = sum(bool(h.get("rated")) for h in ctx.get("frozen") or ())
        ctx["holder_warning"] = tr(holders_repo.RATED_HOLDERS if rated > 1 else holders_repo.RATED_HOLDER) if rated else None
        ctx["rated_one"], ctx["rated_two"] = tr(holders_repo.RATED_HOLDER), tr(holders_repo.RATED_HOLDERS)
        ctx["no_ai_key"] = tr(comment_summaries.NO_KEY) if "no_ai_key" in ctx.get("missing", ()) else None
        # a draft has no «Хід» yet: the launch belongs to its settings
        tab = "rules" if ctx["cycle"]["status"] == "draft" else "progress"
        conn = ctx.pop("conn")
        ctx["small"] = conn is not None and is_on(conn, ctx["cycle"]["id"], "small_groups")
        frame = cycle_frame.build(request, conn, ctx["cycle"], tab)
        return templates.TemplateResponse(request, "launch.html", {"frame": frame, "csrf": csrf_token(request), "real": mode == REAL, "dev_launch": dev_launch,
                                                                    "error": None, **ctx}, status_code=status_code)

    def get_cycle_or_404(conn, cycle_id):
        cycle = cycles.get_cycle(conn, cycle_id)
        if cycle is None or cycle["kind"] != "360":  # a pulse wave has its own pages
            raise HTTPException(status_code=404)
        return cycle

    def real_cycles(request) -> bool:  # the deployment setting, set by create_app; absent = off
        return bool(getattr(request.app.state, "real_cycles", False))

    def candidates_for_launch(conn):
        away = holders_repo.system_people()
        return [c for c in holders.list_candidates(conn) if c["holds_scope"] and c["email"].lower() not in away]

    def marked(candidates, ready):  # who of them is rated in this cycle
        rated = (ready or {}).get("reviewees") or set()
        return [dict(c, rated=c["email"].lower() in rated) for c in candidates]

    def blocked_by(request, conn, cycle, ready, email) -> tuple:
        return cycle_frame.blockers(conn, cycle, ready, True, getattr(request.app.state, "run_mode", None), email)

    def require_ready(request, ready, conn, cycle, email):
        """The refusal is the first thing `launch_blockers` finds: the same rule as the next action and the launch page."""
        for code in blocked_by(request, conn, cycle, ready, email):
            if code == "real_text":
                continue  # `check_real_cycle` words it
            if code == "rules_unconfirmed":
                raise holders.Refused(repo_rules.refusal(holders.LAUNCH_CHECK["rules"], repo_rules.unconfirmed(conn)), 400)
            refusals = {"questions": holders.NO_QUESTIONS, "people": holders_repo.NO_PARTICIPANTS,
                        "open_question": "Є відкрите питання, якого не побачить жодна форма: воно потребує компетенції з питанням зі шкалою та увімкненого перефразування ШІ, інакше приберіть його.",
                        "two_managers": holders_repo.TWO_MANAGERS, "no_forms": holders_repo.NO_FORMS,
                        "no_ai_key": comment_summaries.NO_KEY,
                        "deadline": holders.NO_DEADLINE, "deadline_passed": "Дедлайн уже минув: змініть його в налаштуваннях циклу."}
            raise holders.Refused(refusals.get(code) or access.launch_refusal(conn, cycle["id"], email), 400)

    @app.get("/app/admin/cycles/{cycle_id}/launch")
    def launch_page(cycle_id: uuid.UUID, request: Request, email: str = Depends(signed_in_email), conn=Depends(admin)):
        cycle = get_cycle_or_404(conn, cycle_id)
        if refusal := holders.admission_refusal(cycle, mode, real_cycles(request)):
            return page(request, 409, cycle=cycle, refused=refusal, conn=conn)
        shown = holders.list_cycle_holders(conn, cycle_id) if cycle["status"] != "draft" else []
        flagged = bool(cycle.get("test_keys"))  # the flag alone: the warning stays even if the setting is later turned off
        draft = cycle["status"] == "draft"
        ready = holders.readiness(conn, cycle_id) if draft else None
        missing = blocked_by(request, conn, cycle, ready, email) if draft else ()
        code = request.query_params.get("m")
        return page(request, conn=conn, cycle=cycle, refused=None, missing=missing,
                    approval_note=tr(access.MESSAGES[code]) if code in ("name", "same", "unsettled") else None, score_rules=repo_scores.for_launch(conn, cycle_id),
                    summary_note=comment_summaries.launch_note(conn, cycle), rules=repo_rules.starting_rules(conn) if draft and conn is not None else (),
                    announce=announce_state(conn, cycle_id) if cycle["status"] == "launched" else None, no_questions=draft and not holders.question_count(conn, cycle_id),
                    launching=draft and launch_jobs.is_running(cycle_id),
                    error=launch_jobs.failure(cycle_id) if draft else None, candidates=candidates_for_launch(conn),
                    ready=ready,
                    access=access.for_viewer(conn, access.summary(conn, cycle_id), email) if draft else None,
                    frozen=[{**dict(h), "fp": holders.display_fp(h["fingerprint"]), "left": h["left"] and not flagged} for h in shown],
                    test_keys_option=test_keys, system_keys=flagged, no_anonymity=testkeys.NO_ANONYMITY,
                    system_holder=testkeys.SYSTEM_HOLDER, unread=draft and comments_unread(cycle))

    @app.post("/app/admin/cycles/{cycle_id}/launch")
    async def launch(cycle_id: uuid.UUID, request: Request, email: str = Depends(signed_in_email), conn=Depends(admin)):
        cycle = get_cycle_or_404(conn, cycle_id)
        form = await request.form()
        picks = [form.get(f"holder{i}") or "" for i in (1, 2, 3)]
        if launch_jobs.is_running(cycle_id):  # a second click while the first one works
            return RedirectResponse(f"/app/admin/cycles/{cycle_id}/launch", status_code=303)
        try:
            if cycle["status"] == "draft" and cycle.get("closes_at") is None:  # before any key or share is made
                raise holders.Refused(holders.NO_DEADLINE, 400)
            if cycle["status"] == "draft" and cycle.get("closes_at") and cycle["closes_at"] <= datetime.now(timezone.utc):
                raise holders.Refused("Дедлайн уже минув: змініть його в налаштуваннях циклу.", 400)
            if form.get("test_keys") == "1":  # the admin chose system-held keys: all three admission checks, then the same launch path
                testkeys.require_admission(cycle, test_mode, dev_launch, test_keys)
                if cycle["status"] != "draft":
                    raise holders.Refused(holders.NOT_DRAFT)
                if master_key is None:
                    raise holders.Refused("Запуск не налаштовано (немає майстер-ключа).", 503)
                ready = await run_in_threadpool(holders.readiness, conn, cycle_id)
                await run_in_threadpool(require_ready, request, ready, conn, cycle, email)
                await launch_jobs.run(cycle_id, connect, lambda c: testkeys.launch(c, cycle_id, email, master_key, bits))
                return RedirectResponse(f"/app/admin/cycles/{cycle_id}/launch", status_code=303)
            active = {r["email"]: r for r in await run_in_threadpool(candidates_for_launch, conn)}
            admins = await run_in_threadpool(holders.admin_emails, conn)
            rows = holders.check_launch(cycle, test_mode, picks, active, admins, allow_two=dev_launch, mode=mode,
                                        real_cycles=real_cycles(request))
            if master_key is None:
                raise holders.Refused("Запуск не налаштовано (немає майстер-ключа).", 503)
            ready = await run_in_threadpool(holders.readiness, conn, cycle_id)
            await run_in_threadpool(require_ready, request, ready, conn, cycle, email)
            if mode == REAL:
                await run_in_threadpool(holders.check_real_cycle, conn, cycle)
            holders.check_keys_intact(rows, master_key)  # MAC + fingerprint of every holder row, BEFORE any share is built
            keys = holders.build_keys(cycle_id, rows)
            await launch_jobs.run(cycle_id, connect, lambda c: holders.launch(
                c, cycle_id, email, rows, master_key, bits, keys, **({"real_run": True} if mode == REAL else {})))
        except holders.Refused as e:
            if e.message == holders.NOT_DRAFT:  # a second click on a launch that already went through
                return RedirectResponse(f"/app/admin/progress/{cycle_id}", status_code=303)
            ready = await run_in_threadpool(holders.readiness, conn, cycle_id)
            missing = await run_in_threadpool(blocked_by, request, conn, cycle, ready, email) \
                if cycle["status"] == "draft" else ()
            return page(request, e.status, conn=conn, cycle=cycle, refused=None, error=e.message, frozen=[], missing=missing,
                        score_rules=await run_in_threadpool(repo_scores.for_launch, conn, cycle_id),
                        summary_note=await run_in_threadpool(comment_summaries.launch_note, conn, cycle),
                        picks=None if form.get("test_keys") == "1" else picks,
                        access=await run_in_threadpool(
                            lambda: access.for_viewer(conn, access.summary(conn, cycle_id), email))
                        if cycle["status"] == "draft" else None,
                        ready=ready,
                        candidates=await run_in_threadpool(candidates_for_launch, conn),
                        test_keys_option=test_keys, no_anonymity=testkeys.NO_ANONYMITY)
        return RedirectResponse(f"/app/admin/cycles/{cycle_id}/launch", status_code=303)

    @app.post("/app/admin/progress/{cycle_id}/remind")
    async def remind(cycle_id: uuid.UUID, email: str = Depends(signed_in_email), conn=Depends(remind_staff)):
        """K9/X7: queues one all-participants reminder for the next slot (max once a day per cycle). The result is
        neutral: no count and nothing about who has answered, so repeated clicks cannot time submissions."""
        cycle = await run_in_threadpool(cycles.get_cycle, conn, cycle_id)
        if cycle is not None and cycle["kind"] != "360":
            raise HTTPException(status_code=404)
        if cycle is None or cycle["status"] != "launched":
            raise HTTPException(status_code=409, detail="the cycle is not launched")
        if answer_form.past_deadline(cycle):  # the sender drops such a letter
            raise HTTPException(status_code=409, detail=tr(AFTER_DEADLINE))
        queued = await run_in_threadpool(holders.record_reminders, conn, cycle_id, email)
        return RedirectResponse(f"/app/admin/progress/{cycle_id}?reminded={'queued' if queued else 'already'}", status_code=303)
