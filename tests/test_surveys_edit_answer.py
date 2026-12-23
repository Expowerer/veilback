"""Changing a sent answer (core/edit_ballot.py): what the relay accepts, what counts at aggregation, what the batch and
the database do with versions, and the browser's flow under node against the real Python checks. The database test needs
VEILBACK_TEST_PG_ADMIN_URL."""
import base64
import contextlib
import json
import shutil
import subprocess
import uuid

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from test_pulse_migrations import ADMIN_URL, admin, as_role, dbname  # noqa: F401  (fresh database per module)
from test_surveys_answer_form import ROOT
from test_surveys_ballot import safe_jwk
from test_surveys_relay import CYCLE, HPKE_PUB, SK, _body, _der
from veilback.core import blind_ballot as bb, edit_ballot
from veilback.core.hpke import decrypt_answer, encrypt_answer
from veilback.core.report_build import build_reports
from veilback.core.shamir import new_secret, public_key_fingerprint, split_secret
from veilback.jobs import aggregate_destroy, lifecycle
from veilback.web import relay
from veilback.web.relay_batch import Accepted, Batcher

b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
REVIEWEE = "bob@x"


class Store:
    def __init__(self, der):
        self.der = der

    def sign_key(self, cycle_id, role):
        return self.der


class Ballot:
    """What the browser holds of one changeable ballot."""

    def __init__(self, cycle=CYCLE, role="peer"):
        self.cycle, self.role = cycle, role
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.pub = self.key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        info = bb.ballot_info(cycle, REVIEWEE, role)
        msg = bb.prepare(bb.ballot_message(cycle, REVIEWEE, role, _nonce=edit_ballot.nonce(self.pub)))
        blinded = bb.blind(SK.public_key(), msg, info)
        self.message = msg
        self.sig = bb.finalize(SK.public_key(), blinded, bb.blind_sign(SK, blinded.blinded_msg, info))
        self.salt = bytes([7]) * 32

    def body(self, version, score=3, *, hpke=HPKE_PUB, key=None, unreadable=False, comment=None):
        doc = {"v": 3, "reviewee": REVIEWEE, "role": self.role, "salt": b64(self.salt),
               "ballot": b64(edit_ballot.ballot_id(self.message)), "version": version, "attempt": 0,
               "answers": [{"q": "q1", "score": score, **({"comment": comment} if comment else {})}]}
        ct = encrypt_answer(hpke, self.cycle, b"unreadable" if unreadable else json.dumps(doc).encode())
        r, s = utils.decode_dss_signature((key or self.key).sign(
            edit_ballot.signed_bytes(self.message, version, self.salt, ct), ec.ECDSA(hashes.SHA256())))
        return {"cycle_id": self.cycle, "reviewee": REVIEWEE, "role": self.role, "salt": b64(self.salt),
                "message": b64(self.message), "signature": b64(self.sig), "ciphertext": b64(ct), "key": b64(self.pub),
                "version": version, "version_signature": b64(r.to_bytes(32, "big") + s.to_bytes(32, "big"))}

    def legacy(self):
        return {k: v for k, v in self.body(1).items() if k in relay._FIELDS}


def check(body, der=None):
    return relay._check(Store(der or _der(SK)), json.dumps(body).encode())


def test_the_relay_accepts_a_version_only_from_the_ballots_own_key():
    ballot = Ballot()
    item = check(ballot.body(2))
    assert item.version == 2 and item.marker and item.slot and item.token == bb.ballot_token(ballot.message)
    other = Ballot()
    swapped = {**ballot.body(2), "ciphertext": ballot.body(2)["ciphertext"]}  # another ciphertext, old signature
    forged = {**other.body(9), "message": b64(ballot.message), "signature": b64(ballot.sig)}  # captured ballot, own key
    for bad in (ballot.body(2, key=other.key), swapped, forged, {**ballot.body(2), "version": 3}, ballot.body(0),
                ballot.body(51), {**ballot.body(1), "version": True}, {k: v for k, v in ballot.body(1).items() if k != "key"}):
        with pytest.raises(relay._Refuse):
            check(bad)
    with pytest.raises(relay._Refuse):  # a pulse ballot is never changeable
        check(Ballot(role="pulse").body(1))
    assert check(_body()).version == 0  # the unchangeable shape still works


