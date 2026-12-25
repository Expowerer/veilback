"""Pulse respondent path without a database: the browser module (pulse_form.js under node) builds exactly what the relay
and the pulse parser accept, the pulse key-set code (360 code unchanged), and the unlock worker's routing of a pulse wave."""
import base64
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from test_state_integrity import WINDOW, UnlockConn, Result, worker  # noqa: F401  (the worker fixture)
from test_surveys_ballot import SAFE_P, SAFE_Q, safe_jwk
import veilback.web
from veilback.core import blind_ballot as bb
from veilback.core import protocol, pulse_schema
from veilback.core.hpke import decrypt_answer
from veilback.core.pulse_schema import PULSE_TARGET, parse_pulse_answer, pulse_target_commit
from veilback.core.shamir import new_secret
from veilback.jobs import unlock_worker
from veilback.web import relay

NODE = r"""
import { readFileSync } from "node:fs";
import { register } from "node:module";
import { pathToFileURL } from "node:url";
const inp = JSON.parse(readFileSync(0, "utf8"));
const at = (p) => pathToFileURL(inp.root + "/src/veilback/web/static/" + p).href;
register("data:text/javascript," + encodeURIComponent(`export async function resolve(s, c, n) { return s === "@hpke/common" ? { url: ${JSON.stringify(at("vendor/hpke-common-1.13.0/esm/mod.js"))}, shortCircuit: true } : n(s, c); }`));
// a page without either form: both modules must load quietly (an unhandled rejection would end node with an error)
globalThis.document = { getElementById: () => null };
const pf = await import(at("js/pulse_form.js"));
const { FlowError: pf_err } = await import(at("js/answer_form.js"));
const { RSAPBSSA } = await import(at("vendor/blindrsa-ts-0.4.6/lib/src/index.js"));
const un = (h) => Uint8Array.from(Buffer.from(h, "hex"));
const b64 = (u) => Buffer.from(u).toString("base64");
const full = async (u) => Buffer.from(await crypto.subtle.digest("SHA-256", u)).toString("hex");
const web_storage = (m) => ({ getItem: (k) => m.has(k) ? m.get(k) : null, setItem: (k, v) => m.set(k, String(v)),
  removeItem: (k) => m.delete(k), key: (i) => [...m.keys()][i], get length() { return m.size; } });
const store = new Map(), tab = new Map(); // localStorage, sessionStorage
const storage = web_storage(store), session = web_storage(tab);
const spki = un(inp.spki), hpke = un(inp.hpke);
const priv = await crypto.subtle.importKey("jwk", inp.jwk, { name: "RSA-PSS", hash: "SHA-384" }, true, ["sign"]);
const out = { bodies: [], issues: 0, blinded: [], errors: [], stored: [], tab: [], js_code: await pf.pulseKeysetCode(spki, hpke) };
const io = {
  storage, session, withLock: (n, fn) => fn(),
  async getJson() { return { sign: { public_key: b64(spki), fingerprint: await full(spki) }, hpke: { public_key: b64(hpke), fingerprint: await full(hpke) } }; },
  async postIssue(url, payload) { // the server: blind-sign under the key derived for the info Python computed
    out.issues++; out.issue_keys = Object.keys(payload); out.blinded.push(payload.blinded);
    if (inp.refuse_issue) throw new pf_err(inp.refuse_issue);
    if (out.issues === inp.lose_issue) throw new pf_err("network"); // signed on the server, the response is lost
    return b64(await RSAPBSSA.SHA384.PSS.Randomized().blindSign(priv, Buffer.from(payload.blinded, "base64"), un(inp.info)));
  },
  async postSubmit(body) {
    out.bodies.push(JSON.parse(body));
    if (out.bodies.length === inp.lose_submit) throw new pf_err("network");
    if (inp.refuse_submit) throw new pf_err("not-accepted");
  },
};
const cfg = { ns: inp.ns, cycleId: inp.cycle, rh: "rh1", receipt: true, keysUrl: "k", issueUrl: "i" };
storage.setItem(pf.pulseCodeKey(cfg), inp.code); // the code from the announcement (Python's pulse_keyset_code)
storage.setItem("sv-code:rh1:other-360-cycle", "x"); // a 360 entry: the pulse page must not touch it
storage.setItem(pf.pulseKey(cfg), JSON.stringify({ inv: "x", blinded: "y" })); // left by an older build
pf.wipeStalePulse(storage, "rh1", [inp.cycle]);
out.old_entry = storage.getItem(pf.pulseKey(cfg));
session.setItem("sv-pulse:rh2:" + inp.cycle, "another person"); session.setItem("sv-pulse:rh1:closed-wave", "x"); session.setItem("other", "x");
pf.wipeStaleBallots(session, "rh1", [inp.cycle]);
out.tab_start = [...tab.keys()];
let mod = pf;
for (let i = 0; i < (inp.failures || 0); i++) {
  try { await mod.runPulseSubmit(cfg, inp.items, io); } catch (e) { out.errors.push(e.code || String(e)); }
  out.stored.push([...store.keys()].sort());
  out.tab.push(JSON.parse(session.getItem(pf.pulseKey(cfg))));
  // a page reload: a new instance of the module, so nothing kept in memory is left; only the two storages stay
  mod = await import(at("js/pulse_form.js") + "?reload=" + i);
  mod.wipeStalePulse(storage, "rh1", [inp.cycle]); mod.wipeStaleBallots(session, "rh1", [inp.cycle]);
}
if (!inp.refuse_issue && !inp.refuse_submit) {
  await mod.runPulseSubmit(cfg, inp.items, io);
  await mod.runPulseSubmit(cfg, inp.items, io); // already sent: no second issue, no second submit
}
out.storage = Object.fromEntries(store); out.tab_end = [...tab.keys()];
console.log(JSON.stringify(out));
"""


