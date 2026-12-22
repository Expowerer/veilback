"""Pulse web lane (slice 1) on a real throwaway Postgres: set VEILBACK_TEST_PG_ADMIN_URL (skipped without it). The screens run
in a bare FastAPI app as the `surveys_web` role against the migrated schema; the sign-in is a stub header (the real sign-in
is tested elsewhere). The pulse ballot / submit path is NOT here: it needs a core change (see screens/pulse.py)."""
import contextlib
import csv
import dataclasses
import hashlib
import io
import json
import os

import psycopg
import pytest
from cryptography.fernet import Fernet
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
from starlette.middleware.sessions import SessionMiddleware

from test_pulse_migrations import ADMIN_URL, admin, dbname  # noqa: F401  (module fixtures: one fresh database per module)
from veilback.core.pulse_aggregate import aggregate_wave
from veilback.web import holders, repo_pulse, repo_web
from veilback.web.screens import pulse, pulse_admin

pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")
MASTER = Fernet.generate_key().decode()
PEOPLE = [f"p{i:02d}@x.test" for i in range(1, 13)]  # p01-p03 hold keys, the other nine do not; "Person NN"
QUESTIONS = {"enps": "nps11", "impact": "agree5"}


@pytest.fixture(scope="module")
def seeded(admin):  # noqa: F811
    for i, e in enumerate(PEOPLE, 1):
        admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, %s, %s)", (e, f"Person {i:02d}", f"pk{i}"))
    admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES ('admin@x.test', 'Boss Admin', 'pk-admin'), ('hr@x.test', 'Hera HR', 'pk-hr')")
    admin.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES ('admin@x.test', 'surveys_admin', 'pk-admin'), ('hr@x.test', 'surveys_hr', 'pk-hr')")
    for e in PEOPLE[:3]:
        pub = os.urandom(32)
        fp = hashlib.sha256(pub).hexdigest()
        admin.execute("INSERT INTO holder_key (email, public_key, fingerprint, verified_at, mac, retire_hash) VALUES (%s, %s, %s, now(), %s, %s)",
                      (e, pub, fp, holders.key_mac(MASTER, e, fp, pub), hashlib.sha256(holders.retire_proof(MASTER, e, fp)).digest()))


def make_client(dbname, mode="test", real_launch=False):
    url = psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname)

    @contextlib.contextmanager
    def connect():
        with psycopg.connect(url, row_factory=dict_row, autocommit=True) as c:
            c.execute("SET ROLE surveys_web")
            yield c

    def get_conn():
        with connect() as c:
            yield c

    def signed_in_email(request: Request, conn=Depends(get_conn)):
        if not request.headers.get("x-user"):
            raise HTTPException(status_code=401)
        return request.headers["x-user"]

    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="s" * 32)
    pulse.register(app, repo_web, get_conn, signed_in_email, mode == "test")
    pulse_admin.register(app, repo_web, get_conn, signed_in_email, mode == "test", MASTER, mode == "dev", real_launch, bits=512)
    return TestClient(app, follow_redirects=False), connect


@pytest.fixture
def web(dbname, seeded):  # noqa: F811
    return make_client(dbname)


def draft(c, name="TEST wave", days_ahead=30):
    sid = c.post("/app/pulse/series", data={"name": "Monthly", "template": "monthly"}, headers=ADM).headers["location"].rsplit("/", 1)[1]
    return sid, c.post(f"/app/pulse/series/{sid}/waves", data={"name": name, "closes_on": "2099-01-05"}, headers=ADM)


ADM, HR, EMP = {"x-user": "admin@x.test"}, {"x-user": "hr@x.test"}, {"x-user": "p05@x.test"}
HOLDERS = {"holder1": PEOPLE[0], "holder2": PEOPLE[1], "holder3": PEOPLE[2]}


def launched(admin):  # the wave the first test launched
    return admin.execute("SELECT id FROM cycle WHERE name = 'TEST w' AND status IN ('launched', 'closed')").fetchone()[0]


def wave_id(resp):
    return resp.headers["location"].rsplit("/", 1)[1]


