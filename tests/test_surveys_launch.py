"""launch-reminders block (RULES K9-K13): pure launch crypto, refusal rules, holder/launch/reminder routes (fake repo, no
DB; the SQL is in tests/integration/test_surveys_launch_db.py) and the browser key code run under Node."""
import base64
import contextlib
import hashlib
import json
import pathlib
import re
import shutil
import subprocess
import uuid
from datetime import datetime, timezone

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from cryptography.hazmat.primitives import hashes
from fastapi.testclient import TestClient

from veilback.web import access, cycle_frame
from test_surveys_web_shell import IdentityFake
from veilback.web import holders
from veilback.web.settings import Settings
from veilback.web.web import create_app
from veilback.core import holder_pop, hpke, launch_plan, protocol, shamir

ROOT = pathlib.Path(__file__).resolve().parents[1]
RAW = serialization.Encoding.Raw
PUB = serialization.PublicFormat.Raw
RAWPRIV = serialization.PrivateFormat.Raw


def holder_key():
    sk = X25519PrivateKey.generate()
    return sk.private_bytes(RAW, RAWPRIV, serialization.NoEncryption()), sk.public_key().public_bytes(RAW, PUB)


# rule: K11
def test_k11_launch_keys_wrap_each_share_to_its_holder_and_any_two_rebuild_the_key():  # rule: K4
    cyc, privs, pubs = str(uuid.uuid4()), [], []
    for _ in range(3):
        priv, pub = holder_key()
        privs.append(priv)
        pubs.append(pub)
    keys = launch_plan.build_launch_keys(cyc, pubs)
    shares = [shamir.Share.decode(hpke.unwrap_share(privs[i - 1], cyc, i, ct)) for i, ct in keys.wrapped]
    secret = shamir.reconstruct_secret([shares[2], shares[0]])
    assert X25519PrivateKey.from_private_bytes(secret).public_key().public_bytes(RAW, PUB) == keys.hpke_public_key
    assert shamir.public_key_fingerprint(secret) == keys.hpke_fingerprint
    with pytest.raises(hpke.HpkeError):  # info binds the share index: holder 1's ciphertext is not share 2's
        hpke.unwrap_share(privs[0], cyc, 2, keys.wrapped[0][1])
    with pytest.raises(ValueError):
        launch_plan.build_launch_keys(cyc, [pubs[0], pubs[0], pubs[1]])


def active(*emails):
    return {e: {"email": e, "public_key": b"\x01" * 32, "fingerprint": "ab" * 32} for e in emails}


# rule: K10
@pytest.mark.parametrize("name,test_mode,status", [("Annual 2027", True, "draft"), ("TEST x", False, "draft")])
def test_k10_only_a_test_cycle_in_test_mode_launches(name, test_mode, status):
    with pytest.raises(holders.Refused) as e:
        holders.check_launch({"name": name, "status": status}, test_mode, ["a", "b", "c"], active("a", "b", "c"))
    assert e.value.status == 409 and e.value.message == "Лише для тестових циклів"


# rule: K11
def test_k11_three_distinct_holders_each_with_an_active_key_and_a_draft_cycle():  # rule: K1
    cycle = {"name": "TEST x", "status": "draft"}
    assert [h["email"] for h in holders.check_launch(cycle, True, ["A", "b", "c"], active("a", "b", "c"))] == ["a", "b", "c"]
    for picks, act, status in ((["a", "a", "c"], active("a", "c"), "draft"), (["a", "b", "c"], active("a", "b"), "draft"),
                               (["a", "b", ""], active("a", "b"), "draft"), (["a", "b", "c"], active("a", "b", "c"), "launched")):
        with pytest.raises(holders.Refused):
            holders.check_launch({**cycle, "status": status}, True, picks, act)


