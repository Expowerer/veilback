"""'Розблокування' (mock unlock.html, rules U1-U9, K). Every route refuses a cycle this process may not act on
(`cycle_kind.step_refusal`, HTTP 409): real mode acts only on a cycle launched as real, whatever the launch setting says now,
test / dev only on test cycles. Unlock with system-held test keys stays test / dev only. A surveys_admin opens or cancels a
48 h window for a closed cycle (U1); each named holder (never an admin, U3) confirms in the browser (static/js/unlock.js:
opens their key file, unwraps their K4 share, checks it, encrypts it to the worker's one-time key, U4-U5). The server only
ever sees that ciphertext (U6)."""
import asyncio
import base64
import binascii
import json
import time
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse

from veilback.core import window_sign
from veilback.core.cycle_kind import step_refusal
from veilback.core.run_mode import mode_for
from veilback.core.shamir import display_fingerprint
from veilback.i18n import tr
from veilback.web import cycle_access, cycle_frame, holders as holders_repo, labels, repo_cycles, repo_report, repo_unlock, testkeys
from veilback.web.screens import answer_form
from veilback.web.screens.answer_form import closes_label
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

HOLDER_SCOPE = "surveys_key_holder"
ADMIN_SCOPE = "surveys_admin"
ADMIN_SCOPES = {ADMIN_SCOPE, "surveys_pulse"}  # the cycle's own administrators (0285)
HR_SCOPE = "surveys_hr"
UNLOCK_JS = answer_form.STATIC / "js" / "unlock.js"
HOLDER_JS = answer_form.STATIC / "js" / "holder_key.js"
PIN_JS = answer_form.STATIC / "js" / "service_pin.js"
MAX_BODY = 4096  # a share envelope is ~150 bytes; anything bigger is not one
WAIT_SECONDS, WAIT_STEP = 45.0, 0.5  # one button press waits this long for the unlock service
REFRESH_SECONDS = 4
OPENING_TIME = timedelta(minutes=5)  # an opening that takes longer than this may be cancelled again
NO_WORKER = ("Результати ще готуються. Нічого не втрачено: натисніть «Відкрити результати» ще раз трохи згодом. "
             "Якщо це повторюється, напишіть у підтримку.")
ALREADY_OVER = "Вікно вже не скасувати: відкриття результатів завершилося раніше, ніж надійшло скасування."
NOT_CLOSED = "Відкрити результати можна лише для закритого циклу."


def window_alarm(cycle_id, window, service) -> str | None:
    """0102, real mode with a service key registered: what the admin must see about the latest window. None = nothing.
    A heartbeat and these rows live in the database, so this is a warning, not proof against whoever writes there."""
    if not window or window["status"] not in ("open", "refused"):
        return "silent" if service["reported"] and service["stale"] and not (window and window["status"] == "done") else None
    if window["status"] == "refused":
        return "refused"
    if window["has_key"]:
        signed = window["worker_signature"] is not None and window_sign.verify(
            bytes(service["public_key"]), bytes(window["worker_signature"]), window_sign.message(
                cycle_id, window["id"], bytes(window["worker_public_key"]), window["expires_epoch"],
                window["worker_image"] or ""))
        return None if signed else "unsigned"
    return "silent" if window["waited"] or service["stale"] else None


def can_cancel(window, holders, alarm, service, now=None) -> bool:
    """«Скасувати вікно» is hidden only while the opening is really under way: every holder has confirmed, a moment ago,
    and nothing says that the service has stopped."""
    if not window or window["status"] != "open":
        return False
    confirmed = [h["received_at"] for h in holders if h["received_at"]]
    if len(confirmed) < len(holders) or not confirmed or window["result_message"] or alarm or (service and service["stale"]):
        return True
    return (now or datetime.now(timezone.utc)) - max(confirmed) > OPENING_TIME


def unlock_import_map() -> str:
    """The answer form's import map plus integrity entries for the scripts this page loads (W5, K6)."""
    manifest = json.loads((answer_form.STATIC / "vendor" / "MANIFEST.json").read_text(encoding="utf-8"))
    m = json.loads(answer_form.import_map(manifest, answer_form._sri(UNLOCK_JS.read_bytes())))
    m["integrity"].pop("/app/static/js/answer_form.js")  # this page does not load the form script
    m["integrity"]["/app/static/js/unlock.js"] =answer_form._sri(UNLOCK_JS.read_bytes())
    m["integrity"]["/app/static/js/holder_key.js"] = answer_form._sri(HOLDER_JS.read_bytes())
    m["integrity"]["/app/static/js/service_pin.js"] = answer_form._sri(PIN_JS.read_bytes())
    return json.dumps(m, sort_keys=True, separators=(",", ":"))