def _reports(bodies, secret, reviewee_count=1):
    items = [check(b) for b in bodies]
    return build_reports([(i.target_commit, decrypt_answer(secret, i.cycle_id, i.ciphertext)) for i in items],
                         cycle_id=items[0].cycle_id, questions=["q1"], manager_counts={},
                         assigned={(REVIEWEE, "self"): reviewee_count}, k=3)


def _keys():
    secret = new_secret()
    return secret, X25519PrivateKey.from_private_bytes(secret).public_key().public_bytes_raw()


def test_only_the_highest_version_counts_in_any_order():
    secret, pub = _keys()
    ballot = Ballot(role="self")
    v1, v2 = ballot.body(1, 1, hpke=pub), ballot.body(2, 5, hpke=pub)
    for order in ([v1, v2], [v2, v1], [v2, v1, v1]):
        built = _reports(order, secret)
        assert (built.received, built.rejected, built.superseded) == (1, 0, len(order) - 1)
        assert built.reports[REVIEWEE]["total"] == _reports([v2], secret).reports[REVIEWEE]["total"]


def test_neither_payload_form_matches_the_others_commitment():
    """Else one ballot could send one changeable and one unchangeable answer and count twice."""
    secret, pub = _keys()
    ballot = Ballot(role="self")
    body = ballot.body(1, hpke=pub)
    as_legacy = {k: v for k, v in body.items() if k in relay._FIELDS}  # v3 payload under the v2 commitment
    v2_doc = {"v": 2, "reviewee": REVIEWEE, "role": "self", "salt": b64(ballot.salt), "attempt": 0, "answers": []}
    item = check(body)
    for commit, plain in ((check(as_legacy).target_commit, decrypt_answer(secret, CYCLE, check(body).ciphertext)),
                          (item.target_commit, json.dumps(v2_doc).encode())):
        built = build_reports([(commit, plain)], cycle_id=CYCLE, questions=["q1"], manager_counts={}, assigned={}, k=3)
        assert (built.rejected, built.reports) == (1, {})


def test_sending_your_own_answer_again_cannot_force_a_batch_out():
    written = []
    batcher = Batcher(lambda items: written.append(items) or len(items), size=3)
    item = lambda token, version: Accepted(token, CYCLE, b"c", b"%d" % version, version=version)  # noqa: E731
    assert batcher.add(item(b"a", 1))
    assert all(batcher.add(item(b"a", v)) for v in range(2, 9)) and not batcher.add(item(b"a", 8))
    assert not batcher.add(item(b"a", 2)) and batcher.pending() == 1 and not written  # an older one changes nothing
    batcher.add(item(b"b", 1))
    batcher.add(item(b"c", 1))
    assert sorted((w.token, w.ciphertext) for w in written[0]) == [(b"a", b"8"), (b"b", b"1"), (b"c", b"1")]
    batcher.add(item(b"a", 9))  # a change after the write is not a new ballot
    batcher.add(item(b"d", 1))
    batcher.add(item(b"e", 1))
    assert len(written) == 1 and batcher.pending() == 3
    batcher.add(item(b"f", 1))
    assert len(written) == 2 and {w.token for w in written[1]} == {b"a", b"d", b"e", b"f"}


def _launched(admin, as_role, peers):  # noqa: F811
    """A launched cycle and `send`, which writes one body through the real relay batch."""
    secret, pub = _keys()
    cid = str(admin.execute("INSERT INTO cycle (name) VALUES ('TEST versions') RETURNING id").fetchone()[0])
    admin.execute("INSERT INTO cycle_question (cycle_id, position, question_id) VALUES (%s, 1, 'q1')", (cid,))
    for i in range(peers):
        admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, 'peer', true)",
                      (cid, REVIEWEE, f"p{i}@x"))
    admin.execute("INSERT INTO cycle_key (cycle_id, hpke_public_key, hpke_fingerprint) VALUES (%s, %s, %s)",
                  (cid, pub, public_key_fingerprint(secret)))
    admin.execute("INSERT INTO published_counts (cycle_id) VALUES (%s) ON CONFLICT DO NOTHING", (cid,))
    admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))

    class Pool:
        @contextlib.contextmanager
        def connection(self):
            with as_role("surveys_submit") as conn:
                yield conn

    batcher = relay._pg_batcher(Pool())

    def send(body):
        batcher.add(check(body))
        batcher.flush()

    send.batcher = batcher
    return cid, secret, pub, send


