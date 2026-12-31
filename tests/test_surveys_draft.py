"""The encrypted draft of an unsent form and the encrypted copy of a sent one (static/js/answer_form.js, shell.js), under node, and what the pages hand the scripts. Browser only: nothing here may touch the network."""
import contextlib
import json
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from test_surveys_answer_form import (ROOT, SETTINGS, FakeMsal, FakeRepo, client, create_app, form_url,  # noqa: F401
                                      setting, sign_in)
from veilback.web.screens import answer_form

node = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")

PRELUDE = r"""
import { readFileSync } from "node:fs";
import { register } from "node:module";
import { pathToFileURL } from "node:url";
import assert from "node:assert/strict";
const root = JSON.parse(readFileSync(0, "utf8")).root;
const at = (p) => pathToFileURL(root + "/src/veilback/web/static/" + p).href;
register("data:text/javascript," + encodeURIComponent(`export async function resolve(s, c, n) {
  if (s === "@hpke/common") return { url: ${JSON.stringify(at("vendor/hpke-common-1.13.0/esm/mod.js"))}, shortCircuit: true };
  return n(s, c); }`));
globalThis.fetch = () => { throw new Error("network"); };
const af = await import(at("js/answer_form.js"));
const memKeys = () => { const m = new Map(); return { m, get: async (n) => m.get(n), add: async (n, k) => m.get(n) || (m.set(n, k), k) }; };
const memStorage = () => { const m = new Map(); return { m, getItem: (k) => m.get(k) ?? null, setItem: (k, v) => m.set(k, String(v)),
  removeItem: (k) => m.delete(k), get length() { return m.size; }, key: (i) => [...m.keys()][i] }; };
const world = () => { const keys = memKeys(), storage = memStorage(), states = [];
  return { keys, storage, states, io: { storage, vault: af.makeVault(keys) } }; };
const cfg = { rh: "RH1", cycleId: "c1", role: "peer", reviewee: "bob@x.test", gen: "0", form: "F1", until: "2999-01-01T00:00:00+00:00" };
const fields = [{ q: "q1", v: "4", c: "SECRET words" }, { q: "q2", v: "", c: "" }];
const KEY = af.draftKey(cfg);
// the parts of IndexedDB that both scripts use; one database, kept in a Map
function fakeIndexedDB() {
  const stores = new Map();
  const req = (run) => { const r = {}; setTimeout(() => { r.result = run(); r.onsuccess?.(); }); return r; };
  return { stores, open: () => {
    const r = {};
    setTimeout(() => {
      r.result = { createObjectStore: (n) => stores.set(n, new Map()), close() {},
        transaction: (n) => ({ objectStore: () => ({ get: (k) => req(() => stores.get(n).get(k)), put: (v, k) => req(() => (stores.get(n).set(k, v), k)) }) }) };
      if (!stores.size) r.onupgradeneeded?.();
      r.onsuccess();
    });
    return r;
  } };
}
"""