# rule: K1 (dev TEST cycles only may launch with 2 holders, 2-of-2)
def test_k1_two_holders_only_with_the_dev_flag_a_test_cycle_and_never_one():
    cycle = {"name": "TEST x", "status": "draft"}
    assert [h["email"] for h in holders.check_launch(cycle, True, ["a", "b", ""], active("a", "b"), allow_two=True)] == ["a", "b"]
    assert len(holders.check_launch(cycle, True, ["a", "b", "c"], active("a", "b", "c"), allow_two=True)) == 3  # 3 stays 2-of-3
    for picks, allow, c in ((["a", "b", ""], False, cycle), (["a", "", ""], True, cycle), (["a", "", "c"], True, cycle),
                            (["a", "a", ""], True, cycle), (["a", "b", ""], False, {"name": "Annual", "status": "draft"})):
        with pytest.raises(holders.Refused):
            holders.check_launch(c, True, picks, active("a", "b", "c"), allow_two=allow)


# rule: K10.1 (the one predicate, also used by the unlock screen and the aggregate job)
def test_k10_1_predicate_and_require_test_cycle():
    from veilback.core.cycle_kind import is_test_cycle
    assert is_test_cycle("TEST a") and not is_test_cycle("Annual") and is_test_cycle("Annual", True)
    holders.require_test_cycle({"name": "Annual"}, False, True)  # dev flag: any name
    holders.require_test_cycle({"name": "TEST a"}, True)
    for args in (({"name": "Annual"}, True), ({"name": "TEST a"}, False), ({"name": "Annual"}, False)):
        with pytest.raises(holders.Refused):
            holders.require_test_cycle(*args)


# rule: K10.2 (with the dev flag any cycle name may launch, also with two holders; without it the name rule stays)
def test_k10_2_dev_flag_launches_a_non_test_name_and_without_it_the_same_cycle_is_refused():
    cycle = {"name": "Annual 2027", "status": "draft"}
    assert [h["email"] for h in holders.check_launch(cycle, False, ["a", "b", ""], active("a", "b"), allow_two=True)] == ["a", "b"]
    for test_mode in (False, True):
        with pytest.raises(holders.Refused):
            holders.check_launch(cycle, test_mode, ["a", "b", "c"], active("a", "b", "c"))


def test_k4_two_holder_launch_makes_two_shares_and_one_alone_cannot_rebuild_the_key():
    cyc = str(uuid.uuid4())
    privs, pubs = zip(*(holder_key() for _ in range(2)))
    keys = launch_plan.build_launch_keys(cyc, list(pubs))
    shares = [shamir.Share.decode(hpke.unwrap_share(privs[i - 1], cyc, i, ct)) for i, ct in keys.wrapped]
    assert [i for i, _ in keys.wrapped] == [1, 2]
    assert shamir.public_key_fingerprint(shamir.reconstruct_secret(shares)) == keys.hpke_fingerprint
    with pytest.raises(shamir.ShamirError):
        shamir.reconstruct_secret(shares[:1])
    with pytest.raises(ValueError):
        launch_plan.build_launch_keys(cyc, [pubs[0]])


# rule: K12
def test_k12_registration_recomputes_the_fingerprint():
    _, pub = holder_key()
    b64 = base64.b64encode(pub).decode()
    assert holders.parse_registration({"public_key_b64": b64, "fingerprint": hashlib.sha256(pub).hexdigest()})[0] == pub
    for body in ({"public_key_b64": b64, "fingerprint": "00" * 32}, {"public_key_b64": "AAAA", "fingerprint": "x"}, [], {}):
        with pytest.raises(holders.Refused):
            holders.parse_registration(body)


def stamped(email, master_key="k"):
    """A holder row as the K3 verify leaves it: real fingerprint, MAC stamped."""
    pub = holder_key()[1]
    fp = hashlib.sha256(pub).hexdigest()
    return {"email": email, "name": email, "holds_scope": True, "public_key": pub, "fingerprint": fp, "mac": holders.key_mac(master_key, email, fp, pub)}