def test_launch_is_one_transaction_with_the_guard_and_the_360_holder_rules(web, admin):  # noqa: F811
    c, connect = web
    # P19: a close date under 3 working days ahead is refused; P6 needs the draft to be the only open wave
    sid = wave_id(c.post("/app/pulse/series", data={"name": "S", "template": "enps"}, headers=ADM))
    assert c.post(f"/app/pulse/series/{sid}/waves", data={"name": "TEST w", "closes_on": "2000-01-01"}, headers=ADM).status_code == 400
    cid = wave_id(c.post(f"/app/pulse/series/{sid}/waves", data={"name": "no test prefix", "closes_on": "2099-01-05"}, headers=ADM))
    assert c.post(f"/app/pulse/series/{sid}/waves", data={"name": "TEST 2", "closes_on": "2099-01-05"}, headers=ADM).status_code == 409
    # test mode: the wave needs a TEST name; two holders are not enough; an admin may not hold a key
    assert c.post(f"/app/pulse/waves/{cid}/launch", data=HOLDERS, headers=ADM).status_code == 409
    admin.execute("UPDATE cycle SET name = 'TEST w' WHERE id = %s", (cid,))
    assert c.post(f"/app/pulse/waves/{cid}/launch", data={**HOLDERS, "holder3": ""}, headers=ADM).status_code == 400
    assert admin.execute("SELECT count(*) FROM pulse_audience WHERE cycle_id = %s", (cid,)).fetchone()[0] == 0
    r = c.post(f"/app/pulse/waves/{cid}/launch", data=HOLDERS, headers=ADM)
    assert r.status_code == 303
    st = admin.execute("SELECT status, (SELECT audience_count FROM pulse_wave WHERE cycle_id = c.id), "
                       "(SELECT count(*) FROM pulse_audience WHERE cycle_id = c.id), "
                       "(SELECT string_agg(role, ',') FROM cycle_role_key WHERE cycle_id = c.id), "
                       "(SELECT count(*) FROM wrapped_share WHERE cycle_id = c.id) FROM cycle c WHERE id = %s", (cid,)).fetchone()
    assert st == ("launched", 14, 14, "pulse", 3)  # the whole directory by person key, one pulse key, 3 shares
    assert c.post(f"/app/pulse/waves/{cid}/launch", data=HOLDERS, headers=ADM).status_code == 303  # second click: no second launch
    assert admin.execute("SELECT count(*) FROM wrapped_share WHERE cycle_id = %s", (cid,)).fetchone()[0] == 3


def test_real_mode_refuses_the_launch_unless_the_setting_is_on(dbname, seeded, admin):  # noqa: F811
    off, _ = make_client(dbname, "real")
    cid = wave_id(draft(off, "any name")[1])
    r = off.post(f"/app/pulse/waves/{cid}/launch", data=HOLDERS, headers=ADM)
    assert r.status_code == 409 and pulse_admin.REAL_OFF in r.text
    assert admin.execute("SELECT status FROM cycle WHERE id = %s", (cid,)).fetchone()[0] == "draft"
    on, _ = make_client(dbname, "real", real_launch=True)
    assert on.post(f"/app/pulse/waves/{cid}/launch", data=HOLDERS, headers=ADM).status_code == 303
    assert admin.execute("SELECT status FROM cycle WHERE id = %s", (cid,)).fetchone()[0] == "launched"


def test_one_issuance_per_person_and_nobody_outside_the_audience(web, admin):  # noqa: F811
    _, connect = web
    cid = launched(admin)
    admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES ('late@x.test', 'Late Joiner', 'pk-late')")
    with connect() as conn:
        key = repo_pulse.person_key(conn, "p05@x.test")
        assert repo_pulse.claim_issuance(conn, cid, key, b"\x01" * 32) is True
        assert repo_pulse.claim_issuance(conn, cid, key, b"\x02" * 32) is False  # P21: no re-issue, the first row stands
        row = admin.execute("SELECT blinded_hash FROM pulse_issuance WHERE cycle_id = %s AND person_key = %s", (cid, key))
        assert [bytes(r[0]) for r in row] == [b"\x01" * 32]
        assert repo_pulse.claim_issuance(conn, cid, "pk-late", b"\x01" * 32) is False  # joined after the audience froze
        mine = [w for w in repo_pulse.my_waves(conn, "p05@x.test") if w["cycle_id"] == cid]
        assert [w["issued"] for w in mine] == [True] and repo_pulse.my_waves(conn, "late@x.test") == []


def prepare_result(admin, cid, shown_impact=False):
    """Close the wave and write the aggregate job's rows by hand: a total cell with eNPS shown and one hidden question."""
    admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
    subs = [{"enps": s, "impact": 4 if shown_impact else None} for s in (10, 9, 9, 8, 7, 6, 10, 3, 9, 9, 8, 10)]
    res = aggregate_wave(subs, QUESTIONS, k_total=10)
    admin.execute("INSERT INTO pulse_result (cycle_id, dim, label, shown, payload) VALUES (%s, 'total', 'total', true, %s)",
                  (cid, json.dumps(dataclasses.asdict(res))))
    admin.execute("UPDATE published_counts SET received = 12, issued = 12, destroyed = 12 WHERE cycle_id = %s", (cid,))
    return res