def _node(tmp_path: Path, **inp) -> dict:
    script = tmp_path / "pulse_form.mjs"
    script.write_text(NODE, encoding="utf-8")
    root = Path(__file__).resolve().parents[1]
    r = subprocess.run(["node", str(script)], input=json.dumps({"root": root.as_posix(), **inp}), text=True,
                       capture_output=True, timeout=120)
    assert r.returncode == 0, r.stderr[-800:]
    return json.loads(r.stdout.strip().splitlines()[-1])


class OneKeyStore:
    def __init__(self, cycle, der):
        self.cycle, self.der = cycle, der

    def sign_key(self, cycle_id, role):
        return self.der if (cycle_id, role) == (self.cycle, "pulse") else None

    def cycle_launched(self, cycle_id):
        return False  # asked only when there is no key: no deadline in this fake


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_browser_module_builds_a_ballot_the_relay_and_the_pulse_parser_accept(tmp_path):
    sk = bb.private_from_primes(SAFE_P, SAFE_Q)
    der = sk.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    secret = new_secret()
    hpke = X25519PrivateKey.from_private_bytes(secret).public_key().public_bytes_raw()
    cycle = "6f1d1f44-0000-4000-8000-0000000000c1"
    items = [{"q": "enps", "score": 9}, {"q": "impact", "score": None}, {"q": "voice", "score": 2}]
    out = _node(tmp_path, spki=der.hex(), hpke=hpke.hex(), jwk=safe_jwk(), info=bb.ballot_info(cycle, PULSE_TARGET, "pulse").hex(),
                cycle=cycle, ns=protocol.namespace(), code=bb.pulse_keyset_code(der, hpke), items=items)
    assert out["js_code"] == bb.pulse_keyset_code(der, hpke)  # the same code on both sides
    assert out["issues"] == 1 and out["issue_keys"] == ["blinded"] and len(out["bodies"]) == 1  # once, even if run twice
    body = out["bodies"][0]
    assert (body["reviewee"], body["role"], body["cycle_id"]) == (PULSE_TARGET, "pulse", cycle)
    accepted = relay._check(OneKeyStore(cycle, der), json.dumps(body).encode())  # every relay check, real code
    salt = base64.b64decode(body["salt"])
    assert accepted.target_commit == pulse_target_commit(cycle, salt)
    plain = decrypt_answer(secret, cycle, base64.b64decode(body["ciphertext"]))
    assert len(plain) == 2048 and plain.rstrip(b" ")[-1:] == b"}"  # padded to the first bucket with spaces
    parsed = parse_pulse_answer(plain, questions={"enps": "nps11", "impact": "agree5", "voice": "agree5"})
    assert parsed.salt == salt and parsed.attempt == 0 and parsed.answers == {"enps": 9, "impact": None, "voice": 2}
    st = out["storage"]
    receipt = bb.receipt_hash(bb.ballot_token(base64.b64decode(body["message"]))).hex()
    assert json.loads(st[f"sv-receipt:rh1:{cycle}"]) == {"list": [receipt]}  # T2: the hash only
    assert json.loads(st[f"sv-pulse:rh1:{cycle}"]) == {"sent": True}  # L1: nothing but `sent` is kept
    assert st["sv-code:rh1:other-360-cycle"] == "x"
    with pytest.raises(relay._Refuse):  # the same body aimed at a 360 role of the wave: no such key
        relay._check(OneKeyStore(cycle, der), json.dumps({**body, "role": "peer"}).encode())


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_lost_responses_are_retried_after_a_reload_with_the_same_ballot_and_no_answer_is_stored(tmp_path):
    sk = bb.private_from_primes(SAFE_P, SAFE_Q)
    der = sk.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    hpke = X25519PrivateKey.generate().public_key().public_bytes_raw()
    cycle = "6f1d1f44-0000-4000-8000-0000000000c2"
    out = _node(tmp_path, spki=der.hex(), hpke=hpke.hex(), jwk=safe_jwk(), info=bb.ballot_info(cycle, PULSE_TARGET, "pulse").hex(),
                cycle=cycle, ns=protocol.namespace(), code=bb.pulse_keyset_code(der, hpke), items=[{"q": "enps", "score": 9}],
                lose_issue=1, lose_submit=1, failures=2)
    assert out["old_entry"] is None  # secrets an older build left in storage are dropped on load
    assert out["errors"] == ["network", "network"]  # the issuance response, then the relay's confirmation
    assert len(out["blinded"]) == 2 and len(set(out["blinded"])) == 1  # the same blinded message; none after the signature
    assert len(out["bodies"]) == 2
    first, again = out["bodies"]
    assert all(first[f] == again[f] for f in ("message", "signature", "salt"))  # one ballot, one commitment
    relay._check(OneKeyStore(cycle, der), json.dumps(again).encode())
    codes = sorted([f"sv-pcode:rh1:{cycle}", "sv-code:rh1:other-360-cycle"])
    assert out["stored"] == [codes, codes]  # between the tries nothing of the ballot is in localStorage
    assert json.loads(out["storage"][f"sv-pulse:rh1:{cycle}"]) == {"sent": True}
    # the tab: exactly these fields (no answer, no score), the blinding inverse only until the signature is there; then nothing
    assert out["tab_start"] == ["other"]  # another person's ballot and that of a closed wave are dropped on load
    assert [sorted(t) for t in out["tab"]] == [["blinded", "inv", "prepared"], ["prepared", "salt", "sig"]]
    assert out["tab_end"] == ["other"]


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
@pytest.mark.parametrize("refusal,error,state", [({"refuse_issue": "already-issued"}, "already-issued", None),
                                                 ({"refuse_submit": True}, "not-accepted", {"failed": True})])
