"""One breakdown dimension per wave (department, location, length of service) and the one open question: the rules, the one
ballot size, the database guards and one wave end to end. Database tests need VEILBACK_TEST_PG_ADMIN_URL."""
import base64
import csv
import io
import json
import os
import shutil
from datetime import date

import psycopg
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

import test_pulse_form as form_tests
from test_pulse_e2e import (  # noqa: F401  (env: the wired web app and relay)
    ADM, MASTER, PEOPLE, PULSE_TARGET, ballot, close_and_run, count, env, submit)
from test_pulse_migrations import ADMIN_URL, admin, dbname  # noqa: F401  (one fresh database per module)
from test_surveys_ballot import SAFE_P, SAFE_Q, safe_jwk
from veilback.core import blind_ballot as bb
from veilback.core import protocol
from veilback.core.directory import build_places, tenure_band
from veilback.core.hpke import decrypt_answer, encrypt_answer
from veilback.core.pulse_aggregate import open_texts
from veilback.core.pulse_schema import (
    MAX_TEXT_CHARS, TEXT_PAD_BYTES, PulseSchemaError, parse_pulse_answer)
from veilback.core.shamir import new_secret, public_key_fingerprint, split_secret
from veilback.jobs.directory_sync import sync_directory
from veilback.web import repo_pulse, repo_web
from veilback.web.screens import pulse_admin

