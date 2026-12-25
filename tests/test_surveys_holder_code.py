"""«Код циклу»: the holder page, the announcement, the holders' link in the browser and the launch mail that waits for it. The
link flow runs under node on the real JS; the rest on a real database (VEILBACK_TEST_PG_ADMIN_URL, as in
test_surveys_testkeys.py)."""
import contextlib
import dataclasses
import hashlib
import json
import pathlib
import re
import shutil
import subprocess
import types
import uuid
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from veilback.core import wiring
from veilback.core.blind_ballot import keyset_code
from veilback.jobs import notify_sender
from veilback.web import repo_web
from veilback.web.web import create_app
from older_cycle import older_rules
from test_surveys_real_run import Launch, person
from test_surveys_testkeys import ADMIN_URL, close, conns, db, dbname  # noqa: F401  (fixtures)
from test_surveys_web_shell import SETTINGS, FakeMsal, sign_in

ROOT = pathlib.Path(__file__).resolve().parents[1]
node = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
PRELUDE = r"""
import { readFileSync } from "node:fs";
import { register } from "node:module";
import { pathToFileURL } from "node:url";
import assert from "node:assert/strict";
const input = JSON.parse(readFileSync(0, "utf8"));
const at = (p) => pathToFileURL(input.root + "/src/veilback/web/static/" + p).href;
register("data:text/javascript," + encodeURIComponent(`export async function resolve(s, c, n) { return s === "@hpke/common" ? { url: ${JSON.stringify(at("vendor/hpke-common-1.13.0/esm/mod.js"))}, shortCircuit: true } : n(s, c); }`));
const af = await import(at("js/answer_form.js")), ac = await import(at("js/announce_code.js")), hc = await import(at("js/holder_code.js"));
"""


def run_node(tmp_path, body, **data):
    script = tmp_path / "t.mjs"
    script.write_text(PRELUDE + body, encoding="utf-8")
    r = subprocess.run(["node", str(script)], input=json.dumps({"root": ROOT.as_posix(), **data}), text=True, encoding="utf-8",
                       capture_output=True, timeout=120)
    assert r.returncode == 0, r.stderr[-1500:]
    return r.stdout.strip()