class Repo(IdentityFake):
    scopes = {"admin@x.test": {"surveys_admin"}, "hold@x.test": {"surveys_key_holder"}, "emp@x.test": set(),
              "both@x.test": {"surveys_admin", "surveys_key_holder"}, "hr@x.test": {"surveys_hr"}}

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
        self.cycle = {"id": uuid.uuid4(), "name": "TEST x", "status": "draft",
                      "closes_at": datetime(2099, 1, 1, tzinfo=timezone.utc),  # none is refused at once
                      "kind": "360", "real_run": False, "test_keys": False}

    def get_cycle(self, conn, cid):
        return self.cycle


@pytest.fixture
def env(monkeypatch, request):
    calls = {"launch": [], "remind": [], "register": [], "verify": []}
    cycles = Cycles()
    monkeypatch.setattr("veilback.web.web.list_test_users",
                        lambda conn: [{"work_email": e, "display_name": e} for e in Repo.scopes])
    people = [stamped(f"{c}@x.test") for c in "abc"]
    calls["people"] = people
    monkeypatch.setattr(holders, "list_candidates", lambda conn: people)
    monkeypatch.setattr(access, "launch_obstacle", lambda conn, cid, actor=None: None)  # test_surveys_access.py holds it
    monkeypatch.setattr(cycle_frame, "unshown_questions", lambda conn, cycle: 0)
    monkeypatch.setattr(access, "summary", lambda conn, cid: None)
    monkeypatch.setattr(holders, "launch", lambda *a: calls["launch"].append(a))
    monkeypatch.setattr(holders, "question_count", lambda conn, cid: calls.get("questions", 3))
    monkeypatch.setattr(holders, "readiness", lambda conn, cid: {"rows": 1, "thin": [], "pending": []})
    monkeypatch.setattr(holders, "list_cycle_holders", lambda conn, cid: [])
    monkeypatch.setattr(holders, "record_reminders", lambda conn, cid, actor: calls["remind"].append(actor) or True)
    monkeypatch.setattr(holders, "register_pending", lambda conn, email, pub, fp: calls["register"].append((email, pub, fp)))
    monkeypatch.setattr(holders, "verify_key", lambda conn, email, fp, mk: calls["verify"].append((email, fp)) or fp == "ok")
    monkeypatch.setattr(holders, "get_my_keys", lambda conn, email: [])
    monkeypatch.setattr(holders, "needed_keys", lambda conn, email: [])
    monkeypatch.setattr(holders, "leak_warnings", lambda conn, email, all_open: [])  # K14 (SQL: integration tier)
    monkeypatch.setattr(holders, "admin_emails", lambda conn: {"a@x.test"} if calls.get("a_is_admin") else set())
    settings = Settings("postgresql://surveys_web@h/surveys_dev", "", "", "", "s" * 32, "http://localhost", test_mode=True)
    app = create_app(settings, connect=contextlib.nullcontext, repo=Repo(), msal_app=object(), master_key=getattr(request, "param", "k"), cycles_repo=cycles)
    client = TestClient(app, base_url="http://localhost", follow_redirects=False)

    def sign_in(email):
        page = client.get("/app/login").text
        token = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
        client.post("/app/test-login", data={"csrf": token, "email": email})
        return re.search(r'name="csrf" value="([^"]+)"', client.get("/app/").text).group(1)

    return client, cycles, calls, sign_in


PICKS = {"holder1": "a@x.test", "holder2": "b@x.test", "holder3": "c@x.test"}


# rule: K10
def test_k10_real_cycle_launch_is_409_and_writes_nothing(env):
    client, cycles, calls, sign_in = env
    cycles.cycle["name"] = "Annual 2027"
    csrf = sign_in("admin@x.test")
    r = client.post(f"/app/admin/cycles/{cycles.cycle['id']}/launch", data={"csrf": csrf, **PICKS})
    assert r.status_code == 409 and "Лише для тестових циклів" in r.text and not calls["launch"]
    assert client.get(f"/app/admin/cycles/{cycles.cycle['id']}/launch").status_code == 409


