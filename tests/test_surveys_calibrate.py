"""Calibrate and release (RULES V): the pure rules and the route gates. SQL + trigger: tests/integration."""
import contextlib
import dataclasses
import re
import uuid

import pytest
from fastapi.testclient import TestClient

from veilback.web import repo_calibrate, web
from veilback.core import cycle_kind
from veilback.web.screens import results
from veilback.web.web import create_app
from test_surveys_web_shell import SETTINGS, client, csrf_of, repo, msal, sign_in  # noqa: F401  (fixtures)

CID = uuid.uuid4()


def row(calc="4.0", locked=False):
    return {"reviewee": "a@x.test", "name": "A", "calc_value": calc, "locked": locked}


def parse(form, **kw):
    return results.parse_calibration(form, [row(**kw)])


def test_surveys_calibrate_V2_value_and_reason_rules():  # rule: V2
    assert parse({"c:a@x.test": "4.5", "w:a@x.test": "ріст"}) == [("a@x.test", results.Decimal("4.5"), "ріст")]
    assert parse({"c:a@x.test": "4,0", "w:a@x.test": "x"}) == [("a@x.test", None, None)]  # equal to calculated
    assert parse({"c:a@x.test": "", "w:a@x.test": "x"}) == [("a@x.test", None, None)]  # blank clears
    for bad in ({"c:a@x.test": "4.5"}, {"c:a@x.test": "4.5", "w:a@x.test": "x" * 201}, {"c:a@x.test": "5.5", "w:a@x.test": "x"},
                {"c:a@x.test": "abc", "w:a@x.test": "x"}, {"c:a@x.test": "0.9", "w:a@x.test": "x"}):
        with pytest.raises(ValueError):
            parse(bad)
    with pytest.raises(ValueError):  # hidden calculated value: a reason is always needed
        parse({"c:a@x.test": "3.0"}, calc=None)
    # rule: V3: a released report is not skipped, it becomes a new version in the repo
    assert parse({"c:a@x.test": "3.0", "w:a@x.test": "x"}, locked=True) == [("a@x.test", results.Decimal("3.0"), "x")]


def test_surveys_calibrate_V1_V6_write_gates():  # rule: V1, V6
    closed = {"status": "closed", "real_run": False}
    real = {"status": "closed", "real_run": True, "name": "Annual"}
    assert results.write_off({"surveys_hr"}, {"name": "TEST a", **closed}, "test") is None
    assert "HR" in results.write_off({"surveys_admin"}, {"name": "TEST a", **closed}, "test")
    assert results.write_off({"surveys_hr"}, {"name": "Pulse 2025", **closed}, "test") == cycle_kind.TEST_ONLY  # real history
    assert results.write_off({"surveys_hr"}, {"name": "TEST a", **closed}, "real") == cycle_kind.NOT_A_REAL_CYCLE  # not test mode
    assert results.write_off({"surveys_hr"}, {"name": "Pulse 2025", **closed}, "dev") is None  # V6: dev flag = every name
    assert results.write_off({"surveys_hr"}, real, "real") is None  # launched as real: the setting plays no part
    assert results.write_off({"surveys_hr"}, real, "test") == results.write_off({"surveys_hr"}, real, "dev") == cycle_kind.REAL_CYCLE_HERE
    assert "опубліковано" in results.write_off({"surveys_hr"}, {**closed, "name": "TEST a", "status": "released"}, "test")


@pytest.mark.parametrize("flag", (True, False))
@pytest.mark.parametrize("path", ("calibrate", "release", "access"))
def test_surveys_calibrate_V6_dev_flag_opens_every_cycle_name(repo, msal, monkeypatch, path, flag):  # rule: V6 (K10.1)
    """Dev: real sign-in, no test mode. The dev flag lets any cycle past the V6 gate; without it (real mode) a cycle
    not launched as real is refused."""
    app = create_app(dataclasses.replace(SETTINGS, dev_test_launch=flag, manual_scores=True), connect=contextlib.nullcontext, repo=repo, msal_app=msal)
    c = TestClient(app, base_url="https://surveys.test", follow_redirects=False)
    sign_in(c, msal)
    repo.scopes["ann@x.test"] = {"surveys_hr"}
    cycle = {"id": CID, "name": "TEST x", "status": "open", "real_run": False}  # not closed: V3 answers 409 AFTER the V6 check (`released` now passes calibrate)
    monkeypatch.setattr(repo_calibrate, "get_cycle", lambda conn, cid: cycle)
    data = {"csrf": csrf_of(c), "cycle": str(CID), "all": "1", "reviewee": "a@x.test"}
    r = c.post(f"/app/results/{path}", data=data)
    assert r.status_code == 409 and (cycle_kind.NOT_A_REAL_CYCLE in r.text) is (not flag)  # flag: got past V6 to V3; no flag: V6 refused
    monkeypatch.setattr(repo_calibrate, "get_cycle", lambda conn, cid: {**cycle, "name": "Pulse 2025"})
    r = c.post(f"/app/results/{path}", data=data)
    # a non-TEST name passes V6 with the dev flag (then V3 refuses: released) and stays refused without it
    assert r.status_code == 409 and (cycle_kind.NOT_A_REAL_CYCLE in r.text) is (not flag)