LINK_FLOW = r"""
const C = "0a1b2c3d-0000-4000-8000-00000000000a", D = "0a1b2c3d-0000-4000-8000-00000000000d";
const code = "ab".repeat(32), other = "cd".repeat(32);
const browser = () => { const m = new Map(); return { m, getItem: (k) => m.get(k) ?? null, setItem: (k, v) => m.set(k, String(v)),
  removeItem: (k) => m.delete(k), get length() { return m.size; }, key: (i) => [...m.keys()][i] }; };
// one page load: the state for the note, and what is left in the address bar
const open = (st, hash, path = "/app/") => { let left = path + hash;
  return [ac.capture({ hash, pathname: path, search: "" }, { replaceState: (_s, _t, u) => { left = u; } }, () => st), left]; };
const cfg = (cycleId, rh = "R1") => ({ cycleId, rh });
const settle = (st, keysCode, c = cfg(C), frag = null) => af.settleCode(c, { storage: st }, frag, keysCode);
const stops = (why, fn) => assert.throws(fn, (e) => e.code === why);
const link = (c, k) => new URL(hc.announceLink("https://s.test", c, k)).hash;
assert.equal(hc.announceLink("https://s.test", C, code), `https://s.test/app/reviews#c=${C}&k=${code}`);
assert.equal(ac.announcedKey(C), af.announcedKey(C)); // the format is written in two files

// signed out, then signed in: kept before the redirect, gone from the bar, accepted by the form with no paste
let st = browser();
assert.deepEqual(open(st, link(C, code)), ["kept", "/app/"]);
assert.equal(settle(st, code), true);
assert.equal(st.getItem(af.codeKey(cfg(C))), code);
af.requireCode(cfg(C), { storage: st }, code);
assert.deepEqual(open(st, link(C, code), "/app/reviews"), ["kept", "/app/reviews"]); // the same link again: no change
assert.equal(settle(st, code, cfg(C, "R2")), true); // another person on this browser: one code for all staff

// a conflicting code: after acceptance from a link or a paste; the accepted one is never replaced
for (const first of ["link", "paste"]) {
  st = browser();
  if (first === "link") { open(st, link(C, code)); settle(st, code); } else st.setItem(af.codeKey(cfg(C)), code);
  assert.equal(open(st, link(C, other))[0], "conflict");
  for (const served of [code, other]) stops("code-conflict", () => settle(st, served)); // whichever the served keys fit
  stops("code-conflict", () => af.requireCode(cfg(C), { storage: st }, code)); // and at submit, if the link came later
  assert.equal(st.getItem(af.codeKey(cfg(C))), code);
  open(st, link(C, code)); // the right link again does not clear the conflict by itself
  stops("code-conflict", () => settle(st, code));
}
st = browser(); open(st, link(C, other)); assert.equal(open(st, link(C, code))[0], "conflict"); // before any acceptance
stops("code-conflict", () => settle(st, code));
stops("code-conflict", () => { const s = browser(); s.setItem(af.codeKey(cfg(C)), other); settle(s, code, cfg(C), code); }); // #k= link
af.forgetCode(cfg(C), { storage: st }); // the person's own click, after HR confirmed
assert.equal(settle(st, code), false);
assert.equal(open(st, link(C, code))[0], "kept"); assert.equal(settle(st, code), true);

// a wrong code, and another cycle's code
st = browser(); open(st, link(C, other));
stops("keys-mismatch", () => settle(st, code));
assert.equal(st.getItem(af.codeKey(cfg(C))), null);
st = browser(); open(st, link(D, other));
assert.equal(settle(st, code), false); // cycle D's link says nothing about cycle C
assert.equal(settle(st, other, cfg(D)), true);

// second device: nothing kept, so the form asks; the pasted code is then the accepted one
st = browser();
assert.equal(settle(st, code), false);
stops("need-code", () => af.requireCode(cfg(C), { storage: st }, code));
assert.equal(af.codeInputError(code.toUpperCase().match(/.{4}/g).join(" "), code), null);

// malformed and hostile fragments: out of the address bar, nothing kept
st = browser();
for (const h of [`#c=${C}`, `#c=${C}&k=`, `#c=${C}&k=${code}0`, `#c=${C}&k=${code.slice(1)}`, `#c=${C}&k=${code}&x=1`, `#k=${code}&c=${C}`,
  `#c=${C}&k=${code}&k=${other}`, `#c=${C}&c=${D}&k=${code}`, `#c=${C.toUpperCase()}&k=${code}`, `#c=${C} &k=${code}`, `#c=${C}&k=${code}\n`,
  `#c=__proto__&k=${code}`, `#c=sv-code:R1:${C}&k=${code}`, `#c=<img src=x onerror=alert(1)>&k=${code}`, `#c%3D${C}%26k%3D${code}`, "#c=" + "a".repeat(100000)])
  assert.deepEqual(open(st, h), ["bad", "/app/"], h.slice(0, 80));
assert.deepEqual(open(st, `#k=${code}`), [null, "/app/"]); // no cycle named: dropped
for (const h of ["", "#", "#main", "#back=1"]) assert.deepEqual(open(st, h), [null, "/app/" + h]); // not ours: untouched
assert.equal(st.m.size, 0);
st.setItem(af.announcedKey(C), "tampered"); stops("keys-mismatch", () => settle(st, code)); // junk in storage never passes
assert.equal(ac.capture({ hash: link(C, code), pathname: "/p", search: "" }, { replaceState() {} }, () => { throw new Error("blocked"); }), "blocked");
"""


@node
def test_the_holders_link_from_the_signed_out_page_to_the_form(tmp_path):  # rule: F2
    run_node(tmp_path, LINK_FLOW)


