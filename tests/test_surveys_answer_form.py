"""Unit tests (TestClient, fake queries) of the answer-form screen: RULES F1-F8, W5, R4. The form's flow (F2 code,
F6 state, L1 wipe) runs under node on the real JS; the SQL on the Postgres tier."""
import base64
import contextlib
import dataclasses
import hashlib
import json
import pathlib
import re
import shutil
import subprocess
import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from veilback.web.relay import _FIELDS
from veilback.web import repo_cycles
from veilback.web.screens import answer_form
from veilback.web.screens.cycle_setup import MAX_QUESTIONS
from veilback.web.web import create_app
from veilback.core.answer_schema import PAD_BUCKETS, parse_answer, target_commit
from veilback.core.blind_ballot import keyset_code
from test_surveys_ballot import safe_jwk
from test_surveys_web_shell import CYCLE, SETTINGS, FakeMsal, FakeRepo, sign_in

ROOT = pathlib.Path(__file__).resolve().parents[1]
STATIC = ROOT / "src/veilback/web/static"
MANIFEST = json.loads((STATIC / "vendor" / "MANIFEST.json").read_text(encoding="utf-8"))
GOLDEN = json.loads((ROOT / "tests/fixtures/surveys_answer_form_golden.json").read_text(encoding="utf-8"))


def review(manager_report_view="summary", hr_sees_comments=False, reviewee="bob@x.test", role="peer", free_text=True):
    return {"cycle_id": CYCLE, "cycle_name": "Cycle One", "reviewee": reviewee, "role": role, "done": False,
            "reviewee_name": "Bob B", "manager_report_view": manager_report_view, "hr_sees_comments": hr_sees_comments,
            "free_text": free_text, "cycle_status": "launched", "closes_at": None, "real_run": False}


@pytest.fixture
def setting(monkeypatch):
    """The cycle's locked settings; the fake queries answer only for ann's own assignment."""
    state = {"review": review(), "asked": [], "asked_roles": []}

    def get_review(conn, email, cycle_id, reviewee, role):
        state["asked"].append(email)
        r = state["review"]
        return r if (email, str(cycle_id), reviewee, role) == ("ann@x.test", CYCLE, r["reviewee"], r["role"]) else None

    monkeypatch.setattr(answer_form, "get_review", get_review)
    monkeypatch.setattr(answer_form, "list_reviews", lambda conn, email: [
        {**review(), "reviewee_name": "Bob B"}] if email == "ann@x.test" else [])
    monkeypatch.setattr(answer_form, "list_assignments", lambda conn, email: [
        {"cycle_id": CYCLE, "reviewee": "bob@x.test", "role": "peer"}] if email == "ann@x.test" else [])
    monkeypatch.setattr(answer_form, "get_questions", lambda conn, cid, role: state["asked_roles"].append(role) or [
        {"question_id": "q1", "text": "Ясна комунікація", "has_comment": True},
        {"question_id": "q2", "text": "Якість роботи", "has_comment": False}])
    monkeypatch.setattr(answer_form, "get_hpke_key", lambda conn, cid, email: {
        "hpke_public_key": b"\x01" * 32, "hpke_fingerprint": "aaaa bbbb cccc dddd"})
    return state


@pytest.fixture
def client(setting):
    app = create_app(dataclasses.replace(SETTINGS, share_links=True), connect=contextlib.nullcontext, repo=FakeRepo(),
                     msal_app=(msal := FakeMsal()))
    c = TestClient(app, base_url="https://surveys.test", follow_redirects=False)
    sign_in(c, msal)
    c.msal = msal
    return c


def form_url():
    """N4: the form URL holds an opaque handle (needs the secret that create_app set), never the reviewee."""
    return f"/app/reviews/a/{answer_form.assignment_handle(CYCLE, 'peer', 'bob@x.test')}"


def test_link_code_cycles_follow_test_mode_and_the_dev_flag():  # rule: F2 (K10.1: dev flag = every name)
    names = {"1": "TEST round", "2": "Real"}
    pick = answer_form.link_code_cycle_ids
    assert pick(["1", "2"], names, test_mode=True) == ["1", "2"]
    assert pick(["1", "2"], names, dev_launch=True) == ["1", "2"]
    assert pick(["1", "2"], names) == []