DRAFT = PRELUDE + r"""
let w = world();
const d = () => af.drafter(cfg, w.io, (s) => w.states.push(s));
await d().save(fields);
const stored = w.storage.getItem(KEY);
assert.ok(stored && !stored.includes("SECRET") && !stored.includes('"v"'));
assert.deepEqual(w.states, ["saved"]);
const key = w.keys.m.get("RH1");
assert.ok(key.extractable === false && key.algorithm.name === "AES-GCM");
await assert.rejects(crypto.subtle.exportKey("raw", key));
assert.deepEqual(await af.loadDraft(cfg, w.io), fields); // round trip
await d().save(fields);
assert.notEqual(JSON.parse(w.storage.getItem(KEY)).iv, JSON.parse(stored).iv); // a new nonce every save

// another person on this browser: another entry name, theirs is not touched
assert.equal(await af.loadDraft({ ...cfg, rh: "RH2" }, w.io), null);
assert.ok(w.storage.getItem(KEY));
// an entry moved under another person, row or form does not open and is deleted
for (const other of [{ rh: "RH2" }, { reviewee: "eve@x.test" }, { cycleId: "c2" }, { role: "manager" }]) {
  const c = { ...cfg, ...other };
  await af.drafter(c, w.io).save([{ q: "q1", v: "1", c: "" }]); // that person has a key of their own
  w.storage.setItem(af.draftKey(c), stored);
  assert.equal(await af.loadDraft(c, w.io), null, JSON.stringify(other));
  assert.equal(w.storage.getItem(af.draftKey(c)), null);
}
// the questions changed
w.storage.setItem(KEY, stored);
assert.equal(await af.loadDraft({ ...cfg, form: "F2" }, w.io), null);
assert.equal(w.storage.getItem(KEY), null);
assert.notEqual(await af.formVersion([["q1", "", "", "1. A", true]]), await af.formVersion([["q1", "", "", "1. B", true]]));
// changed data, broken entry, lost key: deleted
const box = JSON.parse(stored);
const flipped = af.unb64(box.data); flipped[0] ^= 1;
for (const bad of [JSON.stringify({ ...box, data: af.b64(flipped) }), "{not json"]) {
  w.storage.setItem(KEY, bad);
  assert.equal(await af.loadDraft(cfg, w.io), null);
  assert.equal(w.storage.getItem(KEY), null);
}
w.storage.setItem(KEY, stored);
assert.equal(await af.loadDraft(cfg, { storage: w.storage, vault: af.makeVault(memKeys()) }), null);
assert.equal(w.storage.getItem(KEY), null);
// a key store that does not answer deletes nothing and says so
const dead = { get: async () => { throw new Error("idb"); }, add: async () => { throw new Error("idb"); } };
w.storage.setItem(KEY, stored);
assert.equal(await af.loadDraft(cfg, { storage: w.storage, vault: af.makeVault(dead) }), null);
assert.equal(w.storage.getItem(KEY), stored);
assert.equal(await af.vaultWorks(af.makeVault(dead)), false);
assert.equal(await af.vaultWorks(w.io.vault), true);
const states = [];
await af.drafter(cfg, { storage: w.storage, vault: af.makeVault(dead) }, (s) => states.push(s)).save(fields);
assert.deepEqual(states, ["failed"]);
// past the deadline
w.storage.setItem(KEY, JSON.stringify({ ...box, until: "2000-01-01T00:00:00+00:00" }));
assert.equal(await af.loadDraft(cfg, w.io), null);
await af.drafter({ ...cfg, until: "2000-01-01T00:00:00+00:00" }, w.io, (s) => w.states.push(s)).save(fields);
assert.ok(w.storage.getItem(KEY) === null && w.states.at(-1) === "past");

// delete, stop and an empty form; a save still encrypting is cancelled
let x = d(); await x.save(fields);
const running = x.save(fields); x.remove(); await running;
assert.equal(w.storage.getItem(KEY), null);
x = d(); const late = x.save(fields); x.stop(); await late;
assert.equal(w.storage.getItem(KEY), null);
x.resume(); await x.save(fields);
assert.ok(w.storage.getItem(KEY));
await x.save([{ q: "q1", v: null, c: "" }]);
assert.equal(w.storage.getItem(KEY), null);
// sent (another tab, or the last step still missing): nothing is written
w.storage.setItem(af.ballotKey(cfg), JSON.stringify({ sent: true }));
await d().save(fields);
assert.equal(w.storage.getItem(KEY), null);

// page load: a draft of a sent, closed or expired row goes; an open one and another person's stay
w = world();
const put = (name, until) => w.storage.setItem(name, JSON.stringify({ form: "F1", until, iv: "", data: "" }));
const row = "c1:peer:bob@x.test", later = "2999-01-01T00:00:00+00:00", past = "2000-01-01T00:00:00+00:00";
put(KEY, later); put("sv-draft:RH2:c1:peer:bob@x.test", later);
af.wipeStale(w.storage, "RH1", [row], []);
assert.ok(w.storage.getItem(KEY) && w.storage.getItem("sv-draft:RH2:c1:peer:bob@x.test"));
af.wipeStale(w.storage, "RH1", [], [row]); // sent
assert.equal(w.storage.getItem(KEY), null);
put(KEY, past); af.wipeStale(w.storage, "RH1", [row], []);
assert.equal(w.storage.getItem(KEY), null);
put(KEY, past); af.moveDeadlines(w.storage, "RH1", { c1: later }); af.wipeStale(w.storage, "RH1", [row], []);
assert.equal(JSON.parse(w.storage.getItem(KEY)).until, later); // the deadline moved: the draft stays
"""