def parse_share_post(body) -> tuple[uuid.UUID, bytes]:
    """U5: {window_id, ciphertext_b64} -> (window id, ciphertext). Anything else is refused before the DB."""
    if not isinstance(body, dict):
        raise holders_repo.Refused("Некоректний запит.", 400)
    try:
        window_id = uuid.UUID(str(body.get("window_id")))
        ct = base64.b64decode(str(body.get("ciphertext_b64", "")), validate=True)
    except (ValueError, binascii.Error):
        raise holders_repo.Refused("Некоректний запит.", 400) from None
    if not 50 <= len(ct) <= 1024 or ct[0] != 1:
        raise holders_repo.Refused("Не вдалося виконати дію. Оновіть сторінку й спробуйте ще раз.", 400)
    return window_id, ct


def register(app, repo, get_conn, signed_in_email, test_mode, cycles=repo_cycles, unlock=repo_unlock, dev_launch=False,
             test_keys=False, master_key=None, wait_seconds=WAIT_SECONDS):
    importmap = unlock_import_map()
    js_sri = answer_form._sri(UNLOCK_JS.read_bytes())
    mode = mode_for(test_mode, dev_launch)

    def scopes_of(conn, email):
        return repo.get_scopes(conn, email)

    def admin(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if not ADMIN_SCOPES & scopes_of(conn, email):
            raise HTTPException(status_code=403, detail="not allowed")
        return conn

    def cycle_or_refuse(conn, cycle_id):
        cycle = cycles.get_cycle(conn, cycle_id)
        if cycle is None:
            raise HTTPException(status_code=404)
        if refusal_text := step_refusal(cycle, mode):  # 409 + plain message, nothing written
            raise holders_repo.Refused(refusal_text)
        return cycle

    def refusal(e):
        return JSONResponse({"error": tr(e.message)}, status_code=e.status)

    def waiting(item) -> bool:
        w = item["window"]
        if w and w["status"] == "open":
            if item["system_keys"]:  # before the seats are confirmed the admin presses the button, nothing is awaited
                return sum(1 for h in item["holders"] if h["received_at"]) == item["n"]
            return True
        if w and w["status"] == "done":
            return False
        return not item["flushed"] or (not item["reshuffled"] and not item["system_keys"])

    def press(conn, cycle_id, email, seen) -> bool:
        """One step of «Відкрити результати»; True = nothing more for this request to do."""
        w = unlock.last_window(conn, cycle_id)
        if w and (w["status"] == "done" or (w["status"] == "refused" and w["id"] in seen)):
            return True
        now = unlock.unlock_progress(conn, cycle_id)
        if now["status"] != "closed":
            raise holders_repo.Refused(NOT_CLOSED)
        if not w or w["status"] != "open":
            if not now["reshuffled"]:  # the service's first step
                return False
            try:
                unlock.open_window(conn, cycle_id, email)
            except holders_repo.Refused:
                last = unlock.last_window(conn, cycle_id)
                if not last or last["status"] != "open":  # not a double press: a real refusal
                    raise
            return False
        seen.add(w["id"])
        if now["shares"] >= now["seats"]:
            return True
        if w["has_key"]:
            try:
                testkeys.unlock(conn, cycle_id, email, master_key)
            except holders_repo.Refused as e:
                if e.message == testkeys.BAD_SHARE:
                    raise
                return False  # the key or the window moved under us: look again
            now = unlock.unlock_progress(conn, cycle_id)
            return now["shares"] >= now["seats"]
        return False

    def render_page(request, conn, email, scopes, refused=None, status=200):
        if not request.session.get("view_as"):  # W7.3: expiry housekeeping writes; skipped while viewing
            unlock.expire_due(conn)
        is_admin = bool(ADMIN_SCOPES & scopes)
        held = unlock.my_holder_cycles(conn, email, mode) if not is_admin else []
        mine = {r["id"]: r["idx"] for r in held}
        rows = cycle_access.only(conn, email, scopes, unlock.closed_cycles(conn, mode)) if is_admin else held
        removed = {r["id"]: r for r in repo_report.removed_reports(conn)} if rows else {}
        leaks = holders_repo.leak_warnings(conn, email, bool(scopes & (ADMIN_SCOPES | {HR_SCOPE})))
        if is_admin:
            leaks = cycle_access.only(conn, email, scopes, leaks, cycle_access.HR_TOO, "cycle_id")
        service = unlock.service_state(conn) if mode == "real" else None  # 0102
        items = []
        for c in rows:
            w = unlock.last_window(conn, c["id"])
            mine_open = None
            if w and w["status"] == "open" and w["has_key"] and not is_admin:
                mine_open = unlock.holder_window_data(conn, c["id"], email)
            frozen = holders_repo.list_cycle_holders(conn, c["id"])  # the holders stored at launch: 3, or 2 (dev TEST only)
            system = bool(c.get("test_keys"))  # system-held keys: the flag alone, so the warning stays if the setting is turned off
            gone = 0 if system else sum(1 for h in frozen if h["left"])  # U3-L warning; synthetic seats are no leavers
            seats = unlock.window_holders(conn, c["id"], w["id"]) if w else []
            alarm = window_alarm(c["id"], w, service) if service and is_admin else None
            items.append({"cycle": c, "removed": removed.get(c["id"]), "window": w, "slot": mine.get(c["id"]), "gone": gone, "n": len(frozen), "system_keys": system,
                          "holders": seats, "can_cancel": is_admin and can_cancel(w, seats, alarm, service),
                          "reshuffled": bool(c.get("reshuffled", True)),  # U1a: the operator step before a window
                          "flushed": bool(c.get("flushed", True)),
                          "fingerprint": display_fingerprint(w["worker_fingerprint"])
                          if is_admin and mode != "real" and not system and w and w["status"] == "open" and w.get("worker_fingerprint") else None,
                          "alarm": alarm,
                          "signed": bool(mine_open and mine_open.get("worker_signature") is not None),
                          "vacuum_pending": bool(service and w and w["status"] == "open" and not w["has_key"]
                                                 and not unlock.vacuumed(conn, c["id"])),
                          "can_confirm": mine_open is not None and not mine_open["confirmed"],
                          "confirmed": mine_open is not None and mine_open["confirmed"]})
        request.state.importmap = importmap
        try:  # reached from one cycle (?cycle=): its frame, and that cycle alone
            one = uuid.UUID(request.query_params.get("cycle") or "")
        except ValueError:
            one = None
        frame = cycle_frame.build(request, conn, {"id": one}, "reports") if one and conn is not None else None
        # test / dev: the page reloads itself while a service step or another person is awaited, never over an open form
        refresh = None
        if mode != "real" and not refused and not any(i["can_confirm"] for i in items) and any(map(waiting, items)):
            refresh = REFRESH_SECONDS
        return templates.TemplateResponse(request, "unlock.html", {
            "csrf": csrf_token(request), "frame": frame, "items": items, "is_admin": is_admin, "refused": tr(refused) if refused else refused, "email": email, "leaks": leaks,
            "importmap": importmap, "unlock_js_sri": js_sri, "dev_launch": dev_launch, "real_mode": mode == "real",
            "no_anonymity": tr(testkeys.NO_ANONYMITY), "system_holder": tr(testkeys.SYSTEM_HOLDER), "test_keys_on": test_keys,
            "service": bool(service), "service_key_b64": base64.b64encode(bytes(service["public_key"])).decode() if service else "",
            "show_pin": bool(service and held), "refresh": refresh, "results_text": {code: tr(text) for code, text in labels.RESULTS.items()}, "is_hr": HR_SCOPE in scopes, "manual": getattr(request.app.state, "manual_scores", False)},
            status_code=status)

    @app.get("/app/unlock")
    def unlock_page(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        scopes = scopes_of(conn, email)
        if not scopes & (ADMIN_SCOPES | {HOLDER_SCOPE, HR_SCOPE}):  # K14: surveys_hr sees the leak warning
            raise HTTPException(status_code=403, detail="not allowed")
        return render_page(request, conn, email, scopes)

    @app.post("/app/unlock/{cycle_id}/open")
    async def open_window(request: Request, cycle_id: uuid.UUID, email: str = Depends(signed_in_email), conn=Depends(admin)):
        try:
            await run_in_threadpool(cycle_or_refuse, conn, cycle_id)
            await run_in_threadpool(unlock.open_window, conn, cycle_id, email)
        except holders_repo.Refused as e:  # a form post: the refusal is a note on the page, never raw JSON
            return await run_in_threadpool(render_page, request, conn, email, scopes_of(conn, email), e.message, e.status)
        return RedirectResponse("/app/unlock", status_code=303)

    @app.post("/app/unlock/{cycle_id}/cancel")
    async def cancel_window(request: Request, cycle_id: uuid.UUID, email: str = Depends(signed_in_email), conn=Depends(admin)):
        try:
            await run_in_threadpool(cycle_or_refuse, conn, cycle_id)
            if not await run_in_threadpool(unlock.cancel_window, conn, cycle_id, email):
                last = await run_in_threadpool(unlock.last_window, conn, cycle_id)
                if last and last["status"] in ("done", "refused"):  # expired or cancelled already: nothing to add
                    raise holders_repo.Refused(ALREADY_OVER)
        except holders_repo.Refused as e:
            return await run_in_threadpool(render_page, request, conn, email, scopes_of(conn, email), e.message, e.status)
        return RedirectResponse("/app/unlock", status_code=303)

    @app.post("/app/unlock/{cycle_id}/test-keys")
    async def unlock_with_test_keys(request: Request, cycle_id: uuid.UUID, email: str = Depends(signed_in_email), conn=Depends(admin)):
        """«Відкрити результати» for a cycle the system holds the keys of: open the window, wait (bounded) for the unlock
        service's key, confirm every seat. Pressing again continues from wherever it stopped. Admission is re-checked here
        (setting, run mode, TEST cycle); the worker path (key, shares, run) is the normal one."""
        try:
            cycle = await run_in_threadpool(cycle_or_refuse, conn, cycle_id)
            testkeys.require_admission(cycle, test_mode, dev_launch, test_keys)
            if master_key is None:
                raise holders_repo.Refused("Розблокування не налаштовано (немає майстер-ключа).", 503)
            if not await run_in_threadpool(testkeys.is_flagged, conn, cycle_id):
                raise holders_repo.Refused(testkeys.NOT_FLAGGED)
            deadline, seen = time.monotonic() + wait_seconds, set()
            while not await run_in_threadpool(press, conn, cycle_id, email, seen):
                if time.monotonic() >= deadline:
                    raise holders_repo.Refused(NO_WORKER, 503)
                await asyncio.sleep(WAIT_STEP)
        except holders_repo.Refused as e:
            return await run_in_threadpool(render_page, request, conn, email, scopes_of(conn, email), e.message, e.status)
        return RedirectResponse("/app/unlock", status_code=303)

    def holder(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        scopes = scopes_of(conn, email)
        if HOLDER_SCOPE not in scopes or ADMIN_SCOPES & scopes:  # U3: a holder is never a surveys_admin
            raise HTTPException(status_code=403, detail="not allowed")
        return conn

    @app.get("/app/unlock/{cycle_id}/window")
    async def window_data(cycle_id: uuid.UUID, email: str = Depends(signed_in_email), conn=Depends(holder)):
        """U4: public material for this holder's browser. Their wrapped share is useless without their key file."""
        try:
            await run_in_threadpool(cycle_or_refuse, conn, cycle_id)
        except holders_repo.Refused as e:
            return refusal(e)
        row = await run_in_threadpool(unlock.holder_window_data, conn, cycle_id, email)
        if row is None:
            return JSONResponse({"error": tr("Для вас немає відкритого вікна з ключем системи.")}, status_code=404)
        signed = {}
        service = await run_in_threadpool(unlock.service_state, conn) if mode == "real" else None  # 0102
        if service:  # a registered service key: the browser takes no unsigned window, so no typed code
            signed["service_registered"] = True
        if row.get("worker_signature") is not None:  # the browser checks it against the holder's own pin
            signed.update(signature_b64=base64.b64encode(bytes(row["worker_signature"])).decode(), expires=row["expires"],
                          service_key_b64=base64.b64encode(bytes(service["public_key"])).decode() if service else "")
        return {**signed, "cycle_id": str(cycle_id), "window_id": str(row["window_id"]), "idx": row["idx"],
                "worker_public_key_b64": base64.b64encode(bytes(row["worker_public_key"])).decode(),
                "wrapped_share_b64": base64.b64encode(bytes(row["wrapped"])).decode(),
                "cycle_fingerprint": row["cycle_fp"], "confirmed": row["confirmed"],
                "worker_image": row["worker_image"]}

    @app.post("/app/unlock/{cycle_id}/share")
    async def post_share(cycle_id: uuid.UUID, request: Request, email: str = Depends(signed_in_email),
                         conn=Depends(holder)):
        """U5/U6: only ciphertext arrives. It is stored once per holder per window, never read back."""
        try:
            raw = await request.body()
            if len(raw) > MAX_BODY:
                raise holders_repo.Refused("Некоректний запит.", 413)
            window_id, ct = parse_share_post(json.loads(raw))
            await run_in_threadpool(cycle_or_refuse, conn, cycle_id)
            await run_in_threadpool(unlock.add_share, conn, cycle_id, window_id, email, ct)
        except json.JSONDecodeError:
            return JSONResponse({"error": tr("Некоректний запит.")}, status_code=400)
        except holders_repo.Refused as e:
            return refusal(e)
        return {"ok": True}


templates.env.filters["kyiv_time"] = closes_label  # the opening page shows Kyiv time
