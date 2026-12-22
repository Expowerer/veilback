"""Pulse respondent screens (slice 1). A signed-in person sees only their OWN open waves and whether their ballot was taken
(P21); no one else's state, no list of people (P14). The builder, launch, results and CSV live in `pulse_admin.py`.

The ballot path mirrors 360: the server renders the questions, serves the wave's public keys to audience members and
blind-signs one ballot per person (`repo_pulse.issue_ballot`); the browser (`static/js/pulse_form.js`, which imports the
360 form's crypto) blinds, encrypts and sends through the relay. CSP: the global one plus the hash of this page's import
map (the same mechanism as the 360 form and the unlock page); no `unsafe-inline`."""
import base64
import json
import uuid

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse

from veilback.web import issuance, repo_pulse, testkeys
from veilback.web.screens.answer_form import STATIC, _sri, import_map, reviewer_hash
from veilback.web.screens.receipt import receipts_apply
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token
from veilback.core.cycle_kind import step_refusal
from veilback.core.run_mode import mode_for
from veilback.i18n import tr

PREFIX = "/app/pulse"
ANSWER = PREFIX + "/answer"
PULSE_JS = STATIC / "js" / "pulse_form.js"


def pulse_import_map(manifest: dict, af_sri: str, pf_sri: str) -> str:
    """The 360 form's import map (vendored files + answer_form.js) plus the integrity of pulse_form.js."""
    doc = json.loads(import_map(manifest, af_sri))
    doc["integrity"]["/app/static/js/pulse_form.js"] = pf_sri
    return json.dumps(doc, sort_keys=True, separators=(",", ":"))


def answer_href(pulse, conn, cycle_id, email, codes_in_links) -> str:
    """The link to a wave's form; in test and dev mode with the F2 code in the fragment, like 360."""
    keys = pulse.wave_keys(conn, cycle_id, email) if codes_in_links else None
    return f"{ANSWER}/{cycle_id}" + (f"#k={pulse.wave_code(keys)}" if keys else "")


def register(app, repo, get_conn, signed_in_email, test_mode, pulse=repo_pulse, master_key=None, dev_launch=False):
    app.state.pulse_demo = bool(test_mode)  # shell nav and cycle_setup read this as the test-mode flag: keep it
    manifest = json.loads((STATIC / "vendor" / "MANIFEST.json").read_text(encoding="utf-8"))
    pf_sri = _sri(PULSE_JS.read_bytes())
    importmap = pulse_import_map(manifest, _sri((STATIC / "js" / "answer_form.js").read_bytes()), pf_sri)
    mode = mode_for(test_mode, dev_launch)
    codes_in_links = bool(test_mode or dev_launch)  # F2: like 360, a code in the link only in test mode or on dev

    def mine(conn, email, cycle_id):
        return next((w for w in pulse.my_waves(conn, email) if str(w["cycle_id"]) == str(cycle_id)), None)

    @app.get(PREFIX)
    def pulse_list(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        waves = []
        for w in pulse.my_waves(conn, email):
            waves.append({**w, "href": answer_href(pulse, conn, w["cycle_id"], email, codes_in_links)})
        return templates.TemplateResponse(request, "pulse_mine.html", {
            "waves": waves, "no_anonymity": tr(testkeys.NO_ANONYMITY)})

    @app.get(ANSWER + "/{cycle_id}")
    def pulse_form(cycle_id: uuid.UUID, request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        wave = mine(conn, email, cycle_id)
        if wave is None:  # not in the frozen audience, or the wave is not open
            raise HTTPException(status_code=404)
        request.state.importmap = importmap  # the CSP middleware adds this map's hash for this page only
        return templates.TemplateResponse(request, "pulse_form.html", {
            "wave": wave, "questions": pulse.wave_questions(conn, cycle_id), "texts": pulse.QUESTION_TEXT,
            "scale": range(0, 11), "five": range(1, 6), "importmap": importmap, "form_js_sri": pf_sri,
            "csrf": csrf_token(request), "rhash": reviewer_hash(email),
            "open": [str(w["cycle_id"]) for w in pulse.my_waves(conn, email)],
            "no_anonymity": tr(testkeys.NO_ANONYMITY) if wave.get("test_keys") else None,  # the flag alone decides the warning
            "receipt": receipts_apply(test_mode, wave["name"], dev_launch),
            "seg_label": pulse.my_seg_label(conn, cycle_id, email), "seg_dim": wave.get("seg_dim") or "department"})

    @app.get(ANSWER + "/{cycle_id}/keys")
    def pulse_keys(cycle_id: uuid.UUID, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        """F1: the wave's signing key and answer key with fingerprints, for an audience member of a launched wave."""
        row = pulse.wave_keys(conn, cycle_id, email)
        if row is None:
            raise HTTPException(status_code=403, detail="not allowed")
        enc = lambda b: base64.b64encode(bytes(b)).decode()  # noqa: E731
        return {"sign": {"public_key": enc(row["sign_public_key"]), "fingerprint": row["sign_fingerprint"]},
                "hpke": {"public_key": enc(row["hpke_public_key"]), "fingerprint": row["hpke_fingerprint"]}}

    @app.post(ANSWER + "/{cycle_id}/ballot")
    async def pulse_ballot(cycle_id: uuid.UUID, request: Request, email: str = Depends(signed_in_email),
                           conn=Depends(get_conn)):
        """B2/P21: body (JSON) = {"blinded": base64}; answer = the blind signature (base64). Never logged."""
        if master_key is None:
            raise HTTPException(status_code=503, detail="issuance is not configured")
        try:
            data = json.loads(await request.body())
            ok = isinstance(data, dict) and set(data) == {"blinded"} and isinstance(data["blinded"], str)
        except ValueError:
            ok = False
        if not ok:
            raise HTTPException(status_code=400, detail="bad request")
        wave = await run_in_threadpool(pulse.get_wave, conn, cycle_id)
        if wave is None or step_refusal({"name": wave["name"], "real_run": False}, mode):  # a wave is never real (0059 CHECK)
            raise HTTPException(status_code=403, detail="not allowed")
        try:
            sig = await run_in_threadpool(pulse.issue_ballot, conn, master_key, cycle_id, email, data["blinded"].strip())
        except issuance.NotAllowed:
            raise HTTPException(status_code=403, detail="not allowed") from None
        except issuance.AlreadyIssued:
            raise HTTPException(status_code=409, detail="already issued") from None
        except issuance.BadMessage:
            raise HTTPException(status_code=400, detail="bad request") from None
        return PlainTextResponse(sig)
