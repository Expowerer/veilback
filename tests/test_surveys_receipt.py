"""Receipt check (RULES T; L1/F6 exception). The browser JS runs under node on the real files; the endpoint is
tested with fakes (the SQL on the Postgres tier, tests/integration/test_surveys_receipt_db.py)."""
import base64
import contextlib
import hashlib
import json
import pathlib
import re
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from veilback.web import repo_receipt, web
from veilback.web.screens.receipt import receipts_apply
from veilback.web.settings import Settings
from veilback.web.web import create_app
from veilback.core import protocol
from veilback.core.blind_ballot import receipt_hash
from test_surveys_ballot import safe_jwk
from test_surveys_answer_form import NODE_FLOW, ROOT
from test_surveys_test_mode import Cycles, Repo

CYC = "5b0f5a3e-0000-4000-8000-000000000001"

# Appended to the answer-form flow (it defines `af`, `world`, `code_`, `items`, `cfg`, `code`, `at`, `assert`).
NODE_RECEIPT = r"""
const rc = await import(at("js/receipt.js"));
const RC = af.receiptKey("RH1", "c1");
let w2 = world(), body = null; code_(w2, code);
w2.io.postSubmit = async (b) => { body = JSON.parse(b); };
await af.runSubmit({ ...cfg, receipt: true }, items, w2.io);
const mine = await af.receiptHash(af.unb64(body.message), cfg.ns);
assert.deepEqual(w2.log.atDone, { sent: true }); // L1 still holds for the ballot entry
assert.deepEqual(JSON.parse(w2.store.get(RC)), { list: [mine] }); // T4: the hash only, unlabeled
assert.ok(![...w2.store.values()].some((v) => v.includes("bob@x.test") || v.includes("peer") || v.includes(body.ciphertext)));
af.wipeStale(w2.io.storage, "RH1", []); // F6 wipe: a done row and a closed cycle ...
assert.ok(w2.store.has(RC)); // ... never touch the receipt
let w3 = world(); code_(w3, code); // T7: no receipt unless the page says so
await af.runSubmit(cfg, items, w3.io);
assert.ok(![...w3.store.keys()].some((k) => k.startsWith("sv-receipt:")));
const held = () => rc.storedReceipts(w2.io.storage, "RH1");
assert.deepEqual(held(), [{ cycleId: "c1", list: [mine] }]);
assert.equal(rc.checkCycle(w2.io.storage, "RH1", held()[0], { counted: false, receipts: [] }).state, "pending"); // T6
assert.ok(w2.store.has(RC));
assert.equal(rc.checkCycle(w2.io.storage, "RH1", held()[0], { counted: true, receipts: ["00".repeat(32)] }).state, "missing");
assert.ok(w2.store.has(RC)); // not found: the proof stays
assert.equal(rc.checkCycle(w2.io.storage, "RH1", held()[0], { counted: true, receipts: ["00".repeat(32), mine] }).state, "found");
assert.ok(!w2.store.has(RC)); // found: shown, then removed
assert.match(rc.mixedText(1, 2), /Знайдено: 1, не знайдено: 2/); // T6 mixed: both counts shown
console.log(JSON.stringify({ message: body.message, receipt: mine }));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
@pytest.mark.parametrize("ns", ["veilback", "acme-surveys"])  # the label namespace is a deployment setting
def test_receipt_browser_flow_under_node(ns, monkeypatch, tmp_path):  # rules: T2, T4, T6, T7, L1, F6
    monkeypatch.setattr(protocol, "namespace", lambda: ns)
    script = tmp_path / "receipt.mjs"
    script.write_text(NODE_FLOW.rsplit("console.log", 1)[0] + NODE_RECEIPT, encoding="utf-8")
    r = subprocess.run(["node", str(script)], input=json.dumps({"root": ROOT.as_posix(), "jwk": safe_jwk(), "ns": ns}), text=True,
                       capture_output=True, timeout=120)
    assert r.returncode == 0, r.stderr[-800:]
    out = json.loads(r.stdout.strip().splitlines()[-1])
    token = hashlib.sha384(base64.b64decode(out["message"])).digest()  # B3: what the relay stores as spent token
    assert receipt_hash(token).hex() == out["receipt"]  # T2: JS == Python (the SQL twin is on the Postgres tier)


def test_receipt_rules_apply_only_to_test_cycles_in_test_mode():  # rule: T7
    assert receipts_apply(True, "TEST demo") and not receipts_apply(True, "Annual 360 2027")
    assert not receipts_apply(False, "TEST demo")


class RepoStub:
    def __init__(self, member=True, receipts=(), reports=False):
        self.member, self.receipts, self.reports = member, list(receipts), reports

    def is_participant(self, conn, email, cycle_id):
        return self.member

    def list_receipts(self, conn, cycle_id):
        return self.receipts

    def has_reports(self, conn, cycle_id):
        return self.reports


def client(monkeypatch, name="TEST demo", test_mode=True, **kw):
    monkeypatch.setattr(web, "list_test_users", lambda conn: [{"work_email": "ann@x.test", "display_name": "Ann"}])
    stub = RepoStub(**kw)
    for fn in ("is_participant", "list_receipts", "has_reports"):
        monkeypatch.setattr(repo_receipt, fn, getattr(stub, fn))
    s = Settings("postgresql://surveys_web@h/surveys_dev", "", "", "", "s" * 32, "http://localhost", test_mode=test_mode)
    app = create_app(s, connect=contextlib.nullcontext, repo=Repo(), msal_app=object(), cycles_repo=Cycles(name))
    c = TestClient(app, base_url="http://localhost", follow_redirects=False)
    if test_mode:
        csrf = re.search(r'name="csrf" value="([^"]+)"', c.get("/app/login").text).group(1)
        c.post("/app/test-login", data={"csrf": csrf, "email": "ann@x.test"})
    return c


def test_receipt_list_served_whole_to_participants(monkeypatch):  # rules: T5, T6
    c = client(monkeypatch, receipts=["aa" * 32, "bb" * 32])
    j = c.get(f"/app/cycles/{CYC}/receipts").json()
    assert j == {"name": "TEST demo", "counted": True, "receipts": ["aa" * 32, "bb" * 32]}
    assert client(monkeypatch).get(f"/app/cycles/{CYC}/receipts").json()["counted"] is False  # nothing aggregated yet
    assert client(monkeypatch, reports=True).get(f"/app/cycles/{CYC}/receipts").json()["counted"] is True


def test_receipt_list_refuses_outsiders_and_real_cycles(monkeypatch):  # rules: T5, T7
    assert client(monkeypatch, member=False).get(f"/app/cycles/{CYC}/receipts").status_code == 403
    r = client(monkeypatch, name="Annual 360 2027").get(f"/app/cycles/{CYC}/receipts")
    assert r.status_code == 409 and "Лише для тестових циклів у POC" in r.text


def test_landing_shows_the_check_with_the_audit_label_in_test_mode(monkeypatch):  # rules: T1, T7
    c = client(monkeypatch)
    html = c.get("/app/").text
    assert 'id="rc"' in html and "аудит безпеки ще не пройдено" in html
    assert "Що це доводить:" in html and "Чого не доводить:" in html and "не може показати саму відповідь" in html  # T1: the honest wording
    assert "вашу відповідь збережено" not in html and "Пакет відповідей може бути втрачено" in html and "дозвіл прийнято" in html  # GL#107.2
    assert re.search(r'<script type="module" src="/app/static/js/receipt.js" integrity="sha384-', html)




@pytest.mark.parametrize("name, status", (("TEST demo", 200), ("Annual 360 2027", 200)))
def test_receipt_dev_flag_serves_every_cycle_name_with_real_sign_in(monkeypatch, name, status):  # rules: T5, T7 (K10.1)
    from test_surveys_web_shell import FakeMsal, FakeRepo, sign_in
    assert receipts_apply(False, "TEST demo", True) and not receipts_apply(False, "TEST demo", False)
    assert receipts_apply(False, "Annual 2027", True)  # rule: T7 (dev flag = every name)
    assert not receipts_apply(True, "Annual 2027", False)  # test mode keeps the name rule
    stub, repo, msal = RepoStub(receipts=["aa" * 32]), FakeRepo(), FakeMsal()
    for fn in ("is_participant", "list_receipts", "has_reports"):
        monkeypatch.setattr(repo_receipt, fn, getattr(stub, fn))
    repo.scopes["ann@x.test"] = {"surveys_hr"}  # the dev gate: a signed-in person needs a surveys grant
    s = Settings("postgresql://surveys_web@h/surveys_dev", "cid", "tid", "sec", "s" * 32, "https://surveys.test", dev_test_launch=True)
    c = TestClient(create_app(s, connect=contextlib.nullcontext, repo=repo, msal_app=msal, cycles_repo=Cycles(name)),
                   base_url="https://surveys.test", follow_redirects=False)
    sign_in(c, msal)
    assert c.get(f"/app/cycles/{CYC}/receipts").status_code == status
    assert 'id="rc"' in c.get("/app/").text  # the browser block gets its reviewer hash on dev (T7)


def test_receipt_js_texts_do_not_claim_the_answer_is_saved():  # GL#107.2
    js = (pathlib.Path(__file__).resolve().parent.parent / "src/veilback/web/static/js/receipt.js").read_text(encoding="utf-8")
    assert "відповідь збережено" not in js and "відповідей збережено" not in js
    assert "дозвіл враховано в підрахунку" in js and "Це не доводить, що саму відповідь зараховано" in js
    assert "пакет відповідей втрачено" in js
