"""Pulse results by department: settings, padding, the job on a real throwaway Postgres, and one wave end to end with
departments of 6, 5 and 2. Database tests need VEILBACK_TEST_PG_ADMIN_URL."""
import base64
import csv
import io
import json
import os
import re
import shutil
import uuid

import psycopg
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

import test_pulse_form as form_tests
from test_pulse_e2e import (  # noqa: F401  (env: the wired web app and relay)
    ADM, MASTER, PEOPLE, ballot, close_and_run, count, env, submit)
from test_pulse_job import Wave, agg, left  # noqa: F401
from test_pulse_migrations import ADMIN_URL, admin, dbname  # noqa: F401  (one fresh database per module)
from test_surveys_ballot import SAFE_P, SAFE_Q, safe_jwk
from veilback.core import blind_ballot as bb
from veilback.core import protocol
from veilback.core.answer_schema import pad_plaintext
from veilback.core.hpke import decrypt_answer, encrypt_answer
from veilback.core.pulse_aggregate import aggregate_wave
from veilback.core.pulse_schema import PULSE_TARGET, parse_pulse_answer, pulse_target_commit
from veilback.core.shamir import new_secret, public_key_fingerprint, split_secret
from veilback.jobs import pulse_aggregate_destroy as job
from veilback.web import repo_pulse, repo_web
from veilback.web.screens import pulse_admin
from veilback.web.settings import load_settings

needs_db = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")
MONTHLY = {"enps": "nps11", "impact": "agree5", "resources": "agree5", "voice": "agree5"}
LONG = "Ї" * 200  # the longest label the database takes, two bytes a character


def test_the_setting_is_refused_in_real_mode():
    with pytest.raises(RuntimeError, match="SURVEYS_PULSE_SEGMENTS=1 refused"):
        load_settings({"SURVEYS_PULSE_SEGMENTS": "1"})


def test_the_longest_label_with_the_largest_question_set_keeps_the_padded_length():
    doc = {"v": 1, "kind": "pulse", "salt": base64.b64encode(bytes(32)).decode(), "attempt": 9,
           "answers": [{"q": q, "score": 10 if s == "nps11" else 5} for q, s in MONTHLY.items()]}
    sizes = {}
    for name, seg in (("none", {}), ("long", {"department": LONG})):
        for ascii_only in (False, True):  # raw UTF-8 as a browser writes it, and the \uXXXX worst case
            raw = json.dumps({**doc, "seg": seg}, ensure_ascii=ascii_only, separators=(",", ":")).encode()
            sizes[name, ascii_only] = len(pad_plaintext(raw))
    assert set(sizes.values()) == {2048}


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_browser_sends_the_longest_label_in_the_same_padded_length(tmp_path, monkeypatch):
    script = form_tests.NODE.replace("const cfg = { ns: inp.ns,", "const cfg = { seg: inp.seg, ns: inp.ns,")
    assert script != form_tests.NODE
    monkeypatch.setattr(form_tests, "NODE", script)
    sk = bb.private_from_primes(SAFE_P, SAFE_Q)
    der = sk.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    secret = new_secret()
    hpke = X25519PrivateKey.from_private_bytes(secret).public_key().public_bytes_raw()
    cycle = "6f1d1f44-0000-4000-8000-0000000000d1"
    out = form_tests._node(tmp_path, spki=der.hex(), hpke=hpke.hex(), jwk=safe_jwk(), cycle=cycle, seg=LONG,
                           info=bb.ballot_info(cycle, PULSE_TARGET, "pulse").hex(), ns=protocol.namespace(),
                           code=bb.pulse_keyset_code(der, hpke),
                           items=[{"q": q, "score": 10 if s == "nps11" else 5} for q, s in MONTHLY.items()])
    plain = decrypt_answer(secret, cycle, base64.b64decode(out["bodies"][0]["ciphertext"]))
    assert len(plain) == 2048
    assert parse_pulse_answer(plain, questions=MONTHLY, labels=[LONG]).seg == LONG


