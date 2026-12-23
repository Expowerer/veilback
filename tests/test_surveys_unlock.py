"""Unlock (RULES U1-U9): the routes' gates, the U5 binding, the browser code under node. The SQL and the worker run on
the Postgres tier (tests/integration/test_surveys_unlock_db.py)."""
import base64
import contextlib
import datetime
import hashlib
import json
import pathlib
import re
import shutil
import subprocess
import uuid

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from fastapi.testclient import TestClient

from test_surveys_web_shell import IdentityFake
from veilback.web import holders, repo_report, repo_unlock
from veilback.web.settings import Settings
from veilback.web.web import create_app
from veilback.core import hpke, launch_plan, protocol, shamir

ROOT = pathlib.Path(__file__).resolve().parents[1]
RAW, PUB, PRIV = serialization.Encoding.Raw, serialization.PublicFormat.Raw, serialization.PrivateFormat.Raw


def keypair():
    sk = X25519PrivateKey.generate()
    return sk.private_bytes(RAW, PRIV, serialization.NoEncryption()), sk.public_key().public_bytes(RAW, PUB)


class Repo(IdentityFake):
    scopes = {"admin@x.test": {"surveys_admin"}, "hold@x.test": {"surveys_key_holder"}, "emp@x.test": set(),
              "both@x.test": {"surveys_admin", "surveys_key_holder"}}

    def get_person(self, conn, email):
        return {"work_email": email} if email in self.scopes else None

    def get_scopes(self, conn, email):
        return set(self.scopes.get(email, ()))

    def record_signin(self, conn, email):
        pass

    def list_peer_choices(self, conn, email):
        return []

    def list_my_cycles(self, conn, email):
        return []

    list_my_tasks = list_my_waves = list_my_cycles


class Cycles:
    def __init__(self):
        self.cycle = {"id": uuid.uuid4(), "name": "TEST x", "status": "closed", "closes_at": None, "real_run": False}

    def get_cycle(self, conn, cid):
        return self.cycle


@pytest.fixture
def env(monkeypatch):
    calls = {"open": [], "cancel": [], "share": []}
    cycles = Cycles()
    monkeypatch.setattr("veilback.web.web.list_test_users",
                        lambda conn: [{"work_email": e, "display_name": e} for e in Repo.scopes])
    monkeypatch.setattr(repo_unlock, "expire_due", lambda conn: 0)
    monkeypatch.setattr(repo_report, "removed_reports", lambda conn, cycle_id=None: [])
    monkeypatch.setattr(repo_unlock, "closed_cycles", lambda conn, mode: [{"id": cycles.cycle["id"], "name": "TEST x", "reshuffled": True}])
    monkeypatch.setattr(repo_unlock, "my_holder_cycles", lambda conn, email, mode: [{"id": cycles.cycle["id"], "name": "TEST x", "idx": 1}])
    monkeypatch.setattr(repo_unlock, "last_window", lambda conn, cid: None)
    monkeypatch.setattr(holders, "leak_warnings", lambda conn, email, all_open: [])  # K14 (SQL: integration tier)
    monkeypatch.setattr(holders, "list_cycle_holders", lambda conn, cid: [])  # U3-L warning (SQL: integration tier)
    monkeypatch.setattr(repo_unlock, "open_window", lambda conn, cid, actor: calls["open"].append((cid, actor)))
    monkeypatch.setattr(repo_unlock, "cancel_window", lambda conn, cid, actor: calls["cancel"].append(cid) or True)
    monkeypatch.setattr(repo_unlock, "add_share", lambda conn, cid, wid, email, ct: calls["share"].append((wid, email, ct)))
    settings = Settings("postgresql://surveys_web@h/surveys_dev", "", "", "", "s" * 32, "http://localhost", test_mode=True)
    app = create_app(settings, connect=contextlib.nullcontext, repo=Repo(), msal_app=object(), master_key="k", cycles_repo=cycles)
    client = TestClient(app, base_url="http://localhost", follow_redirects=False)

    def sign_in(email):
        token = re.search(r'name="csrf" value="([^"]+)"', client.get("/app/login").text).group(1)
        client.post("/app/test-login", data={"csrf": token, "email": email})
        return re.search(r'name="csrf" value="([^"]+)"', client.get("/app/").text).group(1)

    return client, cycles, calls, sign_in


# rule: U1 (+ hard rule 5: TEST cycles only)
def test_u1_only_an_admin_opens_or_cancels_and_a_real_cycle_is_refused_409(env):  # rule: U10
    client, cycles, calls, sign_in = env
    cid = cycles.cycle["id"]
    csrf = sign_in("hold@x.test")
    assert client.post(f"/app/unlock/{cid}/open", data={"csrf": csrf}).status_code == 403
    csrf = sign_in("admin@x.test")
    assert client.post(f"/app/unlock/{cid}/open", data={"csrf": csrf}).status_code == 303
    assert client.post(f"/app/unlock/{cid}/cancel", data={"csrf": csrf}).status_code == 303
    assert len(calls["open"]) == 1 and calls["cancel"] == [cid]
    assert client.post(f"/app/unlock/{cid}/open").status_code == 403  # no CSRF token
    cycles.cycle["name"] = "Annual 2027"
    r = client.post(f"/app/unlock/{cid}/open", data={"csrf": csrf})
    assert r.status_code == 409 and "Лише для тестових циклів" in r.text and len(calls["open"]) == 1