def test_the_issued_label_never_steps_by_one_ballot_while_the_wave_is_open():
    def label(n, status="launched", total=300):
        return pulse_admin.issued_label({"issued_live": n, "audience_count": total, "status": status})
    assert [label(n) for n in (0, 1, 2, 148, 150, 299, 300)] == ["0%", "1-49%", "1-49%", "1-49%", "50-99%", "50-99%", "100%"]
    assert label(149, "closed") == "149" and label(0, total=None) == "0%"


def test_results_are_409_until_aggregation_then_page_and_csv_show_the_same_cells(web, admin):  # noqa: F811
    c, _ = web
    cid = launched(admin)
    for path in ("results", "results.csv"):
        assert c.get(f"/app/pulse/waves/{cid}/{path}", headers=HR).status_code == 409  # open
    live = c.get(f"/app/pulse/waves/{cid}", headers=HR).text
    assert "видано бюлетенів: 1-49%<" in live and "отримано відповідей" not in live  # N8: a coarse band; no result yet
    assert c.post(f"/app/pulse/waves/{cid}/close", headers=ADM).status_code == 303
    assert "видано бюлетенів: 1<" in c.get(f"/app/pulse/waves/{cid}", headers=HR).text  # exact only after close
    assert c.get(f"/app/pulse/waves/{cid}/results", headers=HR).status_code == 409  # closed, not aggregated (P18)
    res = prepare_result(admin, cid)
    page = c.get(f"/app/pulse/waves/{cid}/results", headers=HR)
    rows = list(csv.reader(io.StringIO(c.get(f"/app/pulse/waves/{cid}/results.csv", headers=ADM).text)))
    cells = [(q, m, str(v)) for q, m, v in repo_pulse.shown_cells(repo_pulse.wave_result_from_payload(json.loads(json.dumps(dataclasses.asdict(res)))))]
    assert rows[0] == ["wave_no", "question", "metric", "value"] and [tuple(r[1:]) for r in rows[1:]] == cells
    assert ("impact", "n", "0") not in cells and all(q != "impact" for q, _, _ in cells)  # the hidden question: no cell at all
    assert page.status_code == 200 and "недостатньо відповідей" in page.text and f">{res.questions[0].enps.score}<" in page.text
    # the series trend carries the one wave with a shown cell (P2)
    sid = admin.execute("SELECT series_id FROM pulse_wave WHERE cycle_id = %s", (cid,)).fetchone()[0]
    assert "хвиля 1" in c.get(f"/app/pulse/series/{sid}", headers=HR).text


def test_roles_and_no_page_names_a_person(web, admin):  # noqa: F811
    c, _ = web
    cid = launched(admin)
    sid = admin.execute("SELECT series_id FROM pulse_wave WHERE cycle_id = %s", (cid,)).fetchone()[0]
    admin_gets = ["/app/pulse/new", f"/app/pulse/series/{sid}", f"/app/pulse/waves/{cid}", f"/app/pulse/waves/{cid}/results",
                  f"/app/pulse/waves/{cid}/results.csv", "/app/pulse/results"]
    for path in admin_gets:
        assert c.get(path, headers=EMP).status_code == 403 and c.get(path).status_code == 401
    assert c.get("/app/pulse/new", headers=HR).status_code == 403  # the builder is admin only; HR reads
    for path, data in ((f"/app/pulse/waves/{cid}/close", {}), (f"/app/pulse/waves/{cid}/launch", HOLDERS), ("/app/pulse/series", {"name": "x", "template": "enps"})):
        assert c.post(path, data=data, headers=HR).status_code == 403 and c.post(path, data=data, headers=EMP).status_code == 403
    for path in admin_gets[1:] + ["/app/pulse"]:
        for who in (ADM, HR, EMP):
            if path == "/app/pulse" or (who is not EMP and path != "/app/pulse/new"):
                text = c.get(path, headers=who).text
                others = [e for e in PEOPLE + ["admin@x.test", "hr@x.test", "late@x.test"] if e != who["x-user"]]
                assert not [n for n in ["Person 0", "Person 1", "Boss Admin", "Hera HR", "Late Joiner"] + others if n in text]  # no names, no addresses