# --- the job ---
class SegWave(Wave):
    """A closed wave with a frame: `frame` = label -> headcount, `ballots` = (label or None, enps, pride)."""

    def __init__(self, admin, frame, ballots):  # noqa: F811
        self.cid = str(uuid.uuid4())
        self.secret = new_secret()
        self.shares = split_secret(self.secret)[:2]
        self.pub = X25519PrivateKey.from_private_bytes(self.secret).public_key().public_bytes_raw()
        cid, sid, issued = self.cid, uuid.uuid4(), max(sum(frame.values()), len(ballots))
        admin.execute("INSERT INTO cycle (id, name, kind) VALUES (%s, 'TEST wave', 'pulse')", (cid,))
        admin.execute("INSERT INTO pulse_series (id, name, template_code, created_by) VALUES (%s, 's', 't', 'pk')", (sid,))
        admin.execute("INSERT INTO pulse_wave (cycle_id, series_id, wave_no, closes_on, audience_count) "
                      "VALUES (%s, %s, 1, '2030-01-01', %s)", (cid, sid, issued))
        admin.execute("INSERT INTO pulse_wave_question VALUES (%s, 1, 'enps', 'nps11'), (%s, 2, 'pride', 'agree5')", (cid, cid))
        for i in range(issued):
            admin.execute("INSERT INTO pulse_audience (cycle_id, person_key) VALUES (%s, %s)", (cid, f"pk{i}"))
        for label, n in frame.items():
            admin.execute("INSERT INTO pulse_segment_frame VALUES (%s, 'department', %s, %s)", (cid, label, n))
        admin.execute("INSERT INTO cycle_key VALUES (%s, %s, %s)", (cid, self.pub, public_key_fingerprint(self.secret)))
        admin.execute("INSERT INTO published_counts (cycle_id) VALUES (%s)", (cid,))
        admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
        for i in range(issued):
            admin.execute("INSERT INTO pulse_issuance VALUES (%s, %s)", (cid, f"pk{i}"))
        admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
        for label, score, pride in ballots:
            salt = os.urandom(32)
            doc = {"v": 1, "kind": "pulse", "salt": base64.b64encode(salt).decode(), "attempt": 0,
                   "answers": [{"q": "enps", "score": score}, {"q": "pride", "score": pride}],
                   "seg": {} if label is None else {"department": label}}
            admin.execute("INSERT INTO submission (id, cycle_id, target_commit, ciphertext) VALUES (%s, %s, %s, %s)",
                          (uuid.uuid4(), cid, pulse_target_commit(cid, salt),
                           encrypt_answer(self.pub, cid, json.dumps(doc).encode().ljust(2048))))
            admin.execute("INSERT INTO spent_token (cycle_id, token) VALUES (%s, %s)", (cid, uuid.uuid4().bytes))
        admin.execute("INSERT INTO cycle_flushed VALUES (%s)", (cid,))
        admin.execute("INSERT INTO cycle_reshuffled VALUES (%s)", (cid,))


def of(label, n, pride=None):
    """`n` mixed ballots of one label; `pride` answered by the first `pride` of them (default all)."""
    return [(label, (9, 8, 3)[i % 3], None if pride is not None and i >= pride else 3 + i % 2) for i in range(n)]


def rows(admin, cid):  # noqa: F811
    return {r[0]: (r[1], r[2]) for r in admin.execute(
        "SELECT label, shown, payload FROM pulse_result WHERE cycle_id = %s AND dim = 'department'", (cid,))}


@needs_db
def test_job_writes_a_row_for_every_frame_label(admin, agg):  # noqa: F811
    w = SegWave(admin, {"A": 7, "B": 8, "Empty": 3}, of("A", 6) + of("B", 7, pride=2))
    assert job.run(agg, w.cid, w.shares)["rejected"] == 0
    got = rows(admin, w.cid)
    assert got["Empty"] == (False, None) and got["A"][0] and got["B"][0]
    assert got["A"][1] == {"v": 1, "questions": [{"code": "enps", "n": 6, "score": 0}]}  # pride: total hidden (8 < 10)
    assert got["B"][1] == {"v": 1, "questions": [{"code": "enps", "n": 7, "score": 14}]}
    assert left(admin, w.cid)["pulse_audience"] == 0  # the labels go with the roster


@needs_db
def test_job_more_ballots_than_a_headcount_hides_every_department(admin, agg):  # noqa: F811
    w = SegWave(admin, {"A": 5, "B": 8}, of("A", 6) + of("B", 6))
    assert job.run(agg, w.cid, w.shares) == {"received": 12, "rejected": 0, "destroyed": 12, "results": 1}
    assert rows(admin, w.cid) == {"A": (False, None), "B": (False, None)}
    total = admin.execute("SELECT payload FROM pulse_result WHERE cycle_id = %s AND dim = 'total'", (w.cid,)).fetchone()[0]
    assert total["questions"][0]["enps"]["n"] == 12


@needs_db
def test_job_one_uniform_department_in_one_question_hides_every_department(admin, agg):  # noqa: F811
    frame = {"A": 5, "B": 6, "C": 9}
    mixed = of("A", 5) + of("B", 6) + of("C", 9)
    w = SegWave(admin, frame, mixed)
    job.run(agg, w.cid, w.shares)
    assert all(shown for shown, _ in rows(admin, w.cid).values())
    w = SegWave(admin, frame, [(lab, e, 5 if lab == "A" else p) for lab, e, p in mixed])  # A: everyone 5 on `pride` only
    job.run(agg, w.cid, w.shares)
    assert rows(admin, w.cid) == {lab: (False, None) for lab in frame}


