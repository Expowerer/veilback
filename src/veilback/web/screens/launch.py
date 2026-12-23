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

from veilback.core.report_blocks import comments_unread
from veilback.core.run_mode import REAL, mode_for
from veilback.i18n import tr
from veilback.web import holders as holders_repo, launch_jobs, repo_cycles, testkeys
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
        return templates.TemplateResponse(request, "launch.html", {"csrf": csrf_token(request), "real": mode == REAL, "dev_launch": dev_launch,
                                                                    "error": None, **ctx}, status_code=status_code)

    def get_cycle_or_404(conn, cycle_id):
        cycle = cycles.get_cycle(conn, cycle_id)
        if cycle is None or cycle["kind"] != "360":  # a pulse wave has its own pages
            raise HTTPException(status_code=404)
        return cycle

    def real_cycles(request) -> bool:  # the deployment setting, set by create_app; absent = off
        return bool(getattr(request.app.state, "real_cycles", False))

    def candidates_for_launch(conn):
        return [c for c in holders.list_candidates(conn) if c["holds_scope"]]

    def marked(candidates, ready):  # who of them is rated in this cycle
        rated = (ready or {}).get("reviewees") or set()
        return [dict(c, rated=c["email"].lower() in rated) for c in candidates]

    def require_one_manager(ready):
        if ready.get("two_managers"):
            raise holders.Refused(holders_repo.TWO_MANAGERS, 400)

    @app.get("/app/admin/cycles/{cycle_id}/launch")
    def launch_page(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        cycle = get_cycle_or_404(conn, cycle_id)
        if refusal := holders.admission_refusal(cycle, mode, real_cycles(request)):
            return page(request, 409, cycle=cycle, refused=refusal)
        shown = holders.list_cycle_holders(conn, cycle_id) if cycle["status"] != "draft" else []
        flagged = bool(cycle.get("test_keys"))  # the flag alone: the warning stays even if the setting is later turned off
        draft = cycle["status"] == "draft"
        return page(request, cycle=cycle, refused=None,
                    announce=announce_state(conn, cycle_id) if cycle["status"] == "launched" else None, no_questions=draft and not holders.question_count(conn, cycle_id),
                    launching=draft and launch_jobs.is_running(cycle_id),
                    error=launch_jobs.failure(cycle_id) if draft else None, candidates=candidates_for_launch(conn),
                    ready=holders.readiness(conn, cycle_id) if cycle["status"] == "draft" else None,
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
            if cycle["status"] == "draft" and cycle.get("closes_at") and cycle["closes_at"] <= datetime.now(timezone.utc):
                raise holders.Refused("Дедлайн уже минув: змініть його в налаштуваннях циклу.", 400)
            if form.get("test_keys") == "1":  # the admin chose system-held keys: all three admission checks, then the same launch path
                testkeys.require_admission(cycle, test_mode, dev_launch, test_keys)
                if cycle["status"] != "draft":
                    raise holders.Refused(holders.NOT_DRAFT)
                if master_key is None:
                    raise holders.Refused("Запуск не налаштовано (немає майстер-ключа).", 503)
                if not await run_in_threadpool(holders.question_count, conn, cycle_id):
                    raise holders.Refused(holders.NO_QUESTIONS, 400)
                ready = await run_in_threadpool(holders.readiness, conn, cycle_id)
                if not ready["rows"]:
                    raise holders.Refused(holders_repo.NO_PARTICIPANTS, 400)
                require_one_manager(ready)
                await launch_jobs.run(cycle_id, connect, lambda c: testkeys.launch(c, cycle_id, email, master_key, bits))
                return RedirectResponse(f"/app/admin/cycles/{cycle_id}/launch", status_code=303)
            active = {r["email"]: r for r in await run_in_threadpool(candidates_for_launch, conn)}
            admins = await run_in_threadpool(holders.admin_emails, conn)
            rows = holders.check_launch(cycle, test_mode, picks, active, admins, allow_two=dev_launch, mode=mode,
                                        real_cycles=real_cycles(request))
            if master_key is None:
                raise holders.Refused("Запуск не налаштовано (немає майстер-ключа).", 503)
            if not await run_in_threadpool(holders.question_count, conn, cycle_id):
                raise holders.Refused(holders.NO_QUESTIONS, 400)
            ready = await run_in_threadpool(holders.readiness, conn, cycle_id)
            if not ready["rows"]:
                raise holders.Refused(holders_repo.NO_PARTICIPANTS, 400)
            require_one_manager(ready)
            if mode == REAL:
                await run_in_threadpool(holders.check_real_cycle, conn, cycle)
            holders.check_keys_intact(rows, master_key)  # MAC + fingerprint of every holder row, BEFORE any share is built
            keys = holders.build_keys(cycle_id, rows)
            await launch_jobs.run(cycle_id, connect, lambda c: holders.launch(
                c, cycle_id, email, rows, master_key, bits, keys, **({"real_run": True} if mode == REAL else {})))
        except holders.Refused as e:
            if e.message == holders.NOT_DRAFT:  # a second click on a launch that already went through
                return RedirectResponse(f"/app/admin/progress/{cycle_id}", status_code=303)
            return page(request, e.status, cycle=cycle, refused=None, error=e.message, frozen=[],
                        picks=None if form.get("test_keys") == "1" else picks,
                        ready=await run_in_threadpool(holders.readiness, conn, cycle_id),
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
        queued = await run_in_threadpool(holders.record_reminders, conn, cycle_id, email)
        return RedirectResponse(f"/app/admin/progress/{cycle_id}?reminded={'queued' if queued else 'already'}", status_code=303)