@node
def test_a_submit_with_a_conflicting_code_issues_and_encrypts_nothing(tmp_path):  # rules: F1, F2
    run_node(tmp_path, r"""
const u8 = (b) => new Uint8Array(32).fill(b), item = async (b) => ({ public_key: af.b64(u8(b)), fingerprint: await af.sha256hex(u8(b)) });
const body = { keys: await Promise.all(["self", "manager", "peer", "report"].map(async (role, i) => ({ role, ...await item(i) }))), hpke: await item(9) };
const code = await hc.codeOf(body), m = new Map(), calls = [];
const cfg = { ns: "veilback", cycleId: "c1", reviewee: "b", role: "peer", rh: "R", gen: "0", keysUrl: "k", hpkeUrl: "h" };
const io = { storage: { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => m.set(k, v), removeItem: (k) => m.delete(k) }, withLock: (_n, f) => f(),
  getJson: async (u) => (u === "k" ? body : body.hpke), postIssue: async () => calls.push("issue"), postSubmit: async () => calls.push("submit") };
m.set(af.codeKey(cfg), code); m.set(af.announcedKey("c1"), "cd".repeat(32));
await assert.rejects(af.runSubmit(cfg, [], io), (e) => e.code === "code-conflict");
assert.deepEqual([calls, m.has(af.ballotKey(cfg))], [[], false]);
body.hpke.fingerprint = "00".repeat(32); // a key that does not match its own fingerprint: the holder gets no code to post
await assert.rejects(hc.codeOf(body), (e) => e.code === "keys-mismatch");
""")


# --- the real screens on the real database
DER = {r: ("key-" + r).encode() for r in ("self", "manager", "peer", "report")}


def app_for(web, **settings):
    """A process in real mode (or as `settings` say) on the shared surveys_web connection, with the real queries. Only the account binding is
    faked (it needs the synced person sources): the account id is "oid-<address>"."""
    repo = types.SimpleNamespace(**{**vars(repo_web), "sync_ages": lambda conn: {"directory": 1.0, "grants": 1.0},
                                    "bind_identity": lambda conn, tenant, account, email: repo_web.get_person(conn, email),
                                    "identity_email": lambda conn, tenant, account: account.removeprefix("oid-")})
    msal = FakeMsal()
    app = create_app(dataclasses.replace(SETTINGS, **settings), connect=lambda: contextlib.nullcontext(web), repo=repo, msal_app=msal)
    app.state.fake_msal = msal
    return app


def signed_in(app, email):
    c = TestClient(app, base_url="https://surveys.test", follow_redirects=False)
    sign_in(c, app.state.fake_msal, email)
    assert email in c.get("/app/").text
    return c


def csrf(client):
    return re.search(r'name="csrf" value="([^"]+)"', client.get("/app/").text).group(1)


def launched(conns):
    """A launched real cycle with readable public keys, and its code as Python computes it."""
    admin, web, _ = conns
    x = Launch(admin)
    x.run(web)
    with admin.transaction():  # the launch helper writes placeholder keys, and a launched cycle's keys are locked
        admin.execute("SET LOCAL session_replication_role = replica")
        for role, der in DER.items():
            admin.execute("UPDATE cycle_role_key SET sign_public_key = %s, sign_fingerprint = %s WHERE cycle_id = %s AND role = %s",
                          (der, hashlib.sha256(der).hexdigest(), x.cid, role))
        admin.execute("UPDATE cycle_key SET hpke_fingerprint = %s WHERE cycle_id = %s", (hashlib.sha256(b"k" * 32).hexdigest(), x.cid))
    return x, keyset_code(DER, b"k" * 32)


