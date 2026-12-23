"""Changes after publication (Q5): only a recalibration, a new report version with a mandatory reason, no un-publish.
The pure rules and route gates run everywhere; the database tier (0051 on top of the 0028/0031/0042 guards) runs only
when VEILBACK_TEST_PG_DSN names a throwaway Postgres superuser DSN (it creates and drops its own database). The 0050
column `cycle.report_access_level` comes from migration 0050."""
import contextlib
import dataclasses
import os
import re
import uuid

import pytest
from fastapi.testclient import TestClient

from veilback.web import repo_calibrate, web
from veilback.core import cycle_kind
from veilback.web.screens import results
from veilback.web.screens.report import access
from veilback.web.web import create_app
from sealed import opened, sealed
from test_surveys_web_shell import SETTINGS, repo  # noqa: F401  (fixture)

CID = uuid.uuid4()
LOCKED = {"reviewee": "a@x.test", "name": "A", "calc_value": "4.0", "calibrated": None, "locked": True}


def parse(form, **kw):
    return results.parse_calibration(form, [{**LOCKED, **kw}])


def test_recalibration_always_needs_a_reason_and_blank_or_same_is_untouched():  # rule: V3, Q5
    assert parse({"c:a@x.test": "3.5", "w:a@x.test": "ріст"}) == [("a@x.test", results.Decimal("3.5"), "ріст")]
    with pytest.raises(ValueError):
        parse({"c:a@x.test": "3.5"})  # no reason
    with pytest.raises(ValueError):
        parse({"c:a@x.test": "3.5", "w:a@x.test": "x" * 201})
    assert parse({"c:a@x.test": ""}) == []  # blank never silently clears a published calibration
    assert parse({"c:a@x.test": "4.0"}) == []  # equal to the calculated value, nothing calibrated: no change
    assert parse({"c:a@x.test": "3.5", "w:a@x.test": "x"}, calibrated="3.5") == []  # same as the current version
    assert parse({"c:a@x.test": "4.0", "w:a@x.test": "повернули"}, calibrated="3.5") == [("a@x.test", None, "повернули")]
    with pytest.raises(ValueError):
        parse({"c:a@x.test": "4.0"}, calibrated="3.5")  # back to calculated is a change too: reason needed


def test_gates_released_cycle_allows_recalibration_but_not_release():  # rule: V1, V6, V3
    cycle = {"name": "TEST a", "status": "released", "real_run": False}
    assert results.cal_write_off({"surveys_hr"}, cycle, "test") is None
    assert results.write_off({"surveys_hr"}, cycle, "test") is not None  # no second release, no un-publish
    assert results.cal_write_off({"surveys_hr"}, cycle, "real") == cycle_kind.NOT_A_REAL_CYCLE  # a TEST name admits nothing
    assert results.cal_write_off({"surveys_hr"}, {**cycle, "status": "open"}, "test") is not None


@pytest.fixture
def test_client(repo, monkeypatch):
    monkeypatch.setattr(web, "list_test_users", lambda conn: [{"work_email": "ann@x.test", "display_name": "Ann"}])
    app = create_app(dataclasses.replace(SETTINGS, test_mode=True, manual_scores=True), connect=contextlib.nullcontext, repo=repo)
    c = TestClient(app, base_url="http://localhost", follow_redirects=False)
    c.post("/app/test-login", data={"email": "ann@x.test", "csrf": _csrf(c)})
    repo.scopes["ann@x.test"] = {"surveys_hr"}
    return c


def _csrf(c):
    return re.search(r'name="csrf" value="([^"]+)"', c.get("/app/login").text).group(1)