def test_pages_render_and_list_only_own(client, setting):  # rule: F4
    page = client.get("/app/reviews").text
    assert "Bob B" in page and form_url() in page and "bob@x.test" not in re.findall(r'href="([^"]+)"', page)[-1]
    assert client.get("/app/reviews/submitted").status_code == 200
    sign_in(client, client.msal, "bob@x.test")
    assert "Bob B" not in client.get("/app/reviews").text
    assert client.get(form_url()).status_code == 404  # bob has no such assignment: not his to fill


def test_form_needs_sign_in(setting):  # rule: W3
    anon = TestClient(create_app(SETTINGS, connect=contextlib.nullcontext, repo=FakeRepo(), msal_app=FakeMsal()),
                      base_url="https://surveys.test")
    assert anon.get(form_url()).status_code == 401


def test_csp_has_no_unsafe_inline_and_pins_the_import_map(client):  # rule: F3 W5
    r = client.get(form_url())
    csp = r.headers["content-security-policy"]
    assert "unsafe-inline" not in csp and "unsafe-eval" not in csp
    inline = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", r.text, re.S)
    assert len(inline) == 1 and 'type="importmap"' in r.text  # the import map is the only inline script
    digest = base64.b64encode(hashlib.sha256(inline[0].encode()).digest()).decode()
    assert f"'sha256-{digest}'" in csp
    other = client.get("/app/reviews").headers["content-security-policy"]
    assert "sha256-" not in other  # the hash is for the form page only


def test_script_integrity_matches_manifest_and_files(client):  # rule: F3 W5
    html = client.get(form_url()).text
    assert 'data-ns="veilback"' in html  # the deployment's namespace, handed to the crypto JS
    tags = re.findall(r"<script[^>]*\bsrc=[^>]*>", html)
    assert tags and all("integrity=" in t for t in tags)
    form_js = STATIC / "js" / "answer_form.js"
    want = "sha384-" + base64.b64encode(hashlib.sha384(form_js.read_bytes()).digest()).decode()
    assert f'integrity="{want}"' in next(t for t in tags if "/js/answer_form.js" in t)
    imap = json.loads(re.search(r'<script type="importmap">(.*?)</script>', html, re.S).group(1))
    manifest = {f"/app/static/vendor/{lib['dir']}/{f['path']}": f["sri_sha384"]
                for lib in MANIFEST["libs"] for f in lib["files"] if f["path"].endswith(".js")}
    assert {k: v for k, v in imap["integrity"].items() if "/vendor/" in k} == manifest
    assert imap["imports"]["@hpke/common"].endswith("hpke-common-1.13.0/esm/mod.js")
    for lib in MANIFEST["libs"]:  # the vendored files we serve are the ones the manifest hashes
        f = lib["files"][1]
        data = (STATIC / "vendor" / lib["dir"] / f["path"]).read_bytes()
        assert "sha384-" + base64.b64encode(hashlib.sha384(data).digest()).decode() == f["sri_sha384"]


def test_static_files_served_with_correct_mime(client):  # rule: F3
    js = client.get("/app/static/js/answer_form.js")
    assert js.status_code == 200 and js.headers["content-type"].startswith("text/javascript")
    assert client.get("/app/static/vendor/hpke-core-1.10.1/esm/mod.js").headers["content-type"].startswith("text/javascript")
    assert client.get("/app/static/css/answer_form.css").headers["content-type"].startswith("text/css")
    assert hashlib.sha384(js.content).digest() == hashlib.sha384((STATIC / "js/answer_form.js").read_bytes()).digest()