# a sent answer: the draft goes once the relay has it
SENT = PRELUDE + r"""
const roles = ["self", "manager", "peer", "report"];
let w = world();
w.storage.setItem(KEY, "draft"); // whatever it holds
const name = af.ballotKey(cfg);
const old = { gen: "0", sent: true, done: true, key: "K", n: 1, answers: [{ q: "q1", score: 4, comment: "SECRET old" }], until: cfg.until };
const other = "sv-ballot:RH2:c1:peer:bob@x.test"; // another person's sealed copy, moved under this name, does not open
w.storage.setItem(other, JSON.stringify({ sealed: await w.io.vault.seal("RH2", other, old.answers) }));
w.storage.setItem(name, w.storage.getItem(other));
assert.equal(await af.openCopy(cfg, w.io), null);
w.storage.removeItem(name);
assert.equal(await af.openCopy(cfg, w.io), null);
// a browser that cannot encrypt: a plain copy is still shown, and a change is not sent
const dead = af.makeVault({ get: async () => { throw new Error("idb"); }, add: async () => { throw new Error("idb"); } });
w.storage.setItem(name, JSON.stringify(old));
assert.deepEqual(await af.openCopy(cfg, { storage: w.storage, vault: dead }), old.answers);
w.storage.setItem(af.codeKey(cfg), "ab");
await assert.rejects(af.runEdit({ ...cfg, keys: { code: "ab" } }, old.answers, { storage: w.storage, vault: dead, withLock: (_n, f) => f(),
  postSubmit: () => { throw new Error("sent"); } }), (e) => e.code === "no-seal");
assert.deepEqual(JSON.parse(w.storage.getItem(name)), old);

// a confirmed send deletes the draft, a failed one keeps it
const pair = await crypto.subtle.generateKey({ name: "RSA-PSS", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-384" }, true, ["sign", "verify"]);
for (const reply of ["server", "stored"]) {
  w = world();
  w.storage.setItem(KEY, "draft");
  // state as after the permit: only the send is left
  const spki = new Uint8Array(await crypto.subtle.exportKey("spki", pair.publicKey));
  const hpke = crypto.getRandomValues(new Uint8Array(32));
  const show = async (b) => af.displayFingerprint(await af.sha256hex(b));
  const code = await af.keysetCode(Object.fromEntries(roles.map((r) => [r, spki])), hpke);
  w.storage.setItem(af.codeKey(cfg), code);
  w.storage.setItem(name, JSON.stringify({ gen: "0", prepared: "AA==", blinded: "AA==", inv: "AA==", sig: "AA==" }));
  const io = { ...w.io, withLock: (_n, f) => f(), postDone: async () => {},
    getJson: async (u) => u === "k" ? { keys: await Promise.all(roles.map(async (r) => ({ role: r, public_key: af.b64(spki), fingerprint: await show(spki) }))) }
      : { public_key: af.b64(hpke), fingerprint: await show(hpke) },
    postSubmit: async () => { if (reply !== "stored") throw new af.FlowError(reply); return reply; } };
  const run = af.runSubmit({ ...cfg, ns: "veilback", keysUrl: "k", hpkeUrl: "h" }, [{ q: "q1", score: 4, comment: "" }], io);
  if (reply === "stored") { await run; assert.equal(w.storage.getItem(KEY), null); }
  else { await assert.rejects(run); assert.equal(w.storage.getItem(KEY), "draft"); }
}
"""

