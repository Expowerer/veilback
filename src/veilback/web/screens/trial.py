"""«Спробувати на собі»: a trial cycle on yourself (migration 0231, docs/test-mode.md). One page walks its only real
person through the whole cycle; what other roles would do is one button each, done by the code of any test cycle (system
keys, the fill through the relay, the unlock window). No run mode or test setting is read or switched."""
import logging
import asyncio
import time
import uuid

from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool

from veilback.core import trial
from veilback.core.rule_switches import is_on
from veilback.i18n import tr
from veilback.web import (cycle_access, dev_fake_fill, holders, launch_jobs, repo_calibrate, repo_cycles, repo_trial,
                          repo_unlock, testkeys)
from veilback.web.screens.launch import signer_key_bits
from veilback.web.screens.unlock import WAIT_SECONDS, WAIT_STEP
from veilback.web.security import csrf_token

log = logging.getLogger("surveys.trial")

PAGE = "/app/admin/trial"
FILL_FAILED = "Не вдалося заповнити форми вигаданих людей. Спробуйте ще раз за хвилину."
TOO_FEW = "Оберіть щонайменше {n} колег: відповіді колег показують лише в групі від {n} людей."
TOO_FEW_SHOWN = "Оберіть щонайменше {n} колег, щоб побачити, як виглядає група у звіті."  # switch `small_groups`
NOT_NOW ="Цей крок зараз недоступний. Оновіть сторінку."