def test_form_shows_questions_f3_message_and_fingerprint_area(client):  # rule: F2 F3
    html = client.get(form_url()).text
    assert "Ясна комунікація" in html and 'data-q="q2"' in html
    assert 'id="af-fp-list"' in html and "Надіслати анонімно" in html  # F2: fingerprints shown by the form
    assert 'id="af-unsupported"' in html and "Оновіть браузер" in html  # F3: shown by the JS when X25519 is missing
    assert "fetch(" not in html and "onclick" not in html
    # result line + collapsed details; the paste box is only a fallback with one short line
    assert 'id="af-secure"' in html and "✓ Відповідь надсилається зашифрованою" in html and "ключі збігаються з оголошеним кодом" in html
    assert re.search(r'<details[^>]*id="af-fp".*id="af-code-done".*Змінити код', html, re.S)
    assert "Перевірка захисту" in html
    ask = re.search(r'<div [^>]*id="af-ask".*?</label>', html, re.S).group(0)  # real mode: the key holders publish the code
    assert 'data-code-link="0"' in html  # a real cycle never takes a code from this page's own address
    assert "посилання з повідомлення для всіх працівників" in ask and "Вставте код перевірки з листа" not in ask


def test_missing_code_text_names_the_place_in_real_mode_and_stays_as_it_was_on_dev(setting):  # rule: F2
    def ask(**settings):
        app = create_app(dataclasses.replace(SETTINGS, **settings), connect=contextlib.nullcontext, repo=FakeRepo(), msal_app=(msal := FakeMsal()))
        c = TestClient(app, base_url="https://surveys.test", follow_redirects=False)
        sign_in(c, msal)
        html = c.get(form_url()).text
        assert f'data-code-link="{int("dev_test_launch" in settings)}"' in html
        return re.search(r'<div [^>]*id="af-ask".*?</label>', html, re.S).group(0)
    assert "(тут: канал &lt;Усі&gt;)" in ask(announce_place="канал <Усі>")
    dev = ask(announce_place="канал", dev_test_launch=True)  # no mail carries the code in test and dev
    assert "Відкрийте форму кнопкою «Заповнити»" in dev and "з листа" not in dev


@pytest.mark.parametrize("view,hr,mgr_text,hr_text", [
    ("full", True, "повну версію звіту", "звіти разом із коментарями"),
    ("summary", False, "скорочену версію звіту", "звіти без коментарів"),
])
def test_r4_text_comes_from_the_cycles_locked_settings(client, setting, view, hr, mgr_text, hr_text):  # rule: F5
    setting["review"] = review(view, hr)
    page = client.get(form_url()).text
    note = re.search(r'<div [^>]*id="af-r4".*?</div>', page, re.S).group(0)
    assert mgr_text in note and hr_text in note
    assert "коли відповідей щонайменше 3" in page and 'href="/app/trust"' in note  # F5: a group below k = 3 stays hidden


@pytest.mark.parametrize("level,sentence,hr_text", [
    ("view", "бачитимуть оцінки без коментарів", "звіти без коментарів"),
    ("share", "показати звіт іншій людині", "звіти разом із коментарями"),
    ("full", "Звіт можна завантажити", "звіти разом із коментарями"),
])
def test_form_states_the_report_access_level_and_view_narrows_the_r4_line(client, setting, level, sentence, hr_text):
    setting["review"] = {**review("full", True), "report_access_level": level}
    html = client.get(form_url()).text
    assert sentence in re.search(r'<div [^>]*id="af-level">.*?</div>', html, re.S).group(0)
    assert hr_text in re.search(r'<div [^>]*id="af-r4".*?</div>', html, re.S).group(0)


def test_hpke_key_endpoint_is_for_participants_only(client, monkeypatch):  # rule: F1
    body = client.get(f"/app/reviews/{CYCLE}/hpke-key").json()
    assert base64.b64decode(body["public_key"]) == b"\x01" * 32 and body["fingerprint"] == "aaaa bbbb cccc dddd"
    monkeypatch.setattr(answer_form, "get_hpke_key", lambda *a: None)
    assert client.get(f"/app/reviews/{CYCLE}/hpke-key").status_code == 403
    assert client.get(f"/app/reviews/{uuid.uuid4()}/hpke-key").status_code == 403


def test_answer_golden_is_accepted_by_the_python_schema_and_relay_fields_match():  # rule: F4
    commit = target_commit(GOLDEN["cycle_id"], GOLDEN["reviewee"], GOLDEN["role"], base64.b64decode(GOLDEN["salt"]))
    got = parse_answer(GOLDEN["plaintext"].encode(), questions=GOLDEN["questions"], cycle_id=GOLDEN["cycle_id"], commit=commit)
    assert [(a.question_id, a.score) for a in got.answers] == [("q1", 4), ("q2", 5), ("q3", 1)]
    assert set(GOLDEN["relay_fields"]) == _FIELDS