def test_a_refused_ballot_leaves_the_tab(tmp_path, refusal, error, state):
    sk = bb.private_from_primes(SAFE_P, SAFE_Q)
    der = sk.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    hpke = X25519PrivateKey.generate().public_key().public_bytes_raw()
    cycle = "6f1d1f44-0000-4000-8000-0000000000c3"
    out = _node(tmp_path, spki=der.hex(), hpke=hpke.hex(), jwk=safe_jwk(), info=bb.ballot_info(cycle, PULSE_TARGET, "pulse").hex(),
                cycle=cycle, ns=protocol.namespace(), code=bb.pulse_keyset_code(der, hpke), items=[{"q": "enps", "score": 9}],
                failures=1, **refusal)
    assert out["errors"] == [error] and out["tab"] == [None] and out["tab_end"] == ["other"]
    assert json.loads(out["storage"].get(f"sv-pulse:rh1:{cycle}", "null")) == state


def test_pulse_keyset_code_is_separate_and_the_360_code_is_unchanged():
    keys = {r: bytes([i]) * 300 for i, r in enumerate(bb.ROLES)}
    hpke = b"\x07" * 32
    by_hand = hashlib.sha256(b"".join(hashlib.sha256(keys[r]).digest() for r in ("self", "manager", "peer", "report"))
                             + hashlib.sha256(hpke).digest()).hexdigest()
    assert bb.ROLES == ("self", "manager", "peer", "report") and bb.keyset_code(keys, hpke) == by_hand
    pulse = bb.pulse_keyset_code(keys["self"], hpke)
    assert pulse == hashlib.sha256(b"".join(hashlib.sha256(p).digest() for p in (b"pulse-keyset", keys["self"], hpke))).hexdigest()
    assert pulse != bb.keyset_code(keys, hpke) and pulse != bb.pulse_keyset_code(keys["peer"], hpke)


