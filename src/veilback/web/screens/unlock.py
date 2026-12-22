"""'Розблокування' (mock unlock.html, rules U1-U9, K). Every route refuses a cycle this process may not act on
(`cycle_kind.step_refusal`, HTTP 409): real mode acts only on a cycle launched as real, whatever the launch setting says now,
test / dev only on test cycles. Unlock with system-held test keys stays test / dev only. A surveys_admin opens or cancels a
48 h window for a closed cycle (U1); each named holder (never an admin, U3) confirms in the browser (static/js/unlock.js:
opens their key file, unwraps their K4 share, checks it, encrypts it to the worker's one-time key, U4-U5). The server only
ever sees that ciphertext (U6)."""
import base64
import binascii
import json
import uuid

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse

from veilback.core.cycle_kind import step_refusal
from veilback.core.run_mode import mode_for
from veilback.web import holders as holders_repo, repo_cycles, repo_unlock, testkeys
from veilback.web.screens import answer_form
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

HOLDER_SCOPE = "surveys_key_holder"
ADMIN_SCOPE = "surveys_admin"
HR_SCOPE = "surveys_hr"
UNLOCK_JS = answer_form.STATIC / "js" / "unlock.js"
HOLDER_JS = answer_form.STATIC / "js" / "holder_key.js"
MAX_BODY = 4096  # a share envelope is ~150 bytes; anything bigger is not one


def unlock_import_map() -> str:
    """The answer form's import map plus integrity entries for the two scripts this page loads (W5, K6)."""
    manifest = json.loads((answer_form.STATIC / "vendor" / "MANIFEST.json").read_text(encoding="utf-8"))
    m = json.loads(answer_form.import_map(manifest, answer_form._sri(UNLOCK_JS.read_bytes())))
    m["integrity"].pop("/app/static/js/answer_form.js")  # this page does not load the form script
    m["integrity"]["/app/static/js/unlock.js"] =answer_form._sri(UNLOCK_JS.read_bytes())
    m["integrity"]["/app/static/js/holder_key.js"] = answer_form._sri(HOLDER_JS.read_bytes())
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
        raise holders_repo.Refused("Некоректний шифртекст.", 400)
    return window_id, ct


def register(app, repo, get_conn, signed_in_email, test_mode, cycles=repo_cycles, unlock=repo_unlock, dev_launch=False,
             test_keys=False, master_key=None):
    importmap = unlock_import_map()
    js_sri = answer_form._sri(UNLOCK_JS.read_bytes())
    mode = mode_for(test_mode, dev_launch)

    def scopes_of(conn, email):
        return repo.get_scopes(conn, email)

    def admin(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if ADMIN_SCOPE not in scopes_of(conn, email):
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
        return JSONResponse({"error": e.message}, status_code=e.status)

    def render_page(request, conn, email, scopes, refused=None, status=200):
        if not request.session.get("view_as"):  # W7.3: expiry housekeeping writes; skipped while viewing
            unlock.expire_due(conn)
        is_admin = ADMIN_SCOPE in scopes
        held = unlock.my_holder_cycles(conn, email, mode) if not is_admin else []
        mine = {r["id"]: r["idx"] for r in held}
        rows = unlock.closed_cycles(conn, mode) if is_admin else held
        leaks = holders_repo.leak_warnings(conn, email, bool(scopes & {ADMIN_SCOPE, HR_SCOPE}))
        items = []
        for c in rows:
            w = unlock.last_window(conn, c["id"])
            mine_open = None
            if w and w["status"] == "open" and w["has_key"] and not is_admin:
                mine_open = unlock.holder_window_data(conn, c["id"], email)
            frozen = holders_repo.list_cycle_holders(conn, c["id"])  # the holders stored at launch: 3, or 2 (dev TEST only)
            system = bool(c.get("test_keys"))  # system-held keys: the flag alone, so the warning stays if the setting is turned off
            gone = 0 if system else sum(1 for h in frozen if h["left"])  # U3-L warning; synthetic seats are no leavers
            items.append({"cycle": c, "window": w, "slot": mine.get(c["id"]), "gone": gone, "n": len(frozen), "system_keys": system,
                          "holders": unlock.window_holders(conn, c["id"], w["id"]) if w else [],
                          "reshuffled": bool(c.get("reshuffled", True)),  # U1a: the operator step before a window
                          "can_confirm": mine_open is not None and not mine_open["confirmed"],
                          "confirmed": mine_open is not None and mine_open["confirmed"]})
        request.state.importmap = importmap
        return templates.TemplateResponse(request, "unlock.html", {
            "csrf": csrf_token(request), "items": items, "is_admin": is_admin, "refused": refused, "email": email, "leaks": leaks,
            "importmap": importmap, "unlock_js_sri": js_sri, "dev_launch": dev_launch, "real_mode": mode == "real",
            "no_anonymity": testkeys.NO_ANONYMITY, "system_holder": testkeys.SYSTEM_HOLDER, "test_keys_on": test_keys},
            status_code=status)

    @app.get("/app/unlock")
    def unlock_page(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        scopes = scopes_of(conn, email)
        if not scopes & {HOLDER_SCOPE, ADMIN_SCOPE, HR_SCOPE}:  # K14: surveys_hr sees the leak warning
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
        except holders_repo.Refused as e:
            return await run_in_threadpool(render_page, request, conn, email, scopes_of(conn, email), e.message, e.status)
        await run_in_threadpool(unlock.cancel_window, conn, cycle_id, email)
        return RedirectResponse("/app/unlock", status_code=303)

    @app.post("/app/unlock/{cycle_id}/test-keys")
    async def unlock_with_test_keys(request: Request, cycle_id: uuid.UUID, email: str = Depends(signed_in_email), conn=Depends(admin)):
        """Test keys: the system confirms every seat of a cycle it holds the keys of. Admission is re-checked here (setting,
        run mode, TEST cycle); the worker path (key, shares, run) is the normal one."""
        try:
            cycle = await run_in_threadpool(cycle_or_refuse, conn, cycle_id)
            testkeys.require_admission(cycle, test_mode, dev_launch, test_keys)
            if master_key is None:
                raise holders_repo.Refused("Розблокування не налаштовано (немає майстер-ключа).", 503)
            await run_in_threadpool(testkeys.unlock, conn, cycle_id, email, master_key)
        except holders_repo.Refused as e:
            return await run_in_threadpool(render_page, request, conn, email, scopes_of(conn, email), e.message, e.status)
        return RedirectResponse("/app/unlock", status_code=303)

    def holder(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        scopes = scopes_of(conn, email)
        if HOLDER_SCOPE not in scopes or ADMIN_SCOPE in scopes:  # U3: a holder is never a surveys_admin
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
            return JSONResponse({"error": "Для вас немає відкритого вікна з ключем службової програми розблокування."}, status_code=404)
        return {"cycle_id": str(cycle_id), "window_id": str(row["window_id"]), "idx": row["idx"],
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
            return JSONResponse({"error": "Некоректний запит."}, status_code=400)
        except holders_repo.Refused as e:
            return refusal(e)
        return {"ok": True}