def test_form_js_obeys_the_csp_and_imports_only_vendored_files():  # rule: F3 W5
    js = (STATIC / "js" / "answer_form.js").read_text(encoding="utf-8")
    imports = re.findall(r'^import .*? from "([^"]+)"', js, re.M)
    assert imports and all(i.startswith("../vendor/") for i in imports)
    assert "eval(" not in js and "innerHTML" not in js and "Function(" not in js


def test_form_page_carries_reviewer_hash_open_rows_and_a_blank_option(client):  # rules: F6, F7
    html = client.get(form_url()).text
    assert f'data-rh="{answer_form.reviewer_hash("ann@x.test")}"' in html
    assert answer_form.reviewer_hash("ANN@x.test ") == answer_form.reviewer_hash("ann@x.test")
    assert json.loads(re.search(r"data-open='([^']*)'", html).group(1)) == [f"{CYCLE}:peer:bob@x.test"]
    assert html.count('value=""') == 2 and "Не можу оцінити" in html  # F7: one "can't judge" per question


def test_closed_cycle_says_it_can_no_longer_be_sent_and_launched_shows_close_time(client, setting):  # rule: F8
    setting["review"] = {**review(), "closes_at": datetime(2026, 12, 20, 16, 0, tzinfo=timezone.utc)}
    html = client.get(form_url()).text
    assert "20.12.2026 18:00" in html and 'id="af-closed"' not in html
    setting["review"] = {**review(), "cycle_status": "closed"}
    html = client.get(form_url()).text
    assert 'id="af-closed"' in html and "більше не можна надіслати" in html
    assert re.search(r'<button id="af-send"[^>]* disabled', html)