@pytest.fixture
def test_client(repo, monkeypatch):
    monkeypatch.setattr(web, "list_test_users", lambda conn: [{"work_email": "ann@x.test", "display_name": "Ann"}])
    app = create_app(dataclasses.replace(SETTINGS, test_mode=True, manual_scores=True), connect=contextlib.nullcontext, repo=repo)
    c = TestClient(app, base_url="http://localhost", follow_redirects=False)
    csrf = re.search(r'name="csrf" value="([^"]+)"', c.get("/app/login").text).group(1)
    c.post("/app/test-login", data={"email": "ann@x.test", "csrf": csrf})
    return c


@pytest.mark.parametrize("path", ("calibrate", "release", "access"))  # no revoke route any more (V3); access = R2 override
def test_surveys_calibrate_V1_V3_V6_routes_refuse(test_client, repo, monkeypatch, path):  # rule: V1, V3, V6, R2
    cycle = {"id": CID, "name": "TEST x", "status": "closed", "real_run": False}
    monkeypatch.setattr(repo_calibrate, "get_cycle", lambda conn, cid: cycle)
    data = lambda: {"csrf": _csrf(test_client), "cycle": str(CID), "all": "1", "reviewee": "a@x.test"}  # noqa: E731
    url = f"/app/results/{path}"
    repo.scopes["ann@x.test"] = {"surveys_admin"}
    assert test_client.post(url, data=data()).status_code == 403  # V1
    repo.scopes["ann@x.test"] = {"surveys_hr"}
    monkeypatch.setattr(repo_calibrate, "get_cycle", lambda conn, cid: {**cycle, "name": "Pulse 2025"})
    r = test_client.post(url, data=data())
    assert r.status_code == 409 and cycle_kind.TEST_ONLY in r.text  # V6
    monkeypatch.setattr(repo_calibrate, "get_cycle", lambda conn, cid: {**cycle, "status": "open"})
    assert test_client.post(url, data=data()).status_code == 409  # V3 (a `released` cycle: see test_surveys_post_release)
    assert test_client.post(url, data={**data(), "csrf": "bad"}).status_code == 403


def _csrf(c):
    return re.search(r'name="csrf" value="([^"]+)"', c.get("/app/login").text).group(1)


def test_surveys_calibrate_a_refused_save_shows_a_note_and_keeps_what_was_typed(test_client, repo, monkeypatch):  # rule: V2
    cycle = {"id": CID, "name": "TEST x", "status": "closed", "real_run": False}
    monkeypatch.setattr(repo_calibrate, "get_cycle", lambda conn, cid: cycle)
    monkeypatch.setattr(repo_calibrate, "list_state", lambda conn, cid: {"a@x.test": {"released_at": None, "payload": {}}})
    monkeypatch.setattr(results, "result_cycles", lambda conn: [])  # the switcher: nothing to list on a fake connection
    monkeypatch.setattr(results, "latest_cycle", lambda conn, cid=None: dict(cycle))
    monkeypatch.setattr(results, "load", lambda conn, cid: ([], [{"reviewee": "a@x.test", "name": "Ann A", "released_at": None,
                        "payload": {}, "calibrated": None, "calibration_reason": None, "acknowledged_at": None}]))
    monkeypatch.setattr(results, "load_unanswered", lambda conn, cid: [])
    repo.scopes["ann@x.test"] = {"surveys_hr"}
    r = test_client.post("/app/results/calibrate", data={"csrf": _csrf(test_client), "cycle": str(CID), "c:a@x.test": "4.5", "w:a@x.test": ""})
    assert r.status_code == 400 and "text/html" in r.headers["content-type"]
    assert "Не збережено" in r.text and "потрібна причина зміни" in r.text and '<option value="4.5" selected>' in r.text