# shell.js, run as the browser runs it on a page without the form script
SHELL = PRELUDE + r"""
const w = world(), s = w.storage;
const later = "2999-01-01T00:00:00+00:00", past = "2000-01-01T00:00:00+00:00";
const put = (k, v) => s.setItem(k, JSON.stringify(v));
put("sv-draft:RH1:open:peer:a@x", { until: past, iv: "", data: "" });
put("sv-draft:RH1:gone:peer:a@x", { iv: "", data: "" });
put("sv-draft:RH1:open:peer:declined@x", { iv: "", data: "" });
put("sv-draft:RH2:gone:peer:a@x", { iv: "", data: "" });
put("sv-draft:RH2:gone:peer:late@x", { until: past, iv: "", data: "" });
put("sv-ballot:RH1:open:peer:a@x", { sent: true, sealed: { iv: "", data: "" } });
put("sv-ballot:RH1:gone:peer:a@x", { sent: true, sealed: { iv: "", data: "" } });
const old = { gen: "0", sent: true, done: true, key: "K", n: 1, answers: [{ q: "q1", score: 1, comment: "SECRET old" }] };
const plain = "sv-ballot:RH1:open:peer:b@x";
put(plain, old);
const el = (attrs) => ({ hidden: true, getAttribute: (n) => attrs[n] ?? null, setAttribute() {}, classList: { toggle() {} } });
const drop = el({ "data-draft-drop": "sv-draft:RH1:open:peer:declined@x" }), odd = el({ "data-draft-drop": "sv-code:RH1:open" });
s.setItem("sv-code:RH1:open", "c");
const link = el({}), edit = { ...el({ "data-edit-key": "sv-ballot:RH1:open:peer:a@x" }), querySelectorAll: (q) => q === "[data-edit-link]" ? [link] : [] };
const meta = el({ "data-rh": "RH1", "data-kept-open": JSON.stringify({ open: later }) });
globalThis.window = { localStorage: s, addEventListener() {}, location: { pathname: "/app/" } };
globalThis.localStorage = s;
globalThis.document = { readyState: "complete", addEventListener() {}, getElementById: () => null,
  documentElement: { lang: "uk", setAttribute() {}, getAttribute: () => null },
  querySelector: (q) => q === 'meta[name="sv-open"]' ? meta : null,
  querySelectorAll: (q) => q === "[data-draft-drop]" ? [drop, odd] : q === "[data-edit-key]" ? [edit] : [] };
const idb = fakeIndexedDB();
window.indexedDB = idb; window.crypto = crypto; window.btoa = btoa;
new Function(readFileSync(root + "/src/veilback/web/static/js/shell.js", "utf8"))();
assert.deepEqual([...s.m.keys()].sort(), ["sv-ballot:RH1:open:peer:a@x", "sv-ballot:RH1:open:peer:b@x", "sv-code:RH1:open",
  "sv-draft:RH1:open:peer:a@x", "sv-draft:RH2:gone:peer:a@x"]);
assert.equal(JSON.parse(s.getItem("sv-draft:RH1:open:peer:a@x")).until, later); // the deadline moved
assert.equal(link.hidden, false); // an encrypted copy still shows the link
// the old plain copy is encrypted, the rest of the entry unchanged, and the form script reads it with the same key
await window.svSealed;
const keys = af.idbKeys(idb), moved = await af.storedName(keys, plain);
assert.equal(s.getItem(plain), null); // renamed at this visit
const entry = JSON.parse(s.getItem(moved));
assert.ok(entry.sealed && !("answers" in entry) && !s.getItem(moved).includes("SECRET"));
assert.deepEqual([entry.gen, entry.sent, entry.done, entry.key, entry.n], ["0", true, true, "K", 1]);
const c = { ...cfg, rh: "RH1", cycleId: "open", reviewee: "b@x" };
const vault = af.makeVault(keys), io = { storage: s, vault, keys };
await af.useStoredNames(c, io, ["open:peer:b@x"], ["open"]);
assert.deepEqual(await af.openCopy(c, io), old.answers);
assert.equal(idb.stores.get("keys").get("RH1").extractable, false);
assert.equal(await af.vaultWorks(vault), true);
"""