needs_db = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")
TODAY = date(2026, 12, 22)
QS = {"enps": "nps11", "open": "text"}
# the worst a browser can send: every character becomes six bytes of JSON; then ordinary two-byte text
LONGEST = ("\x01" * MAX_TEXT_CHARS, "Ї" * MAX_TEXT_CHARS, "😀" * (MAX_TEXT_CHARS // 2))


def doc(**kw):
    return {"v": 1, "kind": "pulse", "salt": base64.b64encode(bytes(32)).decode(), "attempt": 0,
            "answers": [{"q": "enps", "score": 9}], "seg": {}, "text": None, **kw}


def parse(d, **kw):
    return parse_pulse_answer(json.dumps(d).encode(), questions=kw.pop("questions", QS), **kw)


def test_the_open_answer_and_the_dimension_are_strict():
    assert parse(doc(text="Добре")).text == "Добре" and parse(doc()).text is None
    assert parse(doc(seg={"location": "Львів"}), labels=["Львів"], dim="location").seg == "Львів"
    no_text = {k: v for k, v in doc().items() if k != "text"}
    assert parse(no_text, questions={"enps": "nps11"}).text is None
    for bad, kw in ((no_text, {}), (doc(), {"questions": {"enps": "nps11"}}), (doc(text=5), {}),
                    (doc(text="x" * (MAX_TEXT_CHARS + 1)), {}), (doc(answers=[{"q": "open", "score": 5}]), {}),
                    (doc(seg={"department": "Львів"}), {"labels": ["Львів"], "dim": "location"})):
        with pytest.raises(PulseSchemaError):
            parse(bad, **kw)


def test_open_texts_need_ten_writers_and_are_cleaned_and_shuffled():
    texts = [f"думка {i}" for i in range(10)]
    assert open_texts(texts[:9] + [None, "  \u200b ", "\x00"]) is None

    class Reverse:
        shuffle = staticmethod(list.reverse)

    assert open_texts([*texts, None], rng=Reverse) == texts[::-1]
    assert open_texts(["a\x00\ud800  b\n\nc"] * 10) == ["a b c"] * 10  # nothing the database would refuse
    with pytest.raises(ValueError):
        open_texts(texts, k_total=9)


def test_length_of_service_is_a_band_and_a_place_is_read_from_the_record():
    cases = {"23-Dec-2025": "до 1 року", "22-Dec-2025": "1-3 роки", "2023-12-23": "1-3 роки", "22.12.2023": "3-5 років",
             "22/12/2021": "понад 5 років", "24-12-2025": "до 1 року", "22-12-2025": "1-3 роки", "23-Dec-2026": None, "soon": None, "": None, None: None}
    assert {k: tenure_band(k, TODAY) for k in cases} == cases
    base = {"Employeestatus": "Active", "Zoho_ID": 1, "EmailID": "A@x.test"}
    assert build_places([{**base, "LocationName": " Lviv ", "Dateofjoining": "01-Feb-2020"}], today=TODAY) == {
        "a@x.test": ("Lviv", "понад 5 років")}
    assert build_places([{**base, "Location": "Kyiv"}], today=TODAY) == {"a@x.test": ("Kyiv", None)}


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_every_answer_of_a_wave_with_an_open_question_has_one_size(tmp_path, monkeypatch):
    script = form_tests.NODE.replace("const cfg = { ns: inp.ns,",
                                     "const cfg = { seg: inp.seg, dim: 'location', open: true, text: inp.text, ns: inp.ns,")
    assert script != form_tests.NODE
    monkeypatch.setattr(form_tests, "NODE", script)
    sk = bb.private_from_primes(SAFE_P, SAFE_Q)
    der = sk.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    secret = new_secret()
    hpke = X25519PrivateKey.from_private_bytes(secret).public_key().public_bytes_raw()
    cycle, label = "6f1d1f44-0000-4000-8000-0000000000d2", "Ї" * 200
    questions = {"enps": "nps11", "impact": "agree5", "resources": "agree5", "voice": "agree5", "open": "text"}
    sizes = set()
    for text in (None, "ok", *LONGEST):
        out = form_tests._node(tmp_path, spki=der.hex(), hpke=hpke.hex(), jwk=safe_jwk(), cycle=cycle, seg=label, text=text,
                               info=bb.ballot_info(cycle, PULSE_TARGET, "pulse").hex(), ns=protocol.namespace(),
                               code=bb.pulse_keyset_code(der, hpke),
                               items=[{"q": q, "score": 10 if s == "nps11" else 5} for q, s in questions.items() if s != "text"])
        ct = base64.b64decode(out["bodies"][0]["ciphertext"])
        plain = decrypt_answer(secret, cycle, ct)
        sizes.add((len(plain), len(ct)))
        parsed = parse_pulse_answer(plain, questions=questions, labels=[label], dim="location")
        assert (parsed.text, parsed.seg) == (text, label)
    assert len(sizes) == 1 and next(iter(sizes))[0] == TEXT_PAD_BYTES


# --- on the database ---
LVIV, KYIV = "Львів", "=Київ"
ANSWERS = [f"Думка номер {i}" for i in range(9)] + ["=1+1", None, None]


@needs_db
def test_the_directory_copy_carries_location_and_band(dbname, admin):  # noqa: F811
    records = [{"EmailID": "z@x.test", "Employeestatus": "Active", "Full_Name_EN": "Zed", "Zoho_ID": 7,
                "LocationName": "Lviv", "Dateofjoining": "01-Jan-2024"},
               {"EmailID": "y@x.test", "Employeestatus": "Active", "Full_Name_EN": "Why", "Zoho_ID": 8}]
    url = psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname)
    with psycopg.connect(url, row_factory=psycopg.rows.dict_row, autocommit=True) as c:
        c.execute("SET ROLE surveys_sync")
        with c.transaction(force_rollback=True):  # leave the module's directory to the other tests
            sync_directory(c, records, today=TODAY)
            got = {r["work_email"]: (r["location"], r["tenure_band"]) for r in c.execute("SELECT * FROM directory")}
    assert got == {"z@x.test": ("Lviv", "1-3 роки"), "y@x.test": (None, None)}


def answer(env, cid, email, label, text, i):  # noqa: F811
    bal, salt = ballot(env, cid, email), os.urandom(32)
    scores = {"enps": (9, 8, 3)[i % 3], "impact": 3 + i % 2, "resources": 3 + i % 2, "voice": 3 + i % 2}
    d = {"v": 1, "kind": "pulse", "salt": base64.b64encode(salt).decode(), "attempt": 0,
         "answers": [{"q": q, "score": s} for q, s in scores.items()], "seg": {"location": label}, "text": text}
    ct = encrypt_answer(bal.hpke, cid, json.dumps(d, ensure_ascii=False).encode().ljust(TEXT_PAD_BYTES))
    raw = json.dumps({"cycle_id": cid, "reviewee": PULSE_TARGET, "role": "pulse",
                      "salt": base64.b64encode(salt).decode(), "message": base64.b64encode(bal.message).decode(),
                      "signature": base64.b64encode(bal.sig).decode(), "ciphertext": base64.b64encode(ct).decode()})
    assert submit(env, raw) == (200, "stored")


@needs_db
def test_a_wave_by_location_with_an_open_question_end_to_end(env, admin, monkeypatch):  # noqa: F811
    for i, e in enumerate(PEOPLE):
        admin.execute("UPDATE directory SET location = %s, department = 'D' WHERE work_email = %s",
                      (LVIV if i < 6 else KYIV if i < 11 else None, e))
    sk = bb.private_from_primes(SAFE_P, SAFE_Q)
    monkeypatch.setattr(bb, "generate_keypair", lambda bits: sk)
    secret = new_secret()

    class Keys:
        hpke_public_key = X25519PrivateKey.from_private_bytes(secret).public_key().public_bytes_raw()
        hpke_fingerprint, wrapped = public_key_fingerprint(secret), []

    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="s" * 32)

    def get_conn():
        with env.connect("surveys_web") as c:
            yield c

    pulse_admin.register(app, repo_web, get_conn, lambda request=None, conn=None: ADM["x-user"], True, MASTER, bits=512, segments=True, connect=lambda: env.connect("surveys_web"))
    screens = TestClient(app, follow_redirects=False)
    with env.connect("surveys_web") as c:
        sid = str(repo_pulse.create_series(c, "Places", "monthly", "ek1"))
    csrf = screens.get(f"/app/pulse/series/{sid}").text.split('name="csrf" value="')[1].split('"')[0]
    r = screens.post(f"/app/pulse/series/{sid}/waves", data={"csrf": csrf, "name": "TEST places", "closes_on": "2099-01-05",
                                                             "dimension": "location", "open_question": "1"})
    assert r.status_code == 303
    cid = r.headers["location"].rsplit("/", 1)[1]
    with env.connect("surveys_web") as c:
        repo_pulse.launch_wave(c, cid, PEOPLE[0], [], MASTER, 1024, Keys, segments=True)

    frame = {r[0]: (r[1], r[2]) for r in admin.execute(
        "SELECT label, dim, headcount FROM pulse_segment_frame WHERE cycle_id = %s", (cid,))}
    assert frame == {LVIV: ("location", 6), KYIV: ("location", 5), "Не вказано": ("location", 1)}
    form = env.web.get(f"/app/pulse/answer/{cid}", headers={"x-user": PEOPLE[1]}).text
    assert 'data-dim="location"' in form and "Ваша локація" in form and 'id="pf-text"' in form and "видати автора" in form

    labels = [LVIV] * 6 + [KYIV] * 5 + ["Не вказано"]
    for i, e in enumerate(PEOPLE):
        answer(env, cid, e, labels[i], ANSWERS[i], i)
    assert close_and_run(env, cid, split_secret(secret)[:2], admin)["rejected"] == 0
    assert count(admin, "submission", cid) == 0

    page = screens.get(f"/app/pulse/waves/{cid}/results").text
    assert "За локацією" in page and "Думка номер 3" in page and "Відповідей: 10." in page
    text = screens.get(f"/app/pulse/waves/{cid}/results.csv").text
    _, by_place, written = text.split("\n\n")
    assert by_place.splitlines()[0] == "wave_no,question,location,n,score"
    rows = list(csv.reader(io.StringIO(written)))
    assert rows[0] == ["wave_no", "open_answer"] and sorted(r[1] for r in rows[1:]) == sorted(["'=1+1", *ANSWERS[:9]])
    with env.connect("surveys_web") as c:
        by_label = dict(repo_pulse.segment_results(c, cid))
        assert len(repo_pulse.open_answers(c, cid)) == 10
    assert set(by_label) == set(frame) and by_label["Не вказано"] == {}


