"""Launch of a TEST cycle (RULES K1, K3, K4, K7) and the queued all-participants reminder (K9/X7; the sender container
mails it). Admin scope (R1). The launch picks 3 holders that each have an active key (K3), wraps one Shamir share to
each (K4) and shows the frozen fingerprints (K7). Not security audited: it refuses any cycle that is not a TEST cycle
in test mode or, on dev, with the dev flag (K10, K10.1)."""
import os
import uuid

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from veilback.core.run_mode import mode_for
from veilback.web import holders as holders_repo, repo_cycles, testkeys
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

SCOPE = "surveys_admin"
REMIND_SCOPES = {"surveys_admin", "surveys_hr"}
ENV_KEY_BITS = "SURVEYS_SIGNER_KEY_BITS"
TEST_KEY_BITS = 2048  # test and dev modes: fast, the cycle holds demo data only
REAL_KEY_BITS = 4096  # real mode: the draft's recommended size; pure-Python generation takes minutes per key
MIN_KEY_BITS = 2048


def signer_key_bits(mode: str, env=None) -> int:
    """Modulus size of the per-cycle signing keys: env SURVEYS_SIGNER_KEY_BITS, else 4096 in real mode and 2048 in
    test/dev. A value that is not a multiple of 16 in 2048..8192 refuses to start."""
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
             bits=None, dev_launch=False, test_keys=False):
    if bits is None:
        bits = signer_key_bits(mode_for(test_mode, dev_launch))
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
        return templates.TemplateResponse(request, "launch.html", {"csrf": csrf_token(request), "test_mode": test_mode, "dev_launch": dev_launch,
                                                                    "error": None, **ctx}, status_code=status_code)

    def get_cycle_or_404(conn, cycle_id):
        cycle = cycles.get_cycle(conn, cycle_id)
        if cycle is None:
            raise HTTPException(status_code=404)
        return cycle

    @app.get("/app/admin/cycles/{cycle_id}/launch")
    def launch_page(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        cycle = get_cycle_or_404(conn, cycle_id)
        try:
            holders.require_test_cycle(cycle, test_mode, dev_launch)
        except holders.Refused as e:
            return page(request, e.status, cycle=cycle, refused=e.message)
        shown = holders.list_cycle_holders(conn, cycle_id) if cycle["status"] != "draft" else []
        flagged = bool(cycle.get("test_keys"))  # the flag alone: the warning stays even if the setting is later turned off
        return page(request, cycle=cycle, refused=None, candidates=holders.list_candidates(conn),
                    frozen=[{**dict(h), "fp": holders.display_fp(h["fingerprint"]), "left": h["left"] and not flagged} for h in shown],
                    test_keys_option=test_keys, system_keys=flagged, no_anonymity=testkeys.NO_ANONYMITY,
                    system_holder=testkeys.SYSTEM_HOLDER)

    @app.post("/app/admin/cycles/{cycle_id}/launch")
    async def launch(cycle_id: uuid.UUID, request: Request, email: str = Depends(signed_in_email), conn=Depends(admin)):
        cycle = get_cycle_or_404(conn, cycle_id)
        form = await request.form()
        picks = [form.get(f"holder{i}") or "" for i in (1, 2, 3)]
        try:
            if form.get("test_keys") == "1":  # the admin chose system-held keys: all three admission checks, then the same launch path
                testkeys.require_admission(cycle, test_mode, dev_launch, test_keys)
                if cycle["status"] != "draft":
                    raise holders.Refused(holders.NOT_DRAFT)
                if master_key is None:
                    raise holders.Refused("Запуск не налаштовано (немає майстер-ключа).", 503)
                if not await run_in_threadpool(holders.question_count, conn, cycle_id):
                    raise holders.Refused("У циклі немає жодного питання: додайте питання в налаштуваннях циклу.", 400)
                await run_in_threadpool(testkeys.launch, conn, cycle_id, email, master_key, bits)
                return RedirectResponse(f"/app/admin/cycles/{cycle_id}/launch", status_code=303)
            active = {r["email"]: r for r in await run_in_threadpool(holders.list_candidates, conn)}
            admins = await run_in_threadpool(holders.admin_emails, conn)
            rows = holders.check_launch(cycle, test_mode, picks, active, admins, allow_two=dev_launch)
            if master_key is None:
                raise holders.Refused("Запуск не налаштовано (немає майстер-ключа).", 503)
            if not await run_in_threadpool(holders.question_count, conn, cycle_id):
                raise holders.Refused("У циклі немає жодного питання: додайте питання в налаштуваннях циклу.", 400)
            holders.check_keys_intact(rows, master_key)  # MAC + fingerprint of every holder row, BEFORE any share is built
            keys = holders.build_keys(cycle_id, rows)
            await run_in_threadpool(holders.launch, conn, cycle_id, email, rows, master_key, bits, keys)
        except holders.Refused as e:
            if e.message == holders.NOT_DRAFT:  # a second click on a launch that already went through
                return RedirectResponse(f"/app/admin/progress/{cycle_id}", status_code=303)
            return page(request, e.status, cycle=cycle, refused=None, error=e.message, frozen=[],
                        candidates=await run_in_threadpool(holders.list_candidates, conn),
                        test_keys_option=test_keys, no_anonymity=testkeys.NO_ANONYMITY)
        return RedirectResponse(f"/app/admin/cycles/{cycle_id}/launch", status_code=303)

    @app.post("/app/admin/progress/{cycle_id}/remind")
    async def remind(cycle_id: uuid.UUID, email: str = Depends(signed_in_email), conn=Depends(remind_staff)):
        """K9/X7: queues one all-participants reminder for the next slot (max once a day per cycle). The result is
        neutral: no count and nothing about who has answered, so repeated clicks cannot time submissions."""
        cycle = await run_in_threadpool(cycles.get_cycle, conn, cycle_id)
        if cycle is None or cycle["status"] != "launched":
            raise HTTPException(status_code=409, detail="the cycle is not launched")
        queued = await run_in_threadpool(holders.record_reminders, conn, cycle_id, email)
        return RedirectResponse(f"/app/admin/progress/{cycle_id}?reminded={'queued' if queued else 'already'}", status_code=303)
