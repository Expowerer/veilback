"""Browser-crypto interop: vendored JS libs vs the Python core.

Fixtures are recorded by scripts/surveys_js_fixtures.mjs (stages documented there). Run
``python tests/test_surveys_js_interop.py --sign`` for the Python half of stage 2.
"""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from veilback.core import blind_ballot as bb
from veilback.core import protocol
from veilback.core.hpke import HpkeError, decrypt_answer
from test_surveys_ballot import SAFE_P, SAFE_Q, safe_jwk

FIX = Path(__file__).parent / "fixtures"
BLIND_FIX = FIX / "surveys_blindrsa_browser.json"


def _int(jwk: dict, name: str) -> int:
    raw = jwk[name]
    return int.from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)), "big")


def _keys(jwk: dict) -> tuple[rsa.RSAPrivateKey, rsa.RSAPublicKey]:
    pub = rsa.RSAPublicNumbers(_int(jwk, "e"), _int(jwk, "n"))
    priv = rsa.RSAPrivateNumbers(
        _int(jwk, "p"), _int(jwk, "q"), _int(jwk, "d"),
        _int(jwk, "dp"), _int(jwk, "dq"), _int(jwk, "qi"), pub,
    ).private_key()
    return priv, priv.public_key()


@pytest.mark.parametrize("fixture,ns", [("surveys_hpke_browser.json", "veilback")])
def test_browser_hpke_envelopes_decrypt_in_python(fixture, ns, monkeypatch):
    # rule: H1 (suite byte + suite), H2 (info binds the cycle); the label namespace is a deployment setting
    monkeypatch.setattr(protocol, "namespace", lambda: ns)
    f = json.loads((FIX / fixture).read_text(encoding="utf-8"))
    priv = bytes.fromhex(f["private_key_hex"])
    assert f["info_prefix"] == f"{ns}/v1/"
    for c in f["cases"]:
        env = bytes.fromhex(c["envelope_hex"])
        assert env[0] == 0x01
        assert decrypt_answer(priv, c["cycle_id"], env) == bytes.fromhex(c["plaintext_hex"])
        with pytest.raises(HpkeError):  # H2: another cycle's info must not open it
            decrypt_answer(priv, c["cycle_id"] + "x", env)


def test_js_blinded_ballot_signed_by_python_verifies():
    # rules: B1 (RSABSSA-SHA384-PSS-Randomized), B6 (message encoding)
    f = json.loads(BLIND_FIX.read_text(encoding="utf-8"))
    assert f["variant"] == "RSABSSA-SHA384-PSS-Randomized"
    _, pk = _keys(f["key_jwk"])
    a = f["a_js_blinds"]
    msg, prepared = bytes.fromhex(a["msg_hex"]), bytes.fromhex(a["prepared_hex"])
    assert bb.parse_ballot_message(msg) == (a["cycle_id"], a["reviewee_id"], a["role"])
    bb.check_target(msg, a["cycle_id"], a["reviewee_id"], a["role"])
    assert len(prepared) == f["prefix_len"] + len(msg) and prepared.endswith(msg)
    sig = bytes.fromhex(a["js_final_sig_hex"])
    assert bb.verify(pk, prepared, sig)
    # Python's own finalize over the JS blinding reproduces the JS signature.
    ballot = bb.BlindedBallot(prepared, bytes.fromhex(a["blinded_msg_hex"]), int(a["inv_hex"], 16))
    assert bb.finalize(pk, ballot, bytes.fromhex(a["py_blind_sig_hex"])) == sig
    assert not bb.verify(pk, prepared + b"x", sig)


def test_python_blinded_ballot_signed_by_js_verifies():
    f = json.loads(BLIND_FIX.read_text(encoding="utf-8"))
    _, pk = _keys(f["key_jwk"])
    b = f["b_py_blinds"]
    ballot = bb.BlindedBallot(
        bytes.fromhex(b["prepared_hex"]), bytes.fromhex(b["blinded_msg_hex"]), int(b["inv_hex"], 16)
    )
    sig = bb.finalize(pk, ballot, bytes.fromhex(b["js_blind_sig_hex"]))  # raises if invalid
    assert bb.verify(pk, ballot.message, sig)