def test_calibrate_route_on_a_released_cycle_saves_a_new_version_but_release_stays_refused(test_client, monkeypatch):
    monkeypatch.setattr(repo_calibrate, "get_cycle", lambda conn, cid: {"id": CID, "name": "TEST x", "status": "released", "real_run": False})
    state = {"a@x.test": {"released_at": 1, "payload": {"total": {"average": {"shown": True, "mean": 4.0}}},
                          "calibrated": None}}
    monkeypatch.setattr(repo_calibrate, "list_state", lambda conn, cid: state)
    monkeypatch.setattr(results, "result_cycles", lambda conn: [])  # the switcher: nothing to list on a fake connection
    monkeypatch.setattr(results, "latest_cycle", lambda conn, cid=None: {"id": CID, "name": "TEST x", "status": "released", "real_run": False})
    monkeypatch.setattr(results, "load", lambda conn, cid: ([], []))
    monkeypatch.setattr(results, "load_unanswered", lambda conn, cid: [])
    saved = []
    monkeypatch.setattr(repo_calibrate, "save_calibration", lambda conn, cid, actor, items: saved.append(items))
    data = {"csrf": _csrf(test_client), "cycle": str(CID), "c:a@x.test": "3.5", "w:a@x.test": "ріст"}
    assert test_client.post("/app/results/calibrate", data=data).status_code == 303
    assert saved == [[("a@x.test", results.Decimal("3.5"), "ріст")]]
    r = test_client.post("/app/results/calibrate", data={**data, "w:a@x.test": ""})
    assert r.status_code in (400, 409) and len(saved) == 1  # no reason: refused, nothing saved
    for path in ("release", "access"):
        assert test_client.post(f"/app/results/{path}", data={**data, "all": "1", "reviewee": "a@x.test", "manager": "m@x.test"}
                                ).status_code == 409


@pytest.mark.parametrize("level,view,hr,mgr,hr_c", [
    ("share", "full", True, True, True), ("full", "full", True, True, True), ("share", "summary", False, False, False),
    ("view", "full", True, False, False), ("surprise", "full", True, False, False)])
def test_access_level_only_narrows_manager_and_hr_comments(level, view, hr, mgr, hr_c):  # rule: R2, R3
    assert access(False, True, set(), view, hr, level) == {"comments": mgr}
    assert access(False, False, {"surveys_hr"}, view, hr, level) == {"comments": hr_c}
    assert access(True, False, set(), "summary", False, level) == {"comments": True}  # the person's own report is untouched
    assert access(False, False, {"surveys_admin"}, view, hr, level) is None  # a level never grants a right


# ---- database tier ------------------------------------------------------------------------------------------------
PG = os.environ.get("VEILBACK_TEST_PG_DSN")


