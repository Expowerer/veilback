"""A refusal at or after the deadline never costs the ballot: the relay says why by the server's clock, and the shipped
answer_form.js (run under node, with a device clock wrong in both directions) keeps the permit and the salt."""
import json
import pathlib
import shutil
import subprocess

import pytest

from veilback.web.relay import _Refuse, _PastDeadline, _check
from test_surveys_ballot import safe_jwk
from test_surveys_relay import CYCLE, FakeStore, _body

ROOT = pathlib.Path(__file__).resolve().parents[1]


class PastStore(FakeStore):
    """A launched cycle whose deadline has passed: no key, still launched."""

    def sign_key(self, cycle_id, role):
        return None

    def cycle_accepting(self, cycle_id):
        return False


def test_the_relay_names_the_deadline_only_for_a_launched_cycle():
    raw = json.dumps(_body()).encode()
    assert json.loads(raw)["cycle_id"] == CYCLE
    with pytest.raises(_PastDeadline):
        _check(PastStore(), raw)
    with pytest.raises(_Refuse):  # closed: the fixed refusal, nothing about a deadline or an extension
        _check(PastStore(launched=False), raw)


NODE = r"""
import { readFileSync } from "node:fs";
import { register } from "node:module";
import { pathToFileURL } from "node:url";
import assert from "node:assert/strict";
const input = JSON.parse(readFileSync(0, "utf8")), root = input.root;
const at = (p) => pathToFileURL(root + "/src/veilback/web/static/" + p).href;
register("data:text/javascript," + encodeURIComponent(`export async function resolve(s, c, n) { return s === "@hpke/common" ? { url: ${JSON.stringify(at("vendor/hpke-common-1.13.0/esm/mod.js"))}, shortCircuit: true } : n(s, c); }`));
const af = await import(at("js/answer_form.js"));
const brsa = await import(at("vendor/blindrsa-ts-0.4.6/lib/src/index.js"));
const roles = ["self", "manager", "peer", "report"], alg = { name: "RSA-PSS", hash: "SHA-384" };
const priv = await crypto.subtle.importKey("jwk", input.jwk, alg, true, ["sign"]);
const pub = await crypto.subtle.importKey("jwk", { kty: "RSA", alg: "PS384", n: input.jwk.n, e: input.jwk.e }, alg, true, ["verify"]);
const spki = new Uint8Array(await crypto.subtle.exportKey("spki", pub));
const hpke = crypto.getRandomValues(new Uint8Array(32));
const show = async (b) => af.displayFingerprint(await af.sha256hex(b));
const code = await af.keysetCode(Object.fromEntries(roles.map((r) => [r, spki])), hpke);

// the relay's HTTP answer, read by the page's own postSubmit
let relay = [200, { status: "stored" }];
globalThis.window = { localStorage: {} };
globalThis.fetch = async () => ({ status: relay[0], ok: relay[0] < 300, json: async () => relay[1] });
const post = af.browserIo({}).postSubmit;

const cfg = { ns: "veilback", cycleId: "c1", reviewee: "bob@x", role: "peer", rh: "R", gen: "0", keysUrl: "k", hpkeUrl: "h",
  issueUrl: "i", doneUrl: "d", keep: true, until: "2999-01-01T00:00:00+00:00" };
const keyStore = new Map();
const vault = af.makeVault({ get: async (n) => keyStore.get(n), add: async (n, k) => keyStore.get(n) || (keyStore.set(n, k), k) });
const items = [{ q: "q1", score: 4, comment: "" }];
const realNow = Date.now;
const DAY = 86400000;
for (const skew of [-30 * DAY, 0, 30 * DAY]) { // the device clock: a month slow, right, a month fast
  Date.now = () => realNow() + skew;
  const store = new Map(), bodies = [];
  let issued = 0;
  const io = {
    vault, withLock: (_n, fn) => fn(),
    storage: { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, v), removeItem: (k) => store.delete(k),
      get length() { return store.size; }, key: (i) => [...store.keys()][i] },
    getJson: async (u) => u === "k" ? { keys: await Promise.all(roles.map(async (r) => ({ role: r, public_key: af.b64(spki), fingerprint: await show(spki) }))) }
      : { public_key: af.b64(hpke), fingerprint: await show(hpke) },
    postIssue: async (_u, p) => { issued++; return af.b64(await brsa.RSAPBSSA.SHA384.PSS.Randomized().blindSign(priv, af.unb64(p.blinded), af.ballotInfo(cfg.cycleId, cfg.reviewee, cfg.role))); },
    postSubmit: async (body) => { bodies.push(JSON.parse(body)); return post(body); },
    postDone: async () => {},
  };
  const KEY = af.ballotKey(cfg), state = () => JSON.parse(store.get(KEY));
  store.set(af.codeKey(cfg), code);
  const rejects = (p, c) => assert.rejects(p, (e) => e.code === c);
  relay = [400, { status: "past_deadline" }];
  await rejects(af.runSubmit(cfg, items, io), "past-deadline");
  const kept = state();
  assert.ok(kept.sig && kept.salt && !kept.failed && kept.n === 0, "permit and salt kept, no version used up");
  relay = [200, { status: "stored" }]; // the deadline is extended
  await af.runSubmit(cfg, items, io);
  assert.deepEqual([issued, bodies.length, bodies[1].salt, bodies[1].version], [1, 2, bodies[0].salt, 1]);
  relay = [400, { status: "past_deadline" }]; // a change past the deadline
  await rejects(af.runEdit(cfg, items, io), "change-refused");
  assert.equal(state().n, 1);
  relay = [200, { status: "stored" }];
  await af.runEdit(cfg, items, io);
  assert.equal(bodies.at(-1).version, 2);
  store.clear(); store.set(af.codeKey(cfg), code); // any other refusal is final, whatever the device clock says
  relay = [400, { status: "not_accepted" }];
  await rejects(af.runSubmit(cfg, items, io), "not-accepted");
  assert.deepEqual(state(), { failed: true });
}
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_page_keeps_the_ballot_whatever_the_device_clock_says(tmp_path):
    script = tmp_path / "refusal.mjs"
    script.write_text(NODE, encoding="utf-8")
    r = subprocess.run(["node", str(script)], input=json.dumps({"root": ROOT.as_posix(), "jwk": safe_jwk()}), text=True,
                       capture_output=True, timeout=150)
    assert r.returncode == 0, r.stderr[-1200:]