def register(app, repo, get_conn, signed_in_email, templates, master_key, connect, post=dev_fake_fill.post_relay):
    def enabled(request) -> bool:
        """SURVEYS_TRIAL. Off: these addresses answer 404; only the owner of an existing trial gets a page, to remove it."""
        return bool(getattr(request.app.state, "trial", False))

    def owner(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        key = cycle_access.creator_key(conn, email) if cycle_access.ADMIN in repo.get_scopes(conn, email) else None
        if key is None:
            if not enabled(request):
                raise HTTPException(status_code=404)
            raise HTTPException(status_code=403, detail="not allowed")
        return email, key

    def own(conn, key, cycle_id):
        cycle = repo_trial.mine(conn, key)
        if cycle is None or cycle["id"] != cycle_id:
            raise HTTPException(status_code=404)
        return cycle

    def stage_of(conn, cycle):
        counts = repo_trial.report_counts(conn, cycle["id"])
        return trial.stage(cycle["status"], repo_trial.listed(conn, cycle["id"]), counts["reports"], counts["unchecked"],
                           counts["unreleased"]), counts

    def render(request, conn, email, cycle, refused=None, status=200):
        ctx = {"csrf": csrf_token(request), "email": email, "cycle": cycle, "refused": refused, "days": trial.DAYS,
               "made_up": [(a, tr(name)) for a, name, _ in trial.PEERS], "min_peers": trial.MIN_PEERS,
               "switched_on": enabled(request)}
        if cycle is None:
            ctx["drafts"] = repo_trial.drafts(conn, email)
        elif not ctx["switched_on"]:
            pass  # removal only
        else:
            request.state.trial = True
            stage, counts = stage_of(conn, cycle)
            rows = [{**r, "name": tr(trial.NAMES.get(r["reviewer"], "")) or tr("Ви")} for r in repo_trial.people(conn, cycle["id"])]
            ctx.update(stage=stage, people=rows, link_key=counts["link_key"],
                       launching=launch_jobs.is_running(cycle["id"]), failed=launch_jobs.failure(cycle["id"]),
                       own_done=any(r["role"] == "self" and r["done"] for r in rows),
                       others_open=any(r["role"] != "self" and not r["done"] for r in rows))
            if stage == "open":
                now = repo_unlock.unlock_progress(conn, cycle["id"])
                window = repo_unlock.last_window(conn, cycle["id"])
                ctx["waiting"] = window["status"] if window else None
                ctx["reshuffled"] = now["reshuffled"]
        response = templates.TemplateResponse(request, "trial.html", ctx, status_code=status)
        return response

    @app.get(PAGE)
    def start_page(request: Request, who=Depends(owner), conn=Depends(get_conn)):
        email, key = who
        repo_trial.purge(conn)
        cycle = repo_trial.mine(conn, key)
        if cycle is not None:
            return RedirectResponse(f"{PAGE}/{cycle['id']}", status_code=303)
        if not enabled(request):
            raise HTTPException(status_code=404)
        return render(request, conn, email, None)

    @app.post(PAGE)
    async def start(request: Request, who=Depends(owner), conn=Depends(get_conn)):
        email, key = who
        if not enabled(request):
            raise HTTPException(status_code=404)
        chosen = (await request.form()).get("draft") or ""

        def work():
            repo_trial.purge(conn)
            cycle = repo_trial.mine(conn, key)
            if cycle is not None:
                return cycle["id"]
            draft = None
            if chosen:
                draft = next((d["id"] for d in repo_trial.drafts(conn, email) if str(d["id"]) == chosen), None)
                if draft is None:
                    raise HTTPException(status_code=404)
            return repo_trial.create(conn, key, draft)

        return RedirectResponse(f"{PAGE}/{await run_in_threadpool(work)}", status_code=303)

    @app.get(PAGE + "/{cycle_id}")
    def page(cycle_id: uuid.UUID, request: Request, who=Depends(owner), conn=Depends(get_conn)):
        email, key = who
        repo_trial.purge(conn)
        return render(request, conn, email, own(conn, key, cycle_id))

    def fill(conn, cycle_id) -> bool:
        todo = repo_trial.made_up_open(conn, cycle_id)
        counts = dev_fake_fill.run_fill(conn, master_key, cycle_id, todo, post=post)
        return counts["skipped"] == 0

    def press_open(conn, cycle_id, email) -> bool:
        """One step of the opening with system keys; True = every seat is confirmed, nothing more to press."""
        repo_unlock.expire_due(conn)
        window = repo_unlock.last_window(conn, cycle_id)
        now = repo_unlock.unlock_progress(conn, cycle_id)
        if not window or window["status"] != "open":
            if now["reshuffled"]:  # before that the service is still at work
                repo_unlock.open_window(conn, cycle_id, email)
        elif window["has_key"]:
            if now["shares"] < now["seats"]:
                testkeys.unlock(conn, cycle_id, email, master_key)
            return True
        return False

    async def open_in_one_press(request, conn, cycle_id, email) -> None:
        """The service needs a moment for its key: wait for it (bounded); the page's own reload only shows progress."""
        deadline = time.monotonic() + getattr(request.app.state, "trial_open_wait", WAIT_SECONDS)
        while not await run_in_threadpool(press_open, conn, cycle_id, email) and time.monotonic() < deadline:
            await asyncio.sleep(WAIT_STEP)

    def step_now(request, conn, email, cycle, step, form, stage) -> None:
        cid = cycle["id"]
        if step == "peers" and stage in ("peers", "launch"):
            peers = [a for a, _, _ in trial.PEERS if a in form.getlist("peer")]
            if len(peers) < trial.MIN_PEERS:
                raise holders.Refused(tr(TOO_FEW_SHOWN if is_on(conn, cid, "small_groups") else TOO_FEW, n=trial.MIN_PEERS), 400)
            repo_trial.set_people(conn, cid, email, peers)
        elif step == "fill" and stage == "answer":
            if not fill(conn, cid):
                raise holders.Refused(FILL_FAILED, 503)
        elif step == "close" and stage == "answer":
            repo_cycles.close_cycle(conn, cid)
        elif step == "open" and stage in ("check", "publish", "read"):
            pass  # pressed while the page was reloading itself: already open
        elif step == "check" and stage == "check":
            repo_trial.check(conn, cid, email)
        elif step == "publish" and stage == "publish":
            repo_calibrate.release(conn, cid, email)
        else:
            raise holders.Refused(NOT_NOW)

    @app.post(PAGE + "/{cycle_id}/{step}")
    async def step(cycle_id: uuid.UUID, step: str, request: Request, who=Depends(owner), conn=Depends(get_conn)):
        email, key = who
        form = await request.form()
        cycle = await run_in_threadpool(own, conn, key, cycle_id)
        if step == "remove":
            await run_in_threadpool(repo_trial.remove, conn, cycle_id, email)
            return RedirectResponse("/app/admin/cycles", status_code=303)
        if not enabled(request):
            raise HTTPException(status_code=404)
        back = RedirectResponse(f"{PAGE}/{cycle_id}", status_code=303)
        try:
            stage, _ = await run_in_threadpool(stage_of, conn, cycle)
            if step == "launch" and stage == "launch":
                bits = signer_key_bits(request.app.state.run_mode)  # role keys take a while: the launch thread
                await launch_jobs.run(cycle_id, connect,
                                      lambda c: testkeys.launch(c, cycle_id, email, master_key, bits))
            elif step == "open" and stage == "open":
                await open_in_one_press(request, conn, cycle_id, email)
            else:
                await run_in_threadpool(step_now, request, conn, email, cycle, step, form, stage)
        except holders.Refused as e:
            return await run_in_threadpool(render, request, conn, email, own(conn, key, cycle_id), tr(e.message), e.status)
        return back