NODE = r"""
import { readFileSync } from "node:fs";
import { register } from "node:module";
import { pathToFileURL } from "node:url";
const inp = JSON.parse(readFileSync(0, "utf8"));
const at = (p) => pathToFileURL(inp.root + "/src/veilback/web/static/" + p).href;
register("data:text/javascript," + encodeURIComponent(`export async function resolve(s, c, n) { return s === "@hpke/common" ? { url: ${JSON.stringify(at("vendor/hpke-common-1.13.0/esm/mod.js"))}, shortCircuit: true } : n(s, c); }`));
const af = await import(at("js/answer_form.js"));
const { RSAPBSSA } = await import(at("vendor/blindrsa-ts-0.4.6/lib/src/index.js"));
const un = (h) => Uint8Array.from(Buffer.from(h, "hex"));
const hx = (u) => Buffer.from(u).toString("hex");
const out = {};
if (inp.mode === "blind") { // the browser side: B6 message, B7 info, vendored partially blind Blind
  const info = af.ballotInfo(inp.cycle, inp.reviewee, inp.role);
  const b = await af.blindBallot(un(inp.spki), af.ballotMessage(inp.cycle, inp.reviewee, inp.role, un(inp.nonce)), info);
  Object.assign(out, { info: hx(info), prepared: hx(b.prepared), blinded: hx(b.blindedMsg), inv: hx(b.inv) });
} else if (inp.mode === "finalize") { // the browser side: unblind + check under the derived exponent
  try {
    out.sig = hx(await af.finalizeBallot(un(inp.spki), un(inp.prepared), un(inp.info), un(inp.blind_sig), un(inp.inv)));
  } catch (e) { out.error = e.code; }
} else if (inp.mode === "pop") { // the holder page: open the sealed confirmation challenge with the key file's private key
  const hk = await import(at("js/holder_key.js"));
  try {
    out.answer = hx(await hk.openPopChallenge(un(inp.priv), inp.sealed_b64, inp.ns, inp.email, inp.fingerprint));
  } catch (e) { out.error = "refused"; }
} else if (inp.mode === "sign") { // the vendored library's BlindSign, as a reference signer
  const priv = await crypto.subtle.importKey("jwk", inp.jwk, { name: "RSA-PSS", hash: "SHA-384" }, true, ["sign"]);
  out.blind_sig = hx(await RSAPBSSA.SHA384.PSS.Randomized().blindSign(priv, un(inp.blinded), un(inp.info)));
}
console.log(JSON.stringify(out));
"""