class PulseUnlockConn(UnlockConn):
    """The fake unlock connection of test_state_integrity, for a cycle whose kind is `kind`."""

    def __init__(self, pub, kind):
        super().__init__(pub, dues=[False, False], pubs=[pub, pub])
        self.kind = kind

    def execute(self, sql, params=()):
        if sql.startswith("SELECT kind FROM cycle"):
            return Result((self.kind,))
        return super().execute(sql, params)


@pytest.mark.parametrize("kind", ["pulse", "360"])
def test_poll_once_routes_a_pulse_wave_to_the_pulse_job(worker, monkeypatch, kind):  # noqa: F811
    raw, pub, ran = worker  # the fixture's stand-in replaces the 360 job's run
    pulse_ran = []
    monkeypatch.setattr(unlock_worker.pulse_job, "run", lambda conn, cid, shares, **k: pulse_ran.append((cid, k)))
    assert unlock_worker.poll_once(PulseUnlockConn(pub, kind), WINDOW, raw) == "done"
    if kind == "pulse":
        assert pulse_ran == [("cyc", {})] and ran == []  # no --k: the pulse threshold is the engine constant
    else:
        assert pulse_ran == [] and ran == [1]


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_open_question_is_not_sent_as_a_score_row(tmp_path):
    """The page renders the open question as one more fieldset: with it as a row the job refused the whole answer."""
    page = (Path(veilback.web.__file__).parent / "templates/pulse_form.html").read_text(encoding="utf-8")
    assert 'data-text="{{ q.code }}"' in page and 'data-q="{{ q.code }}"' in page
    root = Path(__file__).resolve().parents[1].as_posix()
    head = NODE.split("const pf = await", 1)[0] + 'const { readScores, buildPulseAnswer } = await import(at("js/pulse_form.js"));'
    script = tmp_path / "scores.mjs"
    script.write_text(head + f"""
const set = (data, value) => ({{ dataset: data, querySelector: () => (value === undefined ? null : {{ value }}) }});
const {{ items, touched }} = readScores([set({{ q: "enps" }}, "9"), set({{ q: "mood" }}, ""), set({{ text: "open" }})]);
console.log(JSON.stringify({{ touched, none: readScores([set({{ q: "enps" }})]).touched,
  body: buildPulseAnswer(items, {json.dumps(base64.b64encode(bytes(32)).decode())}, 0, null, null, "words") }}));
""", encoding="utf-8")
    r = subprocess.run(["node", str(script)], input=json.dumps({"root": root}), text=True, capture_output=True, timeout=60)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["touched"] is True and out["none"] is False
    doc = json.loads(out["body"])
    assert doc["answers"] == [{"q": "enps", "score": 9}, {"q": "mood", "score": None}] and doc["text"] == "words"
    assert pulse_schema._check(doc, {"enps": "nps11", "mood": "agree5", "open": pulse_schema.TEXT_SCALE}, (), "department")
