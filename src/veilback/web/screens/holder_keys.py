"""Key holder page (RULES K2, K3, K6, K8): a person with the surveys_key_holder scope registers ONE X25519 public key. The
key pair is made in the browser (static/js/holder_key.js, WebCrypto only); the private half is sealed under the holder's
passphrase into a downloaded file and never reaches the server or any browser storage. The server stores the public key
and its fingerprint, and marks the key active only after the browser reports that the re-selected file matched (K3).
Not security audited (K10)."""
import base64
import hashlib
import time
from datetime import datetime, timezone

from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from veilback.core import holder_pop
from veilback.i18n import tr
from veilback.web import holders as holders_repo, repo_unlock
from veilback.web.screens.shell import SHELL_JS, templates  # APP_DIR of the shell = this package's parent
from veilback.web.screens.unlock import unlock_import_map  # the page imports the vendored HPKE: same map, same CSP hash
from veilback.web.security import csrf_token

SCOPE = "surveys_key_holder"
ADMIN_SCOPE = "surveys_admin"
KEY_JS = SHELL_JS.parent / "holder_key.js"


def key_js_sri() -> str:
    return "sha384-" + base64.b64encode(hashlib.sha384(KEY_JS.read_bytes()).digest()).decode()


def register(app, repo, get_conn, signed_in_email, holders=holders_repo, master_key=None):
    sri = key_js_sri()
    importmap = unlock_import_map()

    def holder(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        scopes = repo.get_scopes(conn, email)
        if SCOPE not in scopes or {ADMIN_SCOPE, "surveys_pulse"} & scopes:  # U3: a surveys_admin cannot register a holder key
            raise HTTPException(status_code=403, detail="not allowed")
        return conn

    @app.get("/app/holder/key")
    def key_page(request: Request, email: str = Depends(signed_in_email), conn=Depends(holder)):
        keys = [dict(k, fp=holders.display_fp(k["fingerprint"])) for k in holders.get_my_keys(conn, email)]
        active = next((k for k in keys if k["verified_at"] and not k["superseded_at"]), None)
        needed = [dict(n, fp=holders.display_fp(n["fingerprint"])) for n in holders.needed_keys(conn, email)]
        pending = next((k for k in keys if not k["verified_at"]), None)
        service = repo_unlock.service_state(conn) if request.app.state.run_mode == "real" else None  # 0102
        request.state.importmap = importmap  # the CSP middleware allows exactly this import map (answer_form.page_csp)
        return templates.TemplateResponse(request, "holder_key.html", {
            "service_key_b64": base64.b64encode(bytes(service["public_key"])).decode() if service else "",
            "importmap": importmap, "csrf": csrf_token(request), "email": email, "active": active, "pending": pending, "needed": needed, "key_js_sri": sri,
            "leaks": holders.leak_warnings(conn, email, False),  # K14
            "rotate_due": holders_repo.rotation_due(active["verified_at"], datetime.now(timezone.utc)) if active else None,  # K8/K16
            "pending_pub": base64.b64encode(bytes(pending["public_key"])).decode() if pending else "",
            "pending_fp": pending["fingerprint"] if pending else ""})

    @app.post("/app/holder/key")
    async def register_key(request: Request, email: str = Depends(signed_in_email), conn=Depends(holder)):
        """K2: the browser sends the PUBLIC key only. Replaces an older unverified key."""
        try:
            pub, fp = holders.parse_registration(await request.json())
        except holders_repo.Refused as e:
            return JSONResponse({"error": tr(e.message)}, status_code=e.status)
        except ValueError:
            return JSONResponse({"error": tr("Некоректний запит.")}, status_code=400)
        holders.register_pending(conn, email, pub, fp)
        return {"fingerprint": fp, "display": holders.display_fp(fp)}

    @app.post("/app/holder/key/challenge")
    async def key_challenge(request: Request, email: str = Depends(signed_in_email), conn=Depends(holder)):
        """K3 proof of possession, step 1: a challenge sealed (HPKE) to the pending key's public key. Only the file that
        holds the matching private key can open it."""
        if master_key is None:
            return JSONResponse({"error": tr("Підтвердження ключа не налаштовано.")}, status_code=503)
        try:
            fp = (await request.json()).get("fingerprint")
        except (ValueError, AttributeError):
            return JSONResponse({"error": tr("Некоректний запит.")}, status_code=400)
        pub = holders.pending_public_key(conn, email, fp) if isinstance(fp, str) else None
        if pub is None:
            return JSONResponse({"error": tr("Немає ключа, що очікує перевірки.")}, status_code=409)
        token, sealed = holder_pop.issue(master_key, email, pub, fp, int(time.time()))
        return {"token_b64": base64.b64encode(token).decode(), "sealed_b64": base64.b64encode(sealed).decode()}

    @app.post("/app/holder/key/verify")
    async def verify_key(request: Request, email: str = Depends(signed_in_email), conn=Depends(holder)):
        """K3 step 2: the browser opened the key file with the passphrase, opened the sealed challenge with the private key
        and returned it. Only a pending key of this person whose challenge is returned intact and unexpired becomes
        active; it is stamped with the master-key MAC; no master key = 503."""
        if master_key is None:
            return JSONResponse({"error": tr("Підтвердження ключа не налаштовано.")}, status_code=503)
        try:
            body = await request.json()
            fp = body.get("fingerprint")
            token, response = holders.parse_proof(body)
        except holders_repo.Refused as e:
            return JSONResponse({"error": tr(e.message)}, status_code=e.status)
        except (ValueError, AttributeError):
            return JSONResponse({"error": tr("Некоректний запит.")}, status_code=400)
        if not isinstance(fp, str) or not holder_pop.check(master_key, email, fp, token, response, int(time.time())):
            return JSONResponse({"error": tr("Підтвердження не пройдено: файл ключа не відкрив запит, або запит прострочено.")},
                                status_code=409)
        if not holders.verify_key(conn, email, fp, master_key):
            return JSONResponse({"error": tr("Немає ключа, що очікує перевірки.")}, status_code=409)
        return {"ok": True}

    @app.post("/app/holder/key/revoke")
    def revoke(confirm: str = Form(""), email: str = Depends(signed_in_email), conn=Depends(holder)):
        """K8 «report leak»: retire every live key; the holder registers a new one. Only with the tick."""
        if confirm != "1":
            raise HTTPException(status_code=400, detail=tr("Позначте підтвердження: ключі відкликаються назавжди."))
        if master_key is None:
            return JSONResponse({"error": tr("Підтвердження ключа не налаштовано.")}, status_code=503)
        holders.revoke_keys(conn, email, master_key)
        return RedirectResponse("/app/holder/key", status_code=303)