# rule: K11
def test_k11_test_launch_passes_the_three_frozen_holders_and_only_admins_may(env):
    client, cycles, calls, sign_in = env
    url = f"/app/admin/cycles/{cycles.cycle['id']}/launch"
    csrf = sign_in("emp@x.test")
    assert client.post(url, data={"csrf": csrf, **PICKS}).status_code == 403
    csrf = sign_in("admin@x.test")
    assert "аудит безпеки ще не пройдено" in client.get(url).text
    assert client.post(url, data={"csrf": csrf, **PICKS, "holder3": "a@x.test"}).status_code == 400
    assert not calls["launch"]
    assert client.post(url, data={"csrf": csrf, **PICKS}).status_code == 303
    _conn, _cycle_id, actor, rows, _master_key, _bits, keys = calls["launch"][0]
    assert actor == "admin@x.test" and [r["email"] for r in rows] == ["a@x.test", "b@x.test", "c@x.test"]
    assert len(keys.wrapped) == 3 and all(isinstance(c, bytes) for _, c in keys.wrapped)


# rule: U3
def test_u3_a_surveys_admin_is_refused_as_holder_at_launch_and_at_key_registration(env):
    client, cycles, calls, sign_in = env
    with pytest.raises(holders.Refused) as e:
        holders.check_launch({"name": "TEST x", "status": "draft"}, True, ["a", "b", "c"], active("a", "b", "c"), {"b"})
    assert e.value.status == 400 and "не може бути тримачем ключа" in e.value.message
    csrf = sign_in("admin@x.test")
    calls["a_is_admin"] = True  # the route reads the admin set from the grant copy, not from the form
    assert client.post(f"/app/admin/cycles/{cycles.cycle['id']}/launch", data={"csrf": csrf, **PICKS}).status_code == 400
    assert not calls["launch"]
    csrf = sign_in("both@x.test")
    _, pub = holder_key()
    body = {"public_key_b64": base64.b64encode(pub).decode(), "fingerprint": hashlib.sha256(pub).hexdigest()}
    assert client.post("/app/holder/key", json=body, headers={"x-csrf-token": csrf}).status_code == 403
    assert not calls["register"]


# rule: K9
def test_k9_remind_queues_one_neutral_reminder_without_a_count_only_in_a_launched_cycle(env):
    client, cycles, calls, sign_in = env
    url = f"/app/admin/progress/{cycles.cycle['id']}/remind"
    csrf = sign_in("admin@x.test")
    assert client.post(url, data={"csrf": csrf}).status_code == 409  # draft
    cycles.cycle["status"] = "launched"
    r = client.post(url, data={"csrf": csrf})
    assert r.status_code == 303 and r.headers["location"].endswith("?reminded=queued")  # X7: no count
    assert calls["remind"] == ["admin@x.test"]
    csrf = sign_in("emp@x.test")
    assert client.post(url, data={"csrf": csrf}).status_code == 403


# rule: K9
def test_k9_hr_can_press_remind_too_but_not_launch(env):  # «Нагадати» for HR as well
    client, cycles, calls, sign_in = env
    cycles.cycle["status"] = "launched"
    csrf = sign_in("hr@x.test")
    r = client.post(f"/app/admin/progress/{cycles.cycle['id']}/remind", data={"csrf": csrf})
    assert r.status_code == 303 and calls["remind"] == ["hr@x.test"]
    assert client.get(f"/app/admin/cycles/{cycles.cycle['id']}/launch").status_code == 403