NODE_FLOW = r"""
import { readFileSync } from "node:fs";
import { register } from "node:module";
import { pathToFileURL } from "node:url";
import assert from "node:assert/strict";
const input = JSON.parse(readFileSync(0, "utf8")), root = input.root;
const at = (p) => pathToFileURL(root + "/src/veilback/web/static/" + p).href;
register("data:text/javascript," + encodeURIComponent(`export async function resolve(s, c, n) { return s === "@hpke/common" ? { url: ${JSON.stringify(at("vendor/hpke-common-1.13.0/esm/mod.js"))}, shortCircuit: true } : n(s, c); }`));
const af = await import(at("js/answer_form.js"));
const brsa = await import(at("vendor/blindrsa-ts-0.4.6/lib/src/index.js"));
const roles = ["self", "manager", "peer", "report"];
const alg = { name: "RSA-PSS", hash: "SHA-384" };
const priv = await crypto.subtle.importKey("jwk", input.jwk, alg, true, ["sign"]); // the fixed safe-prime key
const pub = await crypto.subtle.importKey("jwk", { kty: "RSA", alg: "PS384", n: input.jwk.n, e: input.jwk.e }, alg, true, ["verify"]);
const spki = new Uint8Array(await crypto.subtle.exportKey("spki", pub));
const hpke = crypto.getRandomValues(new Uint8Array(32));
const show = async (b) => af.displayFingerprint(await af.sha256hex(b));
const code = await af.keysetCode(Object.fromEntries(roles.map((r) => [r, spki])), hpke);
const rsa = brsa.RSAPBSSA.SHA384.PSS.Randomized();
const cfg = { ns: input.ns || "veilback", cycleId: "c1", reviewee: "bob@x.test", role: "peer", rh: "RH1", gen: "0", keysUrl: "k", hpkeUrl: "h", issueUrl: "i", doneUrl: "d" };
const KEY = af.ballotKey(cfg);
const items = [{ q: "q1", score: null, comment: "" }, { q: "q2", score: 4, comment: "x" }];
function world({ submit = "ok", issue = "ok" } = {}) {
  const store = new Map(), log = { issued: 0, bodies: 0, locks: [], atDone: null };
  const io = {
    storage: { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, v), removeItem: (k) => store.delete(k),
      get length() { return store.size; }, key: (i) => [...store.keys()][i] },
    withLock: (n, fn) => { log.locks.push(n); return fn(); },
    getJson: async (u) => u === "k" ? { keys: await Promise.all(roles.map(async (r) => ({ role: r, public_key: af.b64(spki), fingerprint: await show(spki) }))) }
      : { public_key: af.b64(hpke), fingerprint: await show(hpke) },
    postIssue: async (_u, p) => { log.issued++; log.issuedBody = p; if (issue === "409") throw new af.FlowError("already-issued"); return af.b64(await rsa.blindSign(priv, af.unb64(p.blinded), af.ballotInfo(cfg.cycleId, cfg.reviewee, cfg.role))); },
    postSubmit: async (body) => { log.bodies++; log.body = JSON.parse(body); if (submit === "400") throw new af.FlowError("not-accepted"); if (submit === "5xx" && log.bodies === 1) throw new af.FlowError("server"); },
    postDone: async () => { log.atDone = JSON.parse(store.get(KEY)); },
  };
  return { io, log, store };
}
const code_ = (w, v) => w.store.set(af.codeKey(cfg), v);
const rejects = (p, c) => assert.rejects(p, (e) => e.code === c);

assert.ok(KEY.includes("RH1")); // F6: storage key names the reviewer
let w = world(); // F2: the code comes from outside; none / wrong -> nothing is blinded or issued
await rejects(af.runSubmit(cfg, items, w.io), "need-code");
code_(w, "00".repeat(32));
await rejects(af.runSubmit(cfg, items, w.io), "keys-mismatch");
assert.equal(w.log.issued, 0);
code_(w, code.toUpperCase().match(/.{8}/g).join(" ")); // right code, any case and spacing
await af.runSubmit(cfg, items, w.io);
assert.deepEqual(w.log.atDone, { sent: true }); // L1: only `sent` is left when "done" is called
assert.ok(!w.store.has(KEY) && w.log.locks.every((n) => n === KEY)); // F6: one send per row (Web Lock)
w = world({ submit: "400" }); code_(w, code); // F6: "not accepted" is final until discarded
await rejects(af.runSubmit(cfg, items, w.io), "not-accepted");
assert.deepEqual(JSON.parse(w.store.get(KEY)), { failed: true });
assert.equal(af.earlierTry(w.io.storage, cfg), "failed");
await rejects(af.runSubmit(cfg, items, w.io), "not-accepted");
assert.deepEqual([w.log.issued, w.log.bodies], [1, 1]);
af.discardAttempt(w.io.storage, cfg);
assert.ok(!w.store.has(KEY));
w = world(); code_(w, code); // F6: a re-issued ballot (new generation) never reuses the old signature
w.store.set(KEY, JSON.stringify({ gen: "0", prepared: "AA==", blinded: "AA==", inv: "AA==", sig: "AA==" }));
await af.runSubmit({ ...cfg, gen: "1" }, items, w.io);
assert.equal(w.log.issued, 1);
w = world({ submit: "5xx" }); code_(w, code); // P5: a failed send leaves no ciphertext; the retry re-encrypts, same ballot + salt
await rejects(af.runSubmit(cfg, items, w.io), "server");
const kept = JSON.parse(w.store.get(KEY)), first = w.log.body;
assert.equal(af.earlierTry(w.io.storage, cfg), "refill"); // a reload: no answer is kept, so the fields must stay open
assert.ok(!("ciphertext" in kept) && kept.sig && kept.salt && !w.store.get(KEY).includes(first.ciphertext));
await af.runSubmit(cfg, items, w.io);
assert.deepEqual([w.log.issued, w.log.bodies], [1, 2]);
assert.ok(w.log.body.salt === first.salt && w.log.body.signature === first.signature && w.log.body.ciphertext !== first.ciphertext);
assert.equal(af.earlierTry(w.io.storage, cfg), null); // finished: nothing is left
w.store.set(KEY, JSON.stringify({ sent: true })); assert.equal(af.earlierTry(w.io.storage, cfg), "sent");
w = world({ issue: "409" }); code_(w, code); // B8: another blinded message was issued: our state is stale
await rejects(af.runSubmit(cfg, items, w.io), "already-issued");
assert.ok(!w.store.has(KEY));
w = world(); // F6: page load keeps this reviewer's open rows only
for (const k of [KEY, "sv-ballot:RH1:c1:peer:old@x", "sv-ballot:RH2:c1:peer:bob@x.test", "sv-code:RH1:c1", "sv-code:RH1:c9"]) w.store.set(k, "{}");
af.wipeStale(w.io.storage, "RH1", ["c1:peer:bob@x.test"]);
assert.deepEqual([...w.store.keys()].sort(), [KEY, "sv-ballot:RH2:c1:peer:bob@x.test", "sv-code:RH1:c1"].sort());
assert.equal(af.codeInputError(code.toUpperCase().match(/.{8}/g).join(" "), code), null); // code box: match, any case/spacing
assert.equal(af.codeInputError("00".repeat(32), code), "keys-mismatch");
assert.equal(af.codeInputError("abc", code), "code-format");
const hist = () => ({ calls: [], replaceState(...a) { this.calls.push(a); } }); // the code arrives in #k=
let h = hist();
const frag = af.takeFragmentCode({ hash: "#k=" + code.toUpperCase(), pathname: "/app/reviews/c1/peer/b", search: "?x=1" }, h);
assert.equal(frag, code); // read, normalised
assert.deepEqual(h.calls, [[null, "", "/app/reviews/c1/peer/b?x=1"]]); // and gone from the address bar
h = hist();
assert.equal(af.takeFragmentCode({ hash: "", pathname: "/p", search: "" }, h), null); assert.equal(h.calls.length, 0);
assert.equal(af.takeFragmentCode({ hash: "#k=abc", pathname: "/p", search: "" }, h), ""); // present but not a code
assert.equal(af.ownLinkCode({ codeLink: "1" }, code), code); // test / dev links
for (const d of [{ codeLink: "0" }, {}]) assert.equal(af.ownLinkCode(d, code), null); // a real cycle: ignored, the form asks
w = world();
af.adoptFragmentCode(cfg, w.io, code, code);
assert.equal(w.store.get(af.codeKey(cfg)), code); // stored exactly like a pasted code ...
await af.runSubmit(cfg, items, w.io); // ... so the submit check passes with no paste
w = world();
assert.throws(() => af.adoptFragmentCode(cfg, w.io, "00".repeat(32), code), (e) => e.code === "keys-mismatch");
assert.throws(() => af.adoptFragmentCode(cfg, w.io, "", code), (e) => e.code === "keys-mismatch");
assert.ok(!w.store.has(af.codeKey(cfg))); // a wrong fragment code is never stored
w = world(); code_(w, code); // salt goes to the relay, the issue body carries the target, nothing else does
await af.runSubmit({ ...cfg, gen: "1" }, items, w.io);
assert.deepEqual(Object.keys(w.log.issuedBody).sort(), ["blinded", "reviewee", "role"]);
assert.equal(af.unb64(w.log.body.salt).length, 32);
const padded = af.padBytes(new TextEncoder().encode("x".repeat(2049)));
assert.equal(padded.length, 4096); assert.equal(padded[4095], 0x20);
assert.equal(af.padBytes(new Uint8Array(47105)).length, 47105); // above the top bucket: as is
const salt = af.b64(new Uint8Array(32).fill(7));
console.log(JSON.stringify({ code, spki: af.b64(spki), hpke: af.b64(hpke), salt, buckets: af.PAD_BUCKETS,
  blank: af.buildAnswer("bob@x.test", "peer", items, salt, 0), golden: af.buildAnswer(input.golden.reviewee, input.golden.role, input.golden.items, input.golden.salt, 0) }));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_form_flow_under_node(tmp_path):  # rules: F1, F2, F6, F7, L1, B8
    script = tmp_path / "flow.mjs"
    script.write_text(NODE_FLOW, encoding="utf-8")
    r = subprocess.run(["node", str(script)], input=json.dumps({"root": ROOT.as_posix(), "jwk": safe_jwk(), "golden": GOLDEN}), text=True,
                       capture_output=True, timeout=120)
    assert r.returncode == 0, r.stderr[-800:]
    out = json.loads(r.stdout.strip().splitlines()[-1])
    der = base64.b64decode(out["spki"])
    assert out["code"] == keyset_code({role: der for role in ("self", "manager", "peer", "report")},
                                      base64.b64decode(out["hpke"]))  # the announcement code: JS == Python
    commit = target_commit("c1", "bob@x.test", "peer", bytes([7] * 32))
    blank = parse_answer(out["blank"].encode(), questions=["q1", "q2"], cycle_id="c1", commit=commit)
    assert [a.score for a in blank.answers] == [None, 4]  # F7: a blank answer is accepted by the schema (A5)
    assert out["golden"] == GOLDEN["plaintext"]  # F4: the JS builder and the Python golden agree byte for byte
    assert tuple(out["buckets"]) == PAD_BUCKETS  # H5: JS and Python buckets are the same


FP_NODE = r"""
import { readFileSync } from "node:fs";
import { register } from "node:module";
import { pathToFileURL } from "node:url";
const i = JSON.parse(readFileSync(0, "utf8"));
const at = (p) => pathToFileURL(i.root + "/src/veilback/web/static/" + p).href;
register("data:text/javascript," + encodeURIComponent(`export async function resolve(s, c, n) { return s === "@hpke/common" ? { url: ${JSON.stringify(at("vendor/hpke-common-1.13.0/esm/mod.js"))}, shortCircuit: true } : n(s, c); }`));
const af = await import(at("js/answer_form.js"));
const pub = Uint8Array.from(Buffer.from(i.pub, "base64"));
console.log(JSON.stringify(await Promise.all(i.fps.map((f) => af.keyMatchesFingerprint(pub, f)))));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_launched_cycle_fingerprint_passes_the_browser_check(tmp_path):  # rules: F1; click-fix 1 (keys-mismatch)
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    from veilback.core import shamir
    secret = bytes(range(32))
    pub = X25519PrivateKey.from_private_bytes(secret).public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    stored = shamir.public_key_fingerprint(secret)  # what the real launch path stores in cycle_key
    assert len(stored) == 64
    script = tmp_path / "fp.mjs"
    script.write_text(FP_NODE, encoding="utf-8")
    fps = [stored, shamir.display_fingerprint(stored), "0" * 64]
    r = subprocess.run(["node", str(script)], input=json.dumps({"root": ROOT.as_posix(), "pub": base64.b64encode(pub).decode(), "fps": fps}),
                       text=True, capture_output=True, timeout=60)
    assert r.returncode == 0, r.stderr[-800:]
    assert json.loads(r.stdout) == [True, True, False]