# stored names: nothing of the cycle, role or rated person; shell.js converts old entries and agrees with answer_form.js
NAMES = PRELUDE + r"""
const s = memStorage(), idb = fakeIndexedDB(), later = "2999-01-01T00:00:00+00:00";
const c = { ...cfg, cycleId: "cycle-77", role: "manager2", reviewee: "rated.person@x.test" };
const row = "cycle-77:manager2:rated.person@x.test";
const info = af.ballotInfo(c.cycleId, c.reviewee, c.role);
const prepared = new Uint8Array(32 + info.length + 32).fill(7); prepared.set(info, 32);
const keys = af.idbKeys(idb), vault = af.makeVault(keys);
// what an earlier version left: plain names, the prepared message as it was
s.setItem(af.ballotKey(c), JSON.stringify({ gen: "0", prepared: af.b64(prepared), blinded: "AA==", inv: "AA==" }));
s.setItem(af.draftKey(c), JSON.stringify({ form: "F1", until: later, ...(await vault.seal("RH1", `${af.draftKey(c)}\nF1`, fields)) }));
let meta = { "cycle-77": later };
const el = (attrs) => ({ hidden: true, getAttribute: (n) => attrs[n] ?? null, setAttribute() {}, classList: { toggle() {} } });
globalThis.window = { localStorage: s, indexedDB: idb, crypto, btoa, atob, addEventListener() {}, location: { pathname: "/app/" } };
globalThis.localStorage = s;
let dropped = [];
globalThis.document = { readyState: "complete", addEventListener() {}, getElementById: () => null,
  documentElement: { lang: "uk", setAttribute() {}, getAttribute: () => null },
  querySelector: (q) => q === 'meta[name="sv-open"]' ? el({ "data-rh": "RH1", "data-kept-open": JSON.stringify(meta) }) : null,
  querySelectorAll: (q) => q === "[data-draft-drop]" ? dropped : [] };
const source = readFileSync(root + "/src/veilback/web/static/js/shell.js", "utf8");
const visit = async () => { new Function(source)(); await window.svSealed; await new Promise((ok) => setTimeout(ok, 50)); };
await visit();
const names = [await af.storedName(keys, af.ballotKey(c)), await af.storedName(keys, af.draftKey(c))];
assert.deepEqual([...s.m.keys()].sort(), [...names].sort()); // the same names from both scripts
assert.equal(await window.svName(af.ballotKey(c)), names[0]);
for (const [name, value] of s.m) {
  for (const plain of ["cycle-77", "manager2", "rated.person"]) assert.ok(!name.includes(plain) && !value.includes(plain), name);
  assert.match(name, /^sv-(ballot|draft):RH1:[0-9a-f]{16}\.[0-9a-f]{32}$/);
  assert.ok(!value.includes(af.b64(info).slice(0, 16)));
}
const nameKey = idb.stores.get("keys").get("name:RH1");
assert.ok(nameKey.extractable === false && nameKey.algorithm.name === "HMAC");
assert.deepEqual(af.preparedOf(c, JSON.parse(s.getItem(names[0]))), prepared); // the same ballot
assert.deepEqual(af.packPrepared(prepared, info), { pre: JSON.parse(s.getItem(names[0])).pre });
// the form page reads and clears them under the stored names
const io = { storage: s, vault, keys };
const tags = await af.useStoredNames(c, io, [row], ["cycle-77"]);
assert.deepEqual(await af.loadDraft({ ...c, form: "F1" }, io), fields);
s.setItem("sv-code:RH1:cycle-77", "code");
af.wipeStale(s, "RH1", [row], [], tags);
assert.equal(s.length, 3); // open row: all stay
const kept = [...s.m];
assert.equal(await af.loadDraft({ ...c, form: "F2" }, io), null); // the questions changed
assert.equal(s.getItem(names[1]), null);
const restore = () => { s.m.clear(); for (const [k, v] of kept) s.m.set(k, v); };
restore(); await af.drafter({ ...c, form: "F1" }, io).remove();
assert.equal(s.getItem(names[1]), null);
restore(); af.wipeStale(s, "RH1", [], [], tags); // closed, or sent without a copy
assert.equal(s.length, 0);
// without the names key nothing is judged stale except by its deadline
restore(); af.wipeStale(s, "RH1", [row], [], af.PLAIN_NAMES);
assert.equal(s.length, 3);
// a moved deadline reaches a stored name, from the form page and from any signed-in page
restore();
const sooner = "2998-01-01T00:00:00+00:00";
af.moveDeadlines(s, "RH1", { "cycle-77": sooner }, tags);
assert.equal(JSON.parse(s.getItem(names[1])).until, sooner);
await visit();
assert.equal(JSON.parse(s.getItem(names[1])).until, later);
meta = { "cycle-77": "2000-01-01T00:00:00+00:00" }; await visit(); // past the deadline
assert.equal(s.getItem(names[1]), null);
restore(); meta = {}; await visit(); // the cycle is not open any more (the pending ballot entry has no copy: F6 is the form's)
assert.equal(s.getItem(names[1]), null);
// declined or sent: the list page drops the draft under its stored name
restore(); meta = { "cycle-77": later }; dropped = [el({ "data-draft-drop": af.draftKey(c) })]; await visit();
assert.equal(s.getItem(names[1]), null);
"""