# rules: U3, U5, U6
def test_u3_u5_the_share_post_is_ciphertext_only_for_a_named_holder_never_an_admin(env):
    client, cycles, calls, sign_in = env
    cid, wid = cycles.cycle["id"], uuid.uuid4()
    ct = b"\x01" + b"\xab" * 100
    body = {"window_id": str(wid), "ciphertext_b64": base64.b64encode(ct).decode()}
    csrf = sign_in("both@x.test")
    assert client.post(f"/app/unlock/{cid}/share", json=body, headers={"x-csrf-token": csrf}).status_code == 403
    csrf = sign_in("hold@x.test")
    h = {"x-csrf-token": csrf}
    assert client.post(f"/app/unlock/{cid}/share", json=body).status_code == 403  # no CSRF header
    for bad in ({}, {**body, "window_id": "nope"}, {**body, "ciphertext_b64": "!!"},
                {**body, "ciphertext_b64": base64.b64encode(b"\x02" + b"a" * 100).decode()},  # wrong suite byte
                {**body, "ciphertext_b64": base64.b64encode(b"\x01" * 5000).decode()}):
        assert client.post(f"/app/unlock/{cid}/share", json=bad, headers=h).status_code in (400, 413)
    assert not calls["share"]
    assert client.post(f"/app/unlock/{cid}/share", json=body, headers=h).status_code == 200
    assert calls["share"] == [(wid, "hold@x.test", ct)]


# rule: U1 / U2 (the page: scopes, TEST banner, CSP carries the import map hash, no inline script but the map)
def test_u_page_scopes_label_and_csp_and_the_old_demo_state_is_gone(env):
    client, cycles, _, sign_in = env
    sign_in("emp@x.test")
    assert client.get("/app/unlock").status_code == 403
    sign_in("admin@x.test")
    page = client.get("/app/unlock")
    assert page.status_code == 200 and "аудит безпеки ще не пройдено" in page.text and "TEST x" in page.text
    imap = re.search(r'<script type="importmap">(.*?)</script>', page.text, re.S).group(1)
    h = base64.b64encode(hashlib.sha256(imap.encode()).digest()).decode()
    assert f"'sha256-{h}'" in page.headers["content-security-policy"]
    assert re.findall(r"<script(?![^>]*\bsrc=)[^>]*>", page.text) == ['<script type="importmap">']
    assert 'id="unlock-root" data-ns="veilback"' in page.text
    assert "/app/static/js/unlock.js" in json.loads(imap)["integrity"]
    sign_in("hold@x.test")
    assert "Відбиток вікна" not in client.get("/app/unlock").text  # no open window: nothing to confirm
    gone = client.get("/app/unlock?state=threshold")  # the old demo switcher is deleted: ?state= is ignored
    assert gone.text == client.get("/app/unlock").text and "демо-дані" not in gone.text and "2 з 3" not in gone.text


# rule: U5 (Python side of the binding; the JS twin is checked under node below)
def test_u5_info_binds_cycle_window_and_index_and_a_wrong_binding_fails(monkeypatch):
    monkeypatch.setattr(protocol, "namespace", lambda: "veilback")
    assert hpke.unlock_info("c", "w", 2) == b"veilback/v1/unlock/c/w/2"
    priv, pub = keypair()
    ct = hpke.seal_unlock_share(pub, "c", "w", 2, "fps1:x")
    assert hpke.open_unlock_share(priv, "c", "w", 2, ct) == "fps1:x"
    for args in (("c", "w", 3), ("c", "w2", 2), ("c2", "w", 2)):
        with pytest.raises(hpke.HpkeError):
            hpke.open_unlock_share(priv, *args, ct)


def _node(payload):
    out = subprocess.run(["node", str(ROOT / "tests/surveys_unlock_smoke.mjs")],
                         input=json.dumps({"root": ROOT.as_posix(), "ns": protocol.namespace(), **payload}),
                         capture_output=True, text=True, timeout=120, check=True).stdout
    return json.loads(out)