def _close(admin, cid):  # noqa: F811
    admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
    admin.execute("SELECT relay_mark_flushed(%s)", (cid,))


@pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")
def test_versions_in_the_database_and_at_aggregation(admin, as_role, dbname, monkeypatch):  # noqa: F811
    monkeypatch.setenv("SURVEYS_EXPECTED_DB", dbname)
    secret, pub = _keys()
    cid = str(admin.execute("INSERT INTO cycle (name) VALUES ('TEST edit') RETURNING id").fetchone()[0])
    admin.execute("INSERT INTO cycle_question (cycle_id, position, question_id) VALUES (%s, 1, 'q1')", (cid,))
    admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, 'self', true)",
                  (cid, REVIEWEE, REVIEWEE))
    admin.execute("INSERT INTO cycle_key (cycle_id, hpke_public_key, hpke_fingerprint) VALUES (%s, %s, %s)",
                  (cid, pub, public_key_fingerprint(secret)))
    admin.execute("INSERT INTO published_counts (cycle_id) VALUES (%s) ON CONFLICT DO NOTHING", (cid,))
    admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))

    class Pool:
        @contextlib.contextmanager
        def connection(self):
            with as_role("surveys_submit") as conn:
                yield conn

    batcher = relay._pg_batcher(Pool())

    def send(body):
        batcher.add(check(body))
        batcher.flush()

    def rows(table):
        return admin.execute(f"SELECT count(*) FROM {table} WHERE cycle_id = %s", (cid,)).fetchone()[0]

    ballot = Ballot(cid, "self")
    first = ballot.body(1, 1, hpke=pub)
    send(first)
    stored = admin.execute("SELECT id, ctid, xmin, ciphertext FROM submission").fetchall()
    send(ballot.body(2, 5, hpke=pub))
    assert (rows("submission"), rows("spent_token"), rows("ballot_slot")) == (2, 1, 3)
    # the earlier row was not touched: nothing marks it as the replaced one
    assert stored[0] in admin.execute("SELECT id, ctid, xmin, ciphertext FROM submission").fetchall()
    batcher._seen.clear()  # a restarted relay: a replayed version is still not stored again
    send(first)
    assert rows("submission") == 2

    old = Ballot(cid, "self")  # sent unchangeable first: the changeable shape of the same ballot is refused
    send(old.legacy())
    batcher._seen.clear()
    send(old.body(1, hpke=pub))
    assert (rows("submission"), rows("spent_token"), rows("ballot_slot")) == (3, 2, 3)
    send({**ballot.legacy()})  # and the other way round
    assert rows("submission") == 3
    with as_role("surveys_submit") as conn:
        for sql in ("SELECT * FROM ballot_slot", "DELETE FROM ballot_slot", "UPDATE ballot_slot SET slot = slot"):
            with pytest.raises(Exception, match="permission denied"):
                conn.execute(sql)
    admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
    batcher.flush_cycle(cid)
    with as_role("surveys_aggregate") as agg:
        aggregate_destroy.reshuffle(agg, cid)
        counts = aggregate_destroy.run(agg, cid, split_secret(secret)[:2], k=3)
    assert counts == {"received": 2, "rejected": 1, "destroyed": 2, "reports": 1}  # rejected: the legacy shape of a v3 text
    assert (rows("submission"), rows("spent_token"), rows("ballot_slot"), rows("receipt")) == (0, 0, 0, 2)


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
const keyStore = new Map();
const vault = af.makeVault({ get: async (n) => keyStore.get(n), add: async (n, k) => keyStore.get(n) || (keyStore.set(n, k), k) });
const alg = { name: "RSA-PSS", hash: "SHA-384" };
const priv = await crypto.subtle.importKey("jwk", input.jwk, alg, true, ["sign"]);
const pub = await crypto.subtle.importKey("jwk", { kty: "RSA", alg: "PS384", n: input.jwk.n, e: input.jwk.e }, alg, true, ["verify"]);
const spki = new Uint8Array(await crypto.subtle.exportKey("spki", pub));
const hpke = af.unb64(input.hpke);
const show = async (b) => af.displayFingerprint(await af.sha256hex(b));
const roles = ["self", "manager", "peer", "report"];
const code = await af.keysetCode(Object.fromEntries(roles.map((r) => [r, spki])), hpke);
const cfg = { ns: "veilback", cycleId: input.cycle, reviewee: "bob@x", role: "self", rh: "R", gen: "0", keysUrl: "k",
  hpkeUrl: "h", issueUrl: "i", doneUrl: "d", keep: true, until: "2999-01-01T00:00:00+00:00" };