@db
@node
def test_only_the_holders_browser_gets_the_code_and_no_page_carries_it(conns, tmp_path):
    x, code = launched(conns)
    app = app_for(conns[1], announce_place="канал «Усі»")
    holder = signed_in(app, x.emails[0])  # also the one participant (self)
    keys = holder.get(f"/app/holder/code/{x.cid}/keys")
    assert keys.status_code == 200 and set(keys.json()) == {"keys", "hpke"}
    items = keys.json()["keys"] + [{"role": "answers", **keys.json()["hpke"]}]
    assert len(items) == 5 and all(set(i) == {"role", "public_key", "fingerprint"} for i in items)
    assert run_node(tmp_path, "console.log(await hc.codeOf(input.answer));", answer=keys.json()) == code  # JS == Python
    page = holder.get("/app/holder/code")
    assert f'data-cycle="{x.cid}"' in page.text and "канал «Усі»" in page.text and 'data-base="https://surveys.test"' in page.text
    assert "sha256-" in page.headers["content-security-policy"] and "unsafe-inline" not in page.headers["content-security-policy"]
    form = re.search(r'href="(/app/reviews/a/[^"]+)"', holder.get("/app/reviews").text).group(1)
    assert "#" not in form
    short = " ".join(re.findall("....", code[:16]))
    for url in ("/app/", "/app/reviews", form, "/app/signin", "/app/holder/key", "/app/holder/code", "/app/account"):
        r = holder.get(url)
        assert r.status_code == 200, url
        assert code not in r.text and short not in r.text and "#k=" not in r.text and "&k=" not in r.text, url
    assert "канал «Усі»" in holder.get(form).text
    for url in ("/app/", "/app/reviews"):
        assert "/app/static/js/announce_code.js" in holder.get(url).text
    out = TestClient(app, base_url="https://surveys.test", follow_redirects=False)
    r = out.get("/app/reviews", headers={"accept": "text/html"})
    assert r.headers["location"] == "/app/"  # no fragment of its own, so the browser carries the link's one over
    assert re.search(r'announce_code\.js" integrity="sha384-[^"]+"', out.get("/app/").text)


@db
def test_nobody_but_a_seated_holder_of_a_cycle_this_process_runs(conns):
    admin, web, _ = conns
    x, _ = launched(conns)
    y, _ = launched(conns)
    tag = x.cid.hex[:8]
    person(admin, f"free-{tag}@x.test", "free-" + tag)  # a key holder without a seat
    person(admin, f"emp-{tag}@x.test", "emp-" + tag, scopes=())
    app = app_for(web)
    page, keys, done = "/app/holder/code", f"/app/holder/code/{x.cid}/keys", f"/app/holder/code/{x.cid}/announced"
    for who, seen in ((f"free-{tag}@x.test", 200), (f"emp-{tag}@x.test", 403)):  # a holder without a seat: an empty page
        c = signed_in(app, who)
        assert "data-cycle" not in c.get(page).text
        assert [c.get(page).status_code, c.get(keys).status_code, c.post(done, data={"csrf": csrf(c)}).status_code] == [seen, 403, 403]
    c = signed_in(app, y.emails[0])  # seated, but in another cycle
    assert c.get(page).status_code == 200 and str(x.cid) not in c.get(page).text
    assert [c.get(keys).status_code, c.post(done, data={"csrf": csrf(c)}).status_code] == [403, 403]
    c = signed_in(app, x.emails[0])
    assert c.get(keys).status_code == 200 and c.post(done).status_code == 403  # no CSRF token
    dev = signed_in(app_for(web, dev_test_launch=True), x.emails[0])
    assert "data-cycle" not in dev.get(page).text and dev.get(keys).status_code == 403  # a dev process does not act on a real cycle
    new = "new-" + x.emails[1]  # a renamed holder keeps the seat and can announce
    admin.execute("UPDATE directory SET work_email = %s WHERE person_key = %s", (new, x.keys[1]))
    admin.execute("UPDATE directory_grant SET email = %s WHERE person_key = %s", (new, x.keys[1]))
    c = signed_in(app, new)
    assert c.get(page).status_code == 200 and c.post(done, data={"csrf": csrf(c)}).status_code == 303
    close(admin, x.cid)
    assert "data-cycle" not in c.get(page).text
    assert [c.get(keys).status_code, c.post(done, data={"csrf": csrf(c)}).status_code] == [403, 403]


@pytest.fixture
def notifier(monkeypatch):
    port = types.SimpleNamespace(modes=("off", "allowlist", "live"), blocked_errors=(), send_errors=(), dev_env=lambda: False, send=None)
    monkeypatch.setattr(wiring, "notifier", lambda: port)


@contextlib.contextmanager
def notify_conn(dbname):  # noqa: F811
    with psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname), autocommit=True, row_factory=dict_row) as nc:
        nc.execute("SET ROLE surveys_notify")
        yield nc