# rules: U4, U5 (the real browser module under node, against Python's HPKE and the real K4 wrapping)
@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize("ns", ["veilback", "acme-surveys"])  # the label namespace is a deployment setting
def test_u4_u5_browser_opens_the_key_file_checks_the_share_and_encrypts_to_the_worker_key(ns, monkeypatch):
    monkeypatch.setattr(protocol, "namespace", lambda: ns)
    pw = "correct horse battery"
    key_file = json.loads(subprocess.run(["node", str(ROOT / "tests/surveys_holder_key_smoke.mjs"),
                                          str(ROOT / "src/veilback/web/static/js/holder_key.js"), pw, ns],
                                         capture_output=True, text=True, timeout=60, check=True).stdout)["file"]
    holder_pub = base64.b64decode(key_file["public_key_b64"])
    others = [keypair()[1] for _ in range(2)]
    cyc, wid = str(uuid.uuid4()), str(uuid.uuid4())
    keys = launch_plan.build_launch_keys(cyc, [holder_pub, *others])  # the real K4 wrapping; the holder is index 1
    worker_priv, worker_pub = keypair()
    code = hashlib.sha256(worker_pub).hexdigest()[:16]
    win = {"cycle_id": cyc, "window_id": wid, "idx": 1, "worker_public_key_b64": base64.b64encode(worker_pub).decode(),
           "wrapped_share_b64": base64.b64encode(keys.wrapped[0][1]).decode(), "cycle_fingerprint": keys.hpke_fingerprint}
    ok = _node({"file": key_file, "passphrase": pw, "code": " ".join(code[i:i + 4] for i in range(0, 16, 4)).upper(), "win": win})
    share = shamir.Share.decode(hpke.open_unlock_share(worker_priv, cyc, wid, 1, base64.b64decode(ok["ciphertextB64"])))
    assert share.index == 1 and share.fingerprint == keys.hpke_fingerprint and ok["display"].replace(" ", "") == share.fingerprint[:16]
    # every mismatch sends nothing (U4)
    assert "Відбиток не збігається" in _node({"file": key_file, "passphrase": pw, "code": "0" * 16, "win": win})["error"]
    assert "UnlockError" in _node({"file": key_file, "passphrase": pw, "code": code, "win": {**win, "idx": 2}})["error"]  # another slot
    assert "UnlockError" in _node({"file": key_file, "passphrase": pw, "code": code, "win": {**win, "cycle_fingerprint": "00" * 32}})["error"]
    wrong = _node({"file": key_file, "passphrase": pw + "x", "code": code, "win": win})  # wrong passphrase: AES-GCM refuses
    assert "error" in wrong and "ciphertextB64" not in wrong


def test_a_refused_open_is_a_ukrainian_note_on_the_page_not_json(env, monkeypatch):  # rule: U1
    client, cycles, calls, sign_in = env
    csrf = sign_in("admin@x.test")
    def refuse(conn, cid, actor):
        raise holders.Refused("Для цього циклу вже є відкрите вікно.")
    monkeypatch.setattr(repo_unlock, "open_window", refuse)
    r = client.post(f"/app/unlock/{cycles.cycle['id']}/open", data={"csrf": csrf})
    assert r.status_code == 409 and "text/html" in r.headers["content-type"] and 'id="refused"' in r.text
    assert "вже є відкрите вікно" in r.text


def test_u1a_an_unshuffled_cycle_shows_the_waiting_state_and_a_done_one_is_read_only(env, monkeypatch):  # rule: U1a
    client, cycles, calls, sign_in = env
    cid = cycles.cycle["id"]
    sign_in("admin@x.test")
    monkeypatch.setattr(repo_unlock, "closed_cycles", lambda conn, mode: [{"id": cid, "name": "TEST x", "reshuffled": False}])
    page = client.get("/app/unlock").text
    assert "Відповіді готуються до відкриття" in page and "/open" not in page  # test mode: the service does the step
    done = {"id": uuid.uuid4(), "status": "done", "has_key": True, "expires_at": datetime.datetime(2026, 12, 20),
            "result_message": None, "worker_image": None}
    monkeypatch.setattr(repo_unlock, "last_window", lambda conn, c: done)
    monkeypatch.setattr(repo_unlock, "window_holders", lambda conn, c, w: [])
    page = client.get("/app/unlock").text
    assert "результати відкрито" in page and "/open" not in page and "/cancel" not in page


def test_removed_reports_on_the_unlock_page_offer_the_archive_to_an_admin_only(env, monkeypatch):
    client, cycles, _, sign_in = env
    cid = cycles.cycle["id"]
    monkeypatch.setattr(repo_report, "removed_reports",
                        lambda conn, cycle_id=None: [{"id": cid, "name": "TEST x", "status": "released", "archived_at": None}])
    monkeypatch.setattr(repo_unlock, "last_window", lambda conn, c: {
        "id": uuid.uuid4(), "status": "done", "has_key": False, "result_message": "reports built, raw answers destroyed"})
    monkeypatch.setattr(repo_unlock, "window_holders", lambda conn, c, w: [])
    for email, offered in (("hold@x.test", False), ("admin@x.test", True)):
        sign_in(email)
        page = client.get("/app/unlock").text
        assert "прибрано під час оновлення системи" in page
        assert "звіти створено" not in page and "Далі: публікація" not in page
        assert (f"/app/admin/cycles/{cid}/archive" in page) is offered, email