const store = new Map(), bodies = [], log = { issued: 0, done: 0 };
let fail = null, reply = "stored";
const io = {
  vault,
  storage: { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, v), removeItem: (k) => store.delete(k),
    get length() { return store.size; }, key: (i) => [...store.keys()][i] },
  withLock: (_n, fn) => fn(),
  getJson: async (u) => u === "k" ? { keys: await Promise.all(roles.map(async (r) => ({ role: r, public_key: af.b64(spki), fingerprint: await show(spki) }))) }
    : { public_key: input.hpke, fingerprint: await show(hpke) },
  postIssue: async (_u, p) => { log.issued++; return af.b64(await brsa.RSAPBSSA.SHA384.PSS.Randomized().blindSign(priv, af.unb64(p.blinded), af.ballotInfo(cfg.cycleId, cfg.reviewee, cfg.role))); },
  postSubmit: async (body) => { if (fail) throw new af.FlowError(fail); bodies.push(JSON.parse(body)); return reply; },
  postDone: async () => { log.done++; },
};
const KEY = af.ballotKey(cfg), state = () => JSON.parse(store.get(KEY));
const items = (score) => [{ q: "q1", score, comment: "c" + score }];
const rejects = (p, c) => assert.rejects(p, (e) => e.code === c);
store.set(af.codeKey(cfg), code);
await af.runSubmit(cfg, items(1), io);
const score = async () => (await af.openCopy(cfg, io))[0].score;
assert.ok(state().sealed && !("answers" in state()) && state().done && !("inv" in state()) && !("blinded" in state()));
await rejects(af.runSubmit(cfg, items(2), io), "already-sent"); // a second tab that still shows the empty form
await af.runEdit(cfg, items(5), io);
assert.deepEqual([log.issued, log.done, bodies.length, state().n], [1, 1, 2, 2]); // no new permit, no second "done"
assert.deepEqual(Object.keys(bodies[0]).sort(), Object.keys(bodies[1]).sort()); // a change looks like a first send
fail = "not-accepted"; // the cycle closed: the earlier version stays the kept one
await rejects(af.runEdit(cfg, items(3), io), "change-refused");
assert.equal(await score(), 5);
fail = "network"; // reply lost: keep what may be counted, and never reuse its version
await rejects(af.runEdit(cfg, items(4), io), "network");
assert.ok(state().unconfirmed && (await score()) === 4);
const lost = state().n;
fail = null;
await af.runEdit(cfg, items(4), io);
assert.ok(bodies.at(-1).version === lost + 1 && !state().unconfirmed);
// the relay already holds that version or a later one (an older copy of the browser profile): not a success
reply = "already_stored";
const tried = state().n;
await rejects(af.runEdit(cfg, items(2), io), "not-confirmed");
assert.ok(state().unconfirmed && state().n === tried + 1);
reply = "stored";
await af.runEdit(cfg, items(4), io);
assert.ok(bodies.at(-1).version === tried + 2 && !state().unconfirmed);
// with the keys checked at page load, saving a change asks the web server for nothing
const keys = await af.verifyKeys(cfg, io), getJson = io.getJson;
io.getJson = async () => { throw new Error("a change asked the web server"); };
await af.runEdit({ ...cfg, keys }, items(4), io);
io.getJson = getJson;
const row = `${cfg.cycleId}:self:bob@x`;
af.wipeStale(io.storage, "R", [], [row]); // done, copy kept: it and the cycle's code stay
assert.ok(store.has(KEY) && store.has(af.codeKey(cfg)));
assert.equal(af.keptCopy(io.storage, { ...cfg, gen: "1" }), null); // re-issued: not edited
store.set(KEY, JSON.stringify({ ...state(), until: "2000-01-01T00:00:00+00:00" }));
assert.equal(af.keptCopy(io.storage, cfg), null);
af.wipeStale(io.storage, "R", [], [row]); // past the deadline
assert.ok(!store.has(KEY) && !store.has(af.codeKey(cfg)));
await rejects(af.runEdit(cfg, items(1), io), "no-copy");
store.clear(); store.set(af.codeKey(cfg), code); // opted out: nothing is kept after the send
await af.runSubmit({ ...cfg, keep: false }, items(2), io);
assert.ok(!store.has(KEY));
console.log(JSON.stringify({ bodies: bodies.slice(0, 2) }));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_browsers_versions_pass_the_python_checks_and_the_last_one_counts(tmp_path):
    secret, pub = _keys()
    cycle = str(uuid.uuid4())
    script = tmp_path / "edit.mjs"
    script.write_text(NODE, encoding="utf-8")
    r = subprocess.run(["node", str(script)], text=True, capture_output=True, timeout=120,
                       input=json.dumps({"root": ROOT.as_posix(), "jwk": safe_jwk(), "hpke": b64(pub), "cycle": cycle}))
    assert r.returncode == 0, r.stderr[-800:]
    bodies = json.loads(r.stdout.strip().splitlines()[-1])["bodies"]
    jwk = safe_jwk()
    num = lambda k: int.from_bytes(base64.urlsafe_b64decode(jwk[k] + "=="), "big")  # noqa: E731
    der = _der(bb.private_from_primes(num("p"), num("q")))
    items = [check(b, der) for b in bodies]
    assert [i.version for i in items] == [1, 2] and items[0].token == items[1].token
    assert items[0].target_commit != items[1].target_commit  # the stored rows do not show they are one ballot's
    built = build_reports([(i.target_commit, decrypt_answer(secret, cycle, i.ciphertext)) for i in items],
                          cycle_id=cycle, questions=["q1"], manager_counts={}, assigned={(REVIEWEE, "self"): 1}, k=3)
    assert (built.received, built.rejected, built.superseded) == (1, 0, 1)
    assert "c5" in json.dumps(built.reports) and "c1" not in json.dumps(built.reports)


@pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")
@pytest.mark.parametrize("other_bad, stops", [(1, False), (2, True)])
def test_one_permits_many_unreadable_versions_count_once(admin, as_role, dbname, monkeypatch, other_bad, stops):  # noqa: F811
    """J7 is max(2, 5 %) of bad PERMITS: one permit sending 20 unreadable versions is one of them, not 20."""
    monkeypatch.setenv("SURVEYS_EXPECTED_DB", dbname)
    cid, secret, pub, send = _launched(admin, as_role, peers=10)
    spammer = Ballot(cid)
    for version in range(1, 21):
        send(spammer.body(version, hpke=pub, unreadable=True))
    for _ in range(4):
        send(Ballot(cid).body(1, hpke=pub))
    changed = Ballot(cid)  # a readable change beside them is not an extra of the bad ones
    send(changed.body(1, hpke=pub))
    send(changed.body(2, 5, hpke=pub))
    old = Ballot(cid).legacy()  # a second bad permit, of the unchangeable shape: its commitment does not fit
    old["ciphertext"] = b64(encrypt_answer(pub, cid, b"unreadable"))
    send(old)
    if other_bad == 2:
        send(Ballot(cid).body(1, hpke=pub, unreadable=True))
    _close(admin, cid)
    with as_role("surveys_aggregate") as agg:
        aggregate_destroy.reshuffle(agg, cid)
        if stops:
            with pytest.raises(aggregate_destroy.SchemaCutoffError):
                aggregate_destroy.run(agg, cid, split_secret(secret)[:2], k=3)
            return
        counts = aggregate_destroy.run(agg, cid, split_secret(secret)[:2], k=3)
    assert counts == {"received": 7, "rejected": 2, "destroyed": 7, "reports": 1}
    assert admin.execute("SELECT received, rejected, destroyed FROM published_counts WHERE cycle_id = %s",
                         (cid,)).fetchone() == (7, 2, 7)


@pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")
def test_an_abandoned_cycle_publishes_one_answer_per_permit(admin, as_role, dbname, monkeypatch):  # noqa: F811
    monkeypatch.setenv("SURVEYS_EXPECTED_DB", dbname)
    cid, _secret, pub, send = _launched(admin, as_role, peers=3)
    mine = Ballot(cid)
    for version in range(1, 6):
        send(mine.body(version, hpke=pub))
    send(Ballot(cid).body(1, hpke=pub))
    _close(admin, cid)
    with as_role("surveys_submit") as conn, pytest.raises(Exception, match="permission denied"):
        conn.execute("SELECT spent_count(%s)", (cid,))
    with as_role("surveys_aggregate") as agg:
        counts = lifecycle.abandon_cycle(agg, cid, admin="a@x.test", holder="h@x.test")
    assert counts == {"received": 2, "rejected": 0, "destroyed": 2}


SHELL = r"""
import { readFileSync } from "node:fs";
import assert from "node:assert/strict";
const shell = readFileSync(JSON.parse(readFileSync(0, "utf8")).root + "/src/veilback/web/static/js/shell.js", "utf8");
const copy = (until) => JSON.stringify({ sent: true, done: true, answers: [], ...(until ? { until } : {}) });
const PAST = "2000-01-01T00:00:00+00:00", AHEAD = "2999-01-01T00:00:00+00:00", LATER = "2999-02-01T00:00:00+00:00";
function visit(entries, meta) {
  const m = new Map(Object.entries(entries));
  const ls = { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => m.set(k, v), removeItem: (k) => m.delete(k),
    get length() { return m.size; }, key: (i) => [...m.keys()][i] };
  const tag = meta && { getAttribute: (n) => ({ "data-rh": meta.rh, "data-kept-open": JSON.stringify(meta.cycles) })[n] };
  const doc = { documentElement: { lang: "en", setAttribute() {}, getAttribute: () => null }, querySelectorAll: () => [],
    querySelector: (s) => (s === 'meta[name="sv-open"]' ? tag : null), getElementById: () => null, readyState: "loading",
    addEventListener() {} }; // the page is not parsed yet: the copies must be tidied before the form script reads them
  new Function("window", "document", "localStorage", "sessionStorage", "location", shell)(
    { localStorage: ls, addEventListener() {}, setTimeout() {}, location: { pathname: "/app/" } }, doc, ls, ls, { pathname: "/app/" });
  return Object.fromEntries([...m].map(([k, v]) => [k, JSON.parse(v).until ?? ""]));
}
const all = { "sv-ballot:R:closed:peer:b": copy(AHEAD), "sv-ballot:R:nodeadline-closed:peer:b": copy(),
  "sv-ballot:R:moved:peer:b": copy(PAST), "sv-ballot:R:open:peer:b": copy(), "sv-ballot:OTHER:closed:peer:b": copy(AHEAD),
  "sv-ballot:OTHER:old:peer:b": copy(PAST) };
assert.deepEqual(visit(all, { rh: "R", cycles: { moved: LATER, open: "" } }), { "sv-ballot:R:moved:peer:b": LATER,
  "sv-ballot:R:open:peer:b": "", "sv-ballot:OTHER:closed:peer:b": AHEAD });
// signed out (no list): only the deadline decides
assert.deepEqual(Object.keys(visit(all, null)).sort(), ["sv-ballot:OTHER:closed:peer:b", "sv-ballot:R:closed:peer:b",
  "sv-ballot:R:nodeadline-closed:peer:b", "sv-ballot:R:open:peer:b"]);
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_a_portal_page_drops_the_copies_of_cycles_no_longer_open(tmp_path):
    script = tmp_path / "shell.mjs"
    script.write_text(SHELL, encoding="utf-8")
    r = subprocess.run(["node", str(script)], text=True, capture_output=True, timeout=60,
                       input=json.dumps({"root": ROOT.as_posix()}))
    assert r.returncode == 0, r.stderr[-800:]