@pytest.fixture
def db(monkeypatch):
    if not PG:
        pytest.skip("VEILBACK_TEST_PG_DSN not set")
    import psycopg
    from psycopg.conninfo import make_conninfo
    from psycopg.rows import dict_row
    from veilback.jobs import apply_migrations
    name = "vb_post_release_" + uuid.uuid4().hex[:8]
    with psycopg.connect(PG, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    dsn = make_conninfo(PG, dbname=name)
    monkeypatch.setenv("SURVEYS_OWNER_DATABASE_URL", dsn)
    monkeypatch.setenv("SURVEYS_EXPECTED_DB", name)
    monkeypatch.delenv("SURVEYS_OWNER_ROLE", raising=False)
    monkeypatch.setattr("sys.argv", ["apply_migrations"])
    assert apply_migrations.main() == 0
    conn = psycopg.connect(dsn, autocommit=True, row_factory=dict_row)
    yield conn
    conn.close()
    with psycopg.connect(PG, autocommit=True) as admin:
        admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


def _released_cycle(db, status="released", reports=2):
    cid = db.execute("INSERT INTO cycle (name, status) VALUES ('TEST x', %s) RETURNING id", (status,)).fetchone()["id"]
    for i in range(reports):
        db.execute("INSERT INTO report (cycle_id, reviewee, payload, released_at) VALUES (%s, %s, %s, now())",
                   (cid, f"p{i}@x.test", sealed(db, cid, f"p{i}@x.test", {"k": 1})))
    return cid


def _refused(db, sql, *args):
    import psycopg
    db.execute("SET ROLE surveys_web")
    try:
        with pytest.raises(psycopg.errors.Error):
            db.execute(sql, args)
    finally:
        db.execute("RESET ROLE")


def test_db_released_cycle_recalibrates_as_a_new_version_and_the_freezes_hold(db):  # rule: V3, J5
    cid = _released_cycle(db)
    db.execute("SET ROLE surveys_web")
    assert repo_calibrate.save_calibration(db, cid, "hr@x.test", [("p0@x.test", 3.5, "ріст")]) == 1
    assert repo_calibrate.save_calibration(db, cid, "hr@x.test", [("p0@x.test", 3.5, "ріст")]) == 0  # idempotent
    assert repo_calibrate.save_calibration(db, cid, "hr@x.test", [("p0@x.test", None, "повернули")]) == 1  # back to calculated
    db.execute("RESET ROLE")
    r = db.execute("SELECT version, corrected_at, calibrated, calibration_reason FROM report WHERE reviewee = 'p0@x.test'").fetchone()
    assert r["version"] == 3 and r["corrected_at"] is not None and r["calibrated"] is None
    assert opened(db, cid, "p0@x.test", r["calibration_reason"], "calibration_reason") == "повернули"
    old = db.execute("SELECT version, calibrated FROM report_version WHERE reviewee = 'p0@x.test' ORDER BY version").fetchall()
    assert [(v["version"], v["calibrated"] is not None) for v in old] == [(1, False), (2, True)]  # old versions kept, values encrypted
    assert db.execute("SELECT count(*) AS n FROM cycle_audit WHERE cycle_id = %s AND action = 'correct'", (cid,)).fetchone()["n"] == 2
    assert db.execute("SELECT status FROM cycle WHERE id = %s", (cid,)).fetchone()["status"] == "released"
    assert db.execute("SELECT version FROM report WHERE reviewee = 'p1@x.test'").fetchone()["version"] == 1  # others untouched
    # 0028/0031 freezes still hold in a released cycle: no un-release, no payload change, no forged version/archive row
    _refused(db, "UPDATE report SET released_at = NULL WHERE cycle_id = %s", cid)
    _refused(db, "UPDATE report SET payload = '{}' WHERE cycle_id = %s", cid)
    _refused(db, "UPDATE report SET version = 9 WHERE cycle_id = %s", cid)
    _refused(db, "INSERT INTO report_version (cycle_id, reviewee, version, payload, released_at) VALUES (%s, 'p1@x.test', 7, '{}', now())", cid)
    # 0042: published counts freeze once destroyed > 0
    db.execute("INSERT INTO published_counts (cycle_id, received, destroyed) VALUES (%s, 3, 3)", (cid,))
    _refused(db, "UPDATE published_counts SET destroyed = 0 WHERE cycle_id = %s", cid)


def test_db_unreleased_report_is_not_calibrated_in_a_released_cycle_and_closed_cycles_still_work(db):  # rule: V
    cid = _released_cycle(db, reports=1)
    db.execute("INSERT INTO report (cycle_id, reviewee, payload) VALUES (%s, 'late@x.test', %s)", (cid, sealed(db, cid, "late@x.test", {})))
    cal = (sealed(db, cid, "late@x.test", 3, "calibrated"), sealed(db, cid, "late@x.test", "x", "calibration_reason"))
    _refused(db, "UPDATE report SET calibrated = %s, calibration_reason = %s WHERE reviewee = 'late@x.test'", *cal)
    closed = _released_cycle(db, status="closed", reports=1)
    db.execute("SET ROLE surveys_web")
    assert repo_calibrate.save_calibration(db, closed, "hr@x.test", [("p0@x.test", 2.5, "x")]) == 1  # a closed cycle: as before
    db.execute("RESET ROLE")
    assert db.execute("SELECT version FROM report WHERE cycle_id = %s", (closed,)).fetchone()["version"] == 2
    db.execute("UPDATE cycle SET status = 'abandoned' WHERE id = %s", (closed,))
    cal = (sealed(db, closed, "p0@x.test", 1.5, "calibrated"), sealed(db, closed, "p0@x.test", "x", "calibration_reason"))
    _refused(db, "UPDATE report SET calibrated = %s, calibration_reason = %s WHERE cycle_id = %s", *cal, closed)  # other states refused


def test_a_correction_asks_for_a_new_acknowledgement(db):
    from veilback.web import repo_report
    cid = _released_cycle(db, reports=0)
    db.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES ('p0@x.test', 'P0', 'pk-p0')")
    db.execute("INSERT INTO report (cycle_id, reviewee, reviewee_person, payload, released_at) "
               "VALUES (%s, 'p0@x.test', 'pk-p0', %s, now())", (cid, sealed(db, cid, "p0@x.test", {})))

    def seen():
        return repo_report.get_report(db, cid, "p0@x.test")["acknowledged_at"]
    assert repo_report.acknowledge(db, cid, "p0@x.test") and seen() is not None
    assert not repo_report.acknowledge(db, cid, "p0@x.test")  # once per version
    repo_calibrate.save_calibration(db, cid, "hr@x.test", [("p0@x.test", 3.5, "ріст")])
    assert seen() is None  # the acknowledgement was of the older version
    assert repo_report.acknowledge(db, cid, "p0@x.test") and seen() is not None
    assert not repo_report.acknowledge(db, cid, "p0@x.test")