# rule: K2
def test_k2_k3_holder_page_registers_the_public_key_only_and_serves_the_vendored_script(env, monkeypatch):  # rules: K3, K6
    client, _, calls, sign_in = env
    csrf = sign_in("emp@x.test")
    assert client.get("/app/holder/key").status_code == 403
    csrf = sign_in("hold@x.test")
    page = client.get("/app/holder/key")
    assert page.status_code == 200 and "/app/static/js/holder_key.js" in page.text and "integrity=" in page.text
    code = "\n".join(l for l in (ROOT / "src/veilback/web/static/js/holder_key.js").read_text().splitlines() if not l.startswith("//"))
    assert "<script>" not in page.text and not re.search(r"localStorage|sessionStorage|indexedDB|document\.cookie", code)  # K2
    _, pub = holder_key()
    body = {"public_key_b64": base64.b64encode(pub).decode(), "fingerprint": hashlib.sha256(pub).hexdigest()}
    h = {"x-csrf-token": csrf}
    assert client.post("/app/holder/key", json=body, headers=h).status_code == 200
    assert calls["register"] == [("hold@x.test", pub, body["fingerprint"])]
    assert client.post("/app/holder/key", json={**body, "fingerprint": "00" * 32}, headers=h).status_code == 400
    assert client.post("/app/holder/key/verify", json={"fingerprint": "ok"}, headers=h).status_code == 409  # no proof: refused
    assert not calls["verify"]
    priv, pub = holder_key()
    fp = hashlib.sha256(pub).hexdigest()
    monkeypatch.setattr(holders, "pending_public_key", lambda conn, e, f: pub if f == fp else None)
    assert client.post("/app/holder/key/challenge", json={"fingerprint": "nope"}, headers=h).status_code == 409
    ch = client.post("/app/holder/key/challenge", json={"fingerprint": fp}, headers=h).json()
    answer = holder_pop.open_sealed(priv, "hold@x.test", fp, base64.b64decode(ch["sealed_b64"]))
    proof = {"token_b64": ch["token_b64"], "response_b64": base64.b64encode(answer).decode()}
    bad = {**proof, "response_b64": base64.b64encode(b"\0" * 32).decode()}
    assert client.post("/app/holder/key/verify", json={"fingerprint": fp, **bad}, headers=h).status_code == 409
    assert not calls["verify"]
    monkeypatch.setattr(holders, "verify_key", lambda conn, e, f, mk: calls["verify"].append((e, f)) or True)
    assert client.post("/app/holder/key/verify", json={"fingerprint": fp, **proof}, headers=h).status_code == 200
    assert calls["verify"] == [("hold@x.test", fp)]
    assert client.post("/app/holder/key", json=body).status_code == 403  # no CSRF header


# rule: K12
@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_k12_browser_key_file_opens_in_python_and_matches_the_public_key():
    pw = "correct horse battery"
    out = subprocess.run(["node", str(ROOT / "tests/surveys_holder_key_smoke.mjs"),
                          str(ROOT / "src/veilback/web/static/js/holder_key.js"), pw, protocol.namespace()],
                         capture_output=True, text=True, timeout=60, check=True).stdout
    data = json.loads(out)
    f = data["file"]
    assert data["info"].encode() == hpke.share_info("c1", 2)  # the JS twin of share_info
    assert f["iter"] == 600000 and f["kdf"] == "PBKDF2-SHA256" and f["v"] == 1
    kek = PBKDF2HMAC(hashes.SHA256(), 32, base64.b64decode(f["salt_b64"]), 600000).derive(pw.encode())
    priv = AESGCM(kek).decrypt(base64.b64decode(f["iv_b64"]), base64.b64decode(f["sealed_private_b64"]), None)
    pub = X25519PrivateKey.from_private_bytes(priv).public_key().public_bytes(RAW, PUB)
    assert base64.b64encode(pub).decode() == f["public_key_b64"] and hashlib.sha256(pub).hexdigest() == f["fingerprint"]
    wrapped = hpke.wrap_share(pub, "c1", 2, "fps1:x")  # a launch could wrap to this file's key and the holder open it
    assert hpke.unwrap_share(priv, "c1", 2, wrapped) == "fps1:x"