@pytest.mark.parametrize("dev,name,real_run,want", [
    (True, "TEST dev", False, "1"), (True, "Cycle One", False, "1"), (False, "TEST dev", False, "0"), (False, "Cycle One", False, "0"),
    (False, "Cycle One", True, "1"), (True, "Cycle One", True, "0")])
def test_form_keeps_a_receipt_on_dev_for_every_cycle_name(setting, dev, name, real_run, want):  # rule: T7
    """T7: with the dev flag the form stores a receipt at submit time whatever the cycle is named; in real mode only for a
    cycle launched as real."""
    import dataclasses
    setting["review"] = {**review(), "cycle_name": name, "real_run": real_run}
    app = create_app(dataclasses.replace(SETTINGS, dev_test_launch=dev), connect=contextlib.nullcontext,
                     repo=FakeRepo(), msal_app=(msal := FakeMsal()))
    c = TestClient(app, base_url="https://surveys.test", follow_redirects=False)
    sign_in(c, msal)
    assert f'data-receipt="{want}"' in c.get(form_url()).text


@pytest.mark.parametrize("free_text", [True, False])
def test_comment_fields_only_when_the_cycle_has_free_text(client, setting, free_text):  # product rule: free text opt-in
    setting["review"] = review(free_text=free_text)
    html = client.get(form_url()).text
    assert ('id="c-q1"' in html) is free_text and 'id="c-q2"' not in html  # q2 has no comment flag either way