@needs_db
def test_a_wave_keeps_to_the_dimension_it_was_created_with(env, admin, monkeypatch):  # noqa: F811
    with env.connect("surveys_web") as c:
        sid = repo_pulse.create_series(c, "None", "enps", "ek1")
        cid = str(repo_pulse.draft_wave(c, sid, "TEST none", date(2099, 1, 5), dimension="none"))
        with pytest.raises(repo_pulse.Refused):
            repo_pulse.draft_wave(c, repo_pulse.create_series(c, "Bad", "enps", "ek1"), "TEST bad", date(2099, 1, 5),
                                  dimension="age")
    monkeypatch.setattr(bb, "generate_keypair", lambda bits: bb.private_from_primes(SAFE_P, SAFE_Q))

    class Keys:
        hpke_public_key, hpke_fingerprint, wrapped = bytes(32), "0" * 64, []

    admin.execute("INSERT INTO pulse_segment_frame VALUES (%s, 'location', 'x', 1)", (cid,))  # not the chosen one
    with pytest.raises(psycopg.errors.RaiseException, match="one dimension"):
        admin.execute("INSERT INTO pulse_segment_frame VALUES (%s, 'department', 'D', 1)", (cid,))
    with env.connect("surveys_web") as c:
        with pytest.raises(psycopg.errors.RaiseException, match="created with"):
            repo_pulse.launch_wave(c, cid, PEOPLE[0], [], MASTER, 1024, Keys, segments=True)
        admin.execute("DELETE FROM pulse_segment_frame WHERE cycle_id = %s", (cid,))
        repo_pulse.launch_wave(c, cid, PEOPLE[0], [], MASTER, 1024, Keys, segments=True)
    assert count(admin, "pulse_segment_frame", cid) == 0