def test_launch_refuses_a_cycle_without_questions_in_ukrainian(env):  # click-fix 6
    client, cycles, calls, sign_in = env
    calls["questions"] = 0
    csrf = sign_in("admin@x.test")
    r = client.post(f"/app/admin/cycles/{cycles.cycle['id']}/launch", data={"csrf": csrf, **PICKS})
    assert r.status_code == 400 and "немає жодного питання" in r.text and not calls["launch"]
    assert all(f'value="{v}" selected' in r.text for v in PICKS.values())  # K3: the chosen holders are kept


def test_an_open_question_no_form_would_show_refuses_the_launch(env, monkeypatch):
    client, cycles, calls, sign_in = env
    monkeypatch.setattr(cycle_frame, "unshown_questions", lambda conn, cycle: 1)
    csrf = sign_in("admin@x.test")
    r = client.post(f"/app/admin/cycles/{cycles.cycle['id']}/launch", data={"csrf": csrf, **PICKS})
    assert r.status_code == 400 and "не побачить жодна форма" in r.text and not calls["launch"]


def test_second_launch_click_goes_to_the_progress_page_not_the_draft_form(env, monkeypatch):  # click-fix 5
    client, cycles, calls, sign_in = env
    cid = cycles.cycle["id"]
    csrf = sign_in("admin@x.test")
    cycles.cycle["status"] = "launched"  # the first click already launched it
    r = client.post(f"/app/admin/cycles/{cid}/launch", data={"csrf": csrf, **PICKS})
    assert r.status_code == 303 and r.headers["location"] == f"/app/admin/progress/{cid}" and not calls["launch"]
    cycles.cycle["status"] = "draft"  # the race: draft when read, taken by the first click before the write
    monkeypatch.setattr(holders, "launch", lambda *a: (_ for _ in ()).throw(holders.Refused(holders.NOT_DRAFT)))
    r = client.post(f"/app/admin/cycles/{cid}/launch", data={"csrf": csrf, **PICKS})
    assert r.status_code == 303 and r.headers["location"] == f"/app/admin/progress/{cid}"
    page = client.get(f"/app/admin/cycles/{cid}/launch").text  # the draft form carries the wait feedback, no inline script
    assert "data-busy-submit" in page and "Запуск триває, від однієї до кількох хвилин" in page and "<script>" not in page


# rule: K3
@pytest.mark.parametrize("tamper", ["ok", "other_key", "mac_null", "bad_mac", "fingerprint"])
def test_k3_launch_refuses_a_holder_row_whose_mac_or_fingerprint_fails_before_any_share_is_built(env, monkeypatch, tamper):
    client, cycles, calls, sign_in = env
    built = []
    real_build = holders.build_keys
    monkeypatch.setattr(holders, "build_keys", lambda *a: built.append(a) or real_build(*a))
    row = calls["people"][0]
    if tamper == "other_key":
        row["public_key"] = holder_key()[1]  # a swapped key under the old fingerprint and MAC
    elif tamper == "mac_null":
        row["mac"] = None
    elif tamper == "bad_mac":
        row["mac"] = bytes(32)
    elif tamper == "fingerprint":  # MAC re-made over a fingerprint that is not the key's hash (needs the master key, so test the recheck)
        row["fingerprint"] = "ab" * 32
        row["mac"] = holders.key_mac("k", row["email"], row["fingerprint"], row["public_key"])
    csrf = sign_in("admin@x.test")
    r = client.post(f"/app/admin/cycles/{cycles.cycle['id']}/launch", data={"csrf": csrf, **PICKS})
    if tamper == "ok":
        assert r.status_code == 303 and built and calls["launch"]
        return
    assert r.status_code == 409 and holders.NOT_INTACT in r.text
    assert not built and not calls["launch"]


# rule: K3
@pytest.mark.parametrize("env", [None], indirect=True)
def test_k3_verify_is_503_without_the_master_key_and_never_reaches_the_database(env):
    client, _, calls, sign_in = env
    csrf = sign_in("hold@x.test")
    r = client.post("/app/holder/key/verify", json={"fingerprint": "ok"}, headers={"x-csrf-token": csrf})
    assert r.status_code == 503 and not calls["verify"]