def _node(tmp_path: Path, **inp) -> dict:
    script = tmp_path / "interop.mjs"
    script.write_text(NODE, encoding="utf-8")
    root = Path(__file__).resolve().parents[1]
    r = subprocess.run(["node", str(script)], input=json.dumps({"root": root.as_posix(), **inp}), text=True,
                       capture_output=True, timeout=120)
    assert r.returncode == 0, r.stderr[-800:]
    return json.loads(r.stdout.strip().splitlines()[-1])


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_partially_blind_ballot_python_and_vendored_js_interoperate(tmp_path):
    # rules: B7, B6 (RSAPBSSA-SHA384-PSS-Randomized, draft-irtf-cfrg-partially-blind-rsa-02)
    sk = bb.private_from_primes(SAFE_P, SAFE_Q)
    pk = sk.public_key()
    spki = pk.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo).hex()
    who = ("cycle-2026-q4", "emp-0099", "manager")
    info = bb.ballot_info(*who)
    # the browser blinds, the server (Python) signs under the key derived for the row's metadata, the browser unblinds
    a = _node(tmp_path, mode="blind", spki=spki, cycle=who[0], reviewee=who[1], role=who[2], nonce="11" * 32)
    assert bytes.fromhex(a["info"]) == info  # the same canonical metadata encoding on both sides
    blind_sig = bb.blind_sign(sk, bytes.fromhex(a["blinded"]), info).hex()
    fin = {"mode": "finalize", "spki": spki, "prepared": a["prepared"], "inv": a["inv"], "blind_sig": blind_sig}
    f = _node(tmp_path, **fin, info=a["info"])
    prepared, sig = bytes.fromhex(a["prepared"]), bytes.fromhex(f["sig"])
    assert bb.verify(pk, prepared, sig, info) and not bb.verify(pk, prepared, sig)
    assert not bb.verify(pk, prepared, sig, bb.ballot_info(who[0], "emp-0001", who[2]))
    bb.check_target(prepared[bb._PREFIX_LEN :], *who)
    # the browser refuses a signature that was made for another target (nothing left to re-aim)
    assert _node(tmp_path, **fin, info=bb.ballot_info(who[0], "emp-0001", who[2]).hex())["error"] == "bad-signature"
    # Python blinds, the vendored library signs (BlindSign), Python unblinds and verifies
    ballot = bb.blind(pk, bb.prepare(bb.ballot_message(*who)), info)
    s = _node(tmp_path, mode="sign", jwk=safe_jwk(), blinded=ballot.blinded_msg.hex(), info=info.hex())
    assert bb.verify(pk, ballot.message, bb.finalize(pk, ballot, bytes.fromhex(s["blind_sig"])), info)


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_holder_page_opens_the_pythons_sealed_challenge_and_only_with_the_right_key(tmp_path):
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    from veilback.core import holder_pop
    raw = serialization.Encoding.Raw
    sk = X25519PrivateKey.generate()
    priv = sk.private_bytes(raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    pub = sk.public_key().public_bytes(raw, serialization.PublicFormat.Raw)
    fp, email = hashlib.sha256(pub).hexdigest(), "Holder@x.test"
    token, sealed = holder_pop.issue("mk", email, pub, fp, 1000)
    arg = {"sealed_b64": base64.b64encode(sealed).decode(), "ns": protocol.namespace(), "email": email, "fingerprint": fp}
    got = _node(tmp_path, mode="pop", priv=priv.hex(), **arg)
    assert holder_pop.check("mk", email, fp, token, bytes.fromhex(got["answer"]), 1001)
    other = X25519PrivateKey.generate().private_bytes(raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    assert _node(tmp_path, mode="pop", priv=other.hex(), **arg)["error"] == "refused"
    assert _node(tmp_path, mode="pop", priv=priv.hex(), **{**arg, "email": "b@x.test"})["error"] == "refused"


def _sign_stage() -> None:
    """Stage 2: Python half. Needs stage 1 (node --generate); stage 3 (node --finalize) follows."""
    f = json.loads(BLIND_FIX.read_text(encoding="utf-8"))
    sk, pk = _keys(f["key_jwk"])
    f["a_js_blinds"]["py_blind_sig_hex"] = bb.blind_sign(
        sk, bytes.fromhex(f["a_js_blinds"]["blinded_msg_hex"])
    ).hex()
    n = pk.public_numbers().n
    r = int.from_bytes(hashlib.sha512(b"surveys-js-interop/blind-r").digest(), "big") % n
    msg = bb.ballot_message(
        "cycle-2026-q4", "emp-0099", "manager",
        _nonce=hashlib.sha256(b"surveys-js-interop/nonce").digest(),
    )
    prepared = bb.prepare(msg, _prefix=hashlib.sha256(b"surveys-js-interop/prefix").digest())
    blinded = bb.blind(
        pk, prepared, _salt=hashlib.sha384(b"surveys-js-interop/salt").digest(), _inv=pow(r, -1, n)
    )
    k_len = (n.bit_length() + 7) // 8
    f["b_py_blinds"] = {
        "cycle_id": "cycle-2026-q4", "reviewee_id": "emp-0099", "role": "manager",
        "msg_hex": msg.hex(), "prepared_hex": prepared.hex(),
        "blinded_msg_hex": blinded.blinded_msg.hex(), "inv_hex": blinded.inv.to_bytes(k_len, "big").hex(),
    }
    BLIND_FIX.write_text(json.dumps(f, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    if sys.argv[1:] != ["--sign"]:
        sys.exit("usage: python tests/test_surveys_js_interop.py --sign")
    _sign_stage()