@needs_db
@pytest.mark.parametrize("data", [{"dimension": "location"}, {"open_question": "1"}])
@pytest.mark.parametrize("test_mode,segments", [(False, True), (True, False)])
def test_the_new_options_are_refused_in_real_mode_and_the_breakdown_when_off(env, admin, data, test_mode, segments):  # noqa: F811
    real = not test_mode
    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="s" * 32)

    def get_conn():
        with env.connect("surveys_web") as c:
            yield c

    pulse_admin.register(app, repo_web, get_conn, lambda request=None, conn=None: ADM["x-user"], test_mode, MASTER, bits=512, segments=segments,
                         connect=lambda: env.connect("surveys_web"))
    web = TestClient(app, follow_redirects=False)
    with env.connect("surveys_web") as c:
        sid = str(repo_pulse.create_series(c, f"Refused {real} {next(iter(data))}", "enps", "ek1"))
    page = web.get(f"/app/pulse/series/{sid}").text
    assert ('name="open_question"' in page) is test_mode and 'name="dimension"' not in page
    csrf = page.split('name="csrf" value="')[1].split('"')[0]
    r = web.post(f"/app/pulse/series/{sid}/waves", data={"csrf": csrf, "name": "TEST r", "closes_on": "2099-01-05", **data})
    allowed = test_mode and "open_question" in data  # the open question needs no breakdown setting
    assert r.status_code == (303 if allowed else 409)
    assert admin.execute("SELECT count(*) FROM pulse_wave WHERE series_id = %s", (sid,)).fetchone()[0] == int(allowed)