@db
def test_the_announcement_is_recorded_once_and_releases_the_launch_mail(conns, dbname, notifier):  # noqa: F811
    admin, web, _ = conns
    with older_rules(admin):  # the new rules add their own letter about lists (0204, test_surveys_020_waiting)
        x, code = launched(conns)
    app = app_for(web)
    sent = []

    def send(url, payload, **kw):
        sent.append(payload)
        return types.SimpleNamespace(status="sent")

    def mine():
        return [p for p in sent if p["recipient_email"] == x.emails[0]]

    cfg = {"mode": "live", "webhook_url": "u", "secret": None, "link": "https://surveys.test/app/", "allowlist": frozenset(), "dev_env": False,
           "announce_place": "загальний канал"}
    now = datetime.now(timezone.utc)
    with admin.transaction():  # launched long ago: only the announcement opens the window
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("UPDATE cycle SET launched_at = now() - interval '9 days' WHERE id = %s", (x.cid,))
    with notify_conn(dbname) as nc:
        notify_sender.run_pass(nc, now, cfg, send)
        assert not mine()
        for e in (x.emails[0], x.emails[0], x.emails[1]):  # a second click, and a second holder
            c = signed_in(app, e)
            assert c.post(f"/app/holder/code/{x.cid}/announced", data={"csrf": csrf(c)}).headers["location"] == "/app/holder/code"
        assert "код оголошено" in c.get("/app/holder/code").text and "/announced" not in c.get("/app/holder/code").text
        rows = admin.execute("SELECT holder_email FROM cycle_code_announced WHERE cycle_id = %s", (x.cid,)).fetchall()
        audit = admin.execute("SELECT actor, detail FROM cycle_audit WHERE cycle_id = %s AND action = 'announce_code'", (x.cid,)).fetchall()
        assert rows == [(x.emails[0],)] and audit == [(x.emails[0], None)]
        notify_sender.run_pass(nc, now + timedelta(days=3), cfg, send)
        assert not mine()  # the two days count from the announcement
        for _ in range(2):
            notify_sender.run_pass(nc, now + timedelta(days=1), cfg, send)
    (mail,) = mine()
    assert mail["kind"] == "launched" and "тут: загальний канал." in mail["text"]
    assert code not in str(mail) and "#" not in str(mail) and code[:4] + " " + code[4:8] not in str(mail)


@db
def test_a_test_cycles_launch_mail_does_not_wait(conns, dbname):  # noqa: F811
    admin, *_ = conns
    cid, who = uuid.uuid4(), f"t-{uuid.uuid4().hex[:8]}@x.test"
    admin.execute("INSERT INTO cycle (id, name) VALUES (%s, 'TEST mail')", (cid,))
    admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, 'self', true)", (cid, who, who))
    with older_rules(admin):  # forms that go out together send no launch letter before a list is approved
        admin.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
    with notify_conn(dbname) as nc:
        notify_sender.queue_events(nc, datetime.now(timezone.utc))
    assert admin.execute("SELECT kind FROM notify_outbox WHERE cycle_id = %s", (cid,)).fetchall() == [("launched",)]


def test_the_job_reads_the_place_from_its_own_environment(notifier):
    assert notify_sender.config_from_env({"SURVEYS_ANNOUNCE_PLACE": " загальний канал "})["announce_place"] == "загальний канал"
    assert notify_sender.config_from_env({})["announce_place"] == ""


@db
def test_the_admin_pages_say_who_announces_the_code_and_whether_it_is_done(conns):
    x, code = launched(conns)
    admin, web, _ = conns
    boss = f"boss-{x.cid.hex[:8]}@x.test"
    person(admin, boss, "boss-" + x.cid.hex[:8], scopes=("surveys_admin",))
    client = signed_in(app_for(web), boss)
    pages = (f"/app/admin/cycles/{x.cid}/launch", f"/app/admin/progress/{x.cid}")
    for url in pages:
        text = client.get(url).text
        assert 'id="code-announce"' in text and "ще не оголошено" in text and "Лист про запуск чекає" in text, url
    holder = signed_in(app_for(web), x.emails[0])
    assert holder.post(f"/app/holder/code/{x.cid}/announced", data={"csrf": csrf(holder)}).status_code == 303
    for url in pages:
        text = client.get(url).text
        assert "Код циклу оголошено:" in text and code not in text, url