@needs_db
def test_job_rejects_a_ballot_without_a_frame_label(admin, agg):  # noqa: F811
    w = SegWave(admin, {"A": 12, "B": 8}, of("A", 11) + of(None, 1))
    assert job.run(agg, w.cid, w.shares)["rejected"] == 1
    w = SegWave(admin, {"A": 12, "B": 8}, of("A", 11) + of("Z", 1))
    assert job.run(agg, w.cid, w.shares)["rejected"] == 1


@needs_db
def test_job_writes_no_department_for_an_abandoned_wave_or_a_hidden_total(admin, agg):  # noqa: F811
    w = SegWave(admin, {"A": 6, "B": 5}, of("A", 5) + of("B", 4))  # 9 answers
    assert job.run(agg, w.cid, w.shares)["results"] == 0
    assert rows(admin, w.cid) == {}
    ballots = [("A", None, None)] * 6 + [("B", None, None)] * 5  # a result, but no question total is shown
    w = SegWave(admin, {"A": 6, "B": 5}, ballots)
    assert job.run(agg, w.cid, w.shares)["results"] == 1
    assert rows(admin, w.cid) == {}


# --- end to end: departments of 6, 5 and 2 ---
EVERYONE = PEOPLE + ["e13@x.test"]
DEPT = dict(zip(EVERYONE, ["Продажі"] * 6 + ["=Дизайн"] * 5 + ["  "] * 2))


@pytest.fixture(scope="module")
def departments(env, admin):  # noqa: F811
    admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, 'Emp 13', 'ek13')", (EVERYONE[12],))
    for email, dept in DEPT.items():
        admin.execute("UPDATE directory SET department = %s WHERE work_email = %s", (dept, email))


def launch(env, monkeypatch, series, segments):  # noqa: F811
    sk = bb.private_from_primes(SAFE_P, SAFE_Q)
    monkeypatch.setattr(bb, "generate_keypair", lambda bits: sk)
    secret = new_secret()
    pub = X25519PrivateKey.from_private_bytes(secret).public_key().public_bytes_raw()

    class Keys:
        hpke_public_key, hpke_fingerprint, wrapped = pub, public_key_fingerprint(secret), []

    with env.connect("surveys_web") as c:
        sid = repo_pulse.create_series(c, series, "monthly", "ek1")
        cid = str(repo_pulse.draft_wave(c, sid, "TEST " + series, repo_pulse.date(2099, 1, 5)))
        repo_pulse.launch_wave(c, cid, PEOPLE[0], [], MASTER, 1024, Keys, segments=segments)
    return cid, split_secret(secret)[:2]


def answer(env, cid, email, label, i):  # noqa: F811
    bal = ballot(env, cid, email)
    salt = os.urandom(32)
    scores = {"enps": (9, 8, 3)[i % 3], "impact": 3 + i % 2, "resources": 2 + i % 3, "voice": 4 - i % 2}
    doc = {"v": 1, "kind": "pulse", "salt": base64.b64encode(salt).decode(), "attempt": 0,
           "answers": [{"q": q, "score": s} for q, s in scores.items()],
           "seg": {} if label is None else {"department": label}}
    ct = encrypt_answer(bal.hpke, cid, json.dumps(doc, ensure_ascii=False).encode().ljust(2048))
    raw = json.dumps({"cycle_id": cid, "reviewee": PULSE_TARGET, "role": "pulse",
                      "salt": base64.b64encode(salt).decode(), "message": base64.b64encode(bal.message).decode(),
                      "signature": base64.b64encode(bal.sig).decode(), "ciphertext": base64.b64encode(ct).decode()})
    assert submit(env, raw) == (200, "stored")
    return scores