def test_the_form_asks_for_the_questions_of_the_assignments_role(client, setting, monkeypatch):  # rule: C2
    assert client.get(form_url()).status_code == 200
    assert setting["asked_roles"] == ["peer"]


def test_get_questions_passes_the_role_to_the_repo(monkeypatch):  # rule: C2
    seen = []
    monkeypatch.setattr(repo_cycles, "get_questions", lambda *a: seen.append(a) or ["rows"], raising=False)
    assert answer_form.get_questions("conn", "cid", "report") == ["rows"] and seen == [("conn", "cid", "report")]


SIZE_NODE = r"""
import { readFileSync } from "node:fs";
import { register } from "node:module";
import { pathToFileURL } from "node:url";
const i = JSON.parse(readFileSync(0, "utf8"));
const at = (p) => pathToFileURL(i.root + "/src/veilback/web/static/" + p).href;
register("data:text/javascript," + encodeURIComponent(`export async function resolve(s, c, n) { return s === "@hpke/common" ? { url: ${JSON.stringify(at("vendor/hpke-common-1.13.0/esm/mod.js"))}, shortCircuit: true } : n(s, c); }`));
const af = await import(at("js/answer_form.js"));
const enc = new TextEncoder(), salt = af.b64(new Uint8Array(32));
const padded = new Set();
let longest = 0;
for (const role of ["self", "manager", "peer", "report"]) {
  // a subset's length depends only on which ids it holds: every prefix and every suffix covers the shortest and longest
  for (let n = 0; n <= i.max; n++) {
    for (const from of [1, i.max - n + 1]) {
      const items = Array.from({ length: n }, (_, k) => ({ q: "q" + (from + k), score: null, comment: "" }));
      const raw = enc.encode(af.buildAnswer(i.reviewee, role, items, salt, 9));
      longest = Math.max(longest, raw.length);
      padded.add(af.padBytes(raw).length);
    }
  }
}
console.log(JSON.stringify({ padded: [...padded], longest }));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_padded_length_does_not_reveal_the_role_at_the_maximum_form(tmp_path):  # rule: H5 (role question sets)
    """The browser's own builder: any question subset, comment boxes left empty, a 320-character address -> one bucket.
    Typed comments still move the bucket (accepted residual: a role with more comment questions can be longer)."""
    script = tmp_path / "size.mjs"
    script.write_text(SIZE_NODE, encoding="utf-8")
    reviewee = "a" * 313 + "@x.test"
    r = subprocess.run(["node", str(script)], text=True, capture_output=True, timeout=120,
                       input=json.dumps({"root": ROOT.as_posix(), "max": MAX_QUESTIONS, "reviewee": reviewee}))
    assert r.returncode == 0, r.stderr[-800:]
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert len(reviewee) == 320 and out["padded"] == [2048], out


@pytest.mark.parametrize("free_text, ai, real_run, shown", [
    (True, True, False, {"af-ai"}), (True, False, False, set()), (False, True, False, set()),
    (True, False, True, {"af-comments-unread"})])
def test_the_form_says_where_the_comments_go(client, setting, free_text, ai, real_run, shown):
    setting["review"] = {**review(free_text=free_text), "ai_paraphrase": ai, "real_run": real_run}
    html = client.get(form_url()).text
    assert {i for i in ("af-ai", "af-comments-unread") if f'id="{i}"' in html} == shown


@pytest.mark.parametrize("size, anonymous", [(1, False), (2, False), (3, True)])
def test_a_group_under_three_with_small_groups_sends_by_the_plain_word(client, setting, size, anonymous):
    setting["review"] = {**review(), "small_groups": True, "group_size": size}
    assert ("Надіслати анонімно</button>" in client.get(form_url()).text) == anonymous


def test_a_sent_or_closed_answer_shows_no_empty_scales(client, setting):  # 5.3, 5.4
    assert '<div id="af-fields">' in client.get(form_url()).text
    setting["review"] = {**review(), "done": True}
    html = client.get(form_url()).text
    assert '<div id="af-fields" hidden>' in html
    assert html.index('id="af-sent-top"') < html.index('id="af-form"')
    setting["review"] = {**review(), "cycle_status": "closed"}
    assert '<div id="af-fields" hidden>' in client.get(form_url()).text