def run(tmp_path, script):
    path = tmp_path / "draft.mjs"
    path.write_text(script, encoding="utf-8")
    r = subprocess.run(["node", str(path)], input=json.dumps({"root": ROOT.as_posix()}), text=True, encoding="utf-8",
                       capture_output=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]


@node
def test_the_draft_is_encrypted_bound_to_person_row_and_form_and_deleted(tmp_path):
    run(tmp_path, DRAFT)


@node
def test_a_send_deletes_the_draft_and_the_kept_copy_is_encrypted(tmp_path):
    run(tmp_path, SENT)


@node
def test_every_page_drops_stale_drafts(tmp_path):
    run(tmp_path, SHELL)


@node
def test_stored_names_say_nothing_about_the_row_and_both_scripts_agree(tmp_path):
    run(tmp_path, NAMES)


def test_the_staff_form_offers_a_draft(client):
    html = client.get(form_url()).text
    assert 'data-draft="1"' in html and 'id="af-draft" role="status" aria-live="polite"' in html
    assert 'id="af-draft-delete"' in html


def test_a_sent_or_declined_row_in_the_list_drops_its_draft(setting, monkeypatch):
    rows = [{"cycle_id": "c1", "cycle_name": "C", "closes_at": None, "reviewee": name, "role": "peer", "done": done,
             "declined": declined, "reviewee_name": name}
            for name, done, declined in (("open@x.test", False, False), ("sent@x.test", True, False), ("no@x.test", False, True))]
    monkeypatch.setattr(answer_form, "list_reviews", lambda conn, email: rows)
    app = create_app(SETTINGS, connect=contextlib.nullcontext, repo=FakeRepo(), msal_app=(msal := FakeMsal()))
    c = TestClient(app, base_url="https://surveys.test", follow_redirects=False)
    sign_in(c, msal)
    page = c.get("/app/reviews").text
    drops = [part.split('"')[0] for part in page.split('data-draft-drop="')[1:]]
    assert [d.split(":", 2)[2] for d in drops] == ["c1:peer:sent@x.test", "c1:peer:no@x.test"]


def test_a_choice_is_saved_at_once_and_does_not_wait_for_the_typing_pause():
    """A person who picks a score and leaves the page right away keeps it."""
    js = (answer_form.STATIC / "js" / "answer_form.js").read_text(encoding="utf-8")
    assert 'form.addEventListener("change", autosave)' in js and 'form.addEventListener("input", later)' in js