@needs_db
def test_wave_with_departments_of_6_5_and_2(env, admin, departments, monkeypatch):  # noqa: F811
    cid, shares = launch(env, monkeypatch, "Dept", True)
    frame = dict(admin.execute("SELECT label, headcount FROM pulse_segment_frame WHERE cycle_id = %s", (cid,)).fetchall())
    assert frame == {"Продажі": 6, "=Дизайн": 5, "Без підрозділу": 2}
    assert sum(frame.values()) == count(admin, "pulse_audience", cid) == 13
    for sql in ("UPDATE pulse_audience SET seg_label = 'x' WHERE cycle_id = %s",
                "UPDATE pulse_segment_frame SET headcount = 99 WHERE cycle_id = %s",
                "DELETE FROM pulse_segment_frame WHERE cycle_id = %s",
                "INSERT INTO pulse_segment_frame VALUES (%s, 'department', 'late', 1)"):
        with pytest.raises(psycopg.Error):
            admin.execute(sql, (cid,))
    page = env.web.get(f"/app/pulse/answer/{cid}", headers={"x-user": PEOPLE[1]}).text  # only their own department
    assert 'id="pf-seg"' in page and "data-seg='" in page and "Продажі" in page and "=Дизайн" not in page

    labels = {e: (DEPT[e].strip() or "Без підрозділу") for e in EVERYONE}
    for i, e in enumerate(EVERYONE):
        answer(env, cid, e, labels[e], i)
    assert close_and_run(env, cid, shares, admin) == {"received": 13, "rejected": 0, "destroyed": 13, "results": 1}
    assert count(admin, "pulse_audience", cid) == 0

    with env.connect("surveys_web") as c:
        got = dict(repo_pulse.segment_results(c, cid))
    assert set(got) == set(frame) and set(got["Продажі"]) == set(MONTHLY)
    assert got["=Дизайн"] == {} and got["Без підрозділу"] == {}  # 2 hidden answers: the group of 5 goes with them

    page = env.web.get(f"/app/pulse/waves/{cid}/results", headers=ADM).text
    table = page[page.index('id="by-department"'):]
    for label in ("=Дизайн", "Без підрозділу"):
        found = re.findall(rf"<tr><td>{label}</td>(.*?)</tr>", table)
        assert len(found) == 4 and set(found) == {'<td colspan="2" class="muted">приховано</td>'}
    n, score = got["Продажі"]["enps"]
    assert f"<tr><td>Продажі</td><td>{n}</td><td>{score}</td></tr>" in table

    text = env.web.get(f"/app/pulse/waves/{cid}/results.csv", headers=ADM).text
    by_dept = list(csv.reader(io.StringIO(text.split("\n\n")[1])))
    assert by_dept[0] == ["wave_no", "question", "department", "n", "score"] and len(by_dept) == 13
    assert ["1", "enps", "'=Дизайн", "приховано", ""] in by_dept  # never read as a formula
    assert ["1", "enps", "Без підрозділу", "приховано", ""] in by_dept
    assert ["1", "enps", "Продажі", str(n), str(score)] in by_dept


@needs_db
def test_wave_launched_with_the_setting_off_has_no_frame_and_the_same_result(env, admin, departments, monkeypatch):  # noqa: F811
    cid, shares = launch(env, monkeypatch, "Off", False)
    assert count(admin, "pulse_segment_frame", cid) == 0
    assert admin.execute("SELECT count(seg_label) FROM pulse_audience WHERE cycle_id = %s", (cid,)).fetchone()[0] == 0
    page = env.web.get(f"/app/pulse/answer/{cid}", headers={"x-user": PEOPLE[1]}).text
    assert "data-seg" not in page and "pf-seg" not in page and "немає сегментів" in page
    sent = [answer(env, cid, e, None, i) for i, e in enumerate(EVERYONE[:12])]
    assert close_and_run(env, cid, shares, admin)["rejected"] == 0
    stored = admin.execute("SELECT dim, payload FROM pulse_result WHERE cycle_id = %s", (cid,)).fetchall()
    assert [r[0] for r in stored] == ["total"]
    assert repo_pulse.wave_result_from_payload(stored[0][1]) == aggregate_wave(sent, MONTHLY)
    page = env.web.get(f"/app/pulse/waves/{cid}/results", headers=ADM).text
    assert "by-department" not in page and "Сегментів і вільного тексту" in page
    assert "department" not in env.web.get(f"/app/pulse/waves/{cid}/results.csv", headers=ADM).text


@needs_db
@pytest.mark.parametrize("setting,labels", [("1", 3), ("", 0)])
def test_the_launch_screen_follows_the_setting(env, admin, departments, monkeypatch, setting, labels):  # noqa: F811
    monkeypatch.setenv("SURVEYS_PULSE_SEGMENTS", setting)
    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="s" * 32)
    app.state.test_keys = True

    def get_conn():
        with env.connect("surveys_web") as c:
            yield c

    pulse_admin.register(app, repo_web, get_conn, lambda: ADM["x-user"], True, MASTER, bits=512, connect=lambda: env.connect("surveys_web"))
    with env.connect("surveys_web") as c:
        sid = repo_pulse.create_series(c, "Screen" + setting, "monthly", "ek1")
        cid = str(repo_pulse.draft_wave(c, sid, "TEST screen" + setting, repo_pulse.date(2099, 1, 5)))
    r = TestClient(app, follow_redirects=False).post(f"/app/pulse/waves/{cid}/launch", data={"test_keys": "1"})
    assert r.status_code == 303
    assert count(admin, "pulse_segment_frame", cid) == labels
