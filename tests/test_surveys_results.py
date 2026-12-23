"""Results screen: scopes decide the tabs, a team under k=3 is hidden completely, demo data only in test mode, release and
calibration controls are disabled. No DB (fake repo, patched queries), as in test_surveys_web_shell."""
import contextlib
import dataclasses
import datetime
import re
import uuid

import pytest
from fastapi.testclient import TestClient

from veilback.web import web
from veilback.web.screens import results
from veilback.web.screens.shell import nav_groups
from veilback.web.web import create_app
from test_surveys_web_shell import SETTINGS, client, repo, msal, sign_in  # noqa: F401  (fixtures)

CID = uuid.uuid4()


def report(email, dept, mean, released=True):
    avg = {"shown": True, "mean": mean}
    return {"reviewee": email, "name": email.split("@")[0], "department": dept,
            "released_at": datetime.datetime(2026, 12, 15) if released else None,
            "payload": {"questions": [{"question": "q1", "average": avg}],
                        "total": {"groups": {"self": avg, "manager": {"shown": False}}, "average": avg}}}


REPORTS = [report(f"a{i}@x.test", "Backend", m) for i, m in enumerate((3.0, 4.0, 5.0))] + [
    report("b1@x.test", "QA", 2.0), report("b2@x.test", "QA", 2.0, released=False)]


@pytest.fixture
def real_cycle(monkeypatch):
    monkeypatch.setattr(results, "latest_cycle", lambda conn, cycle=None: {"id": CID, "name": "TEST H2", "real_run": False})
    monkeypatch.setattr(results, "load", lambda conn, cid: ([{"question_id": "q1", "text": "Комунікація"}], REPORTS))
    monkeypatch.setattr(results, "load_unanswered", lambda conn, cid: [{"reviewee": "z@x.test", "name": "Zed"}])
    monkeypatch.setattr(results.repo_viewlog, "openings", lambda conn, cid: [])


@pytest.fixture(autouse=True)
def no_switcher(monkeypatch):
    monkeypatch.setattr(results, "result_cycles", lambda conn: [])
    monkeypatch.setattr(results.repo_report, "removed_reports", lambda conn, cycle_id=None: [])


def page(client, msal, repo, scopes, path="/app/results"):
    client.app.state.manual_scores = True  # calibration as with SURVEYS_MANUAL_SCORES=1; off: test_surveys_manual_scores.py
    repo.scopes["ann@x.test"] = set(scopes)
    sign_in(client, msal)
    return client.get(path)


def test_scopes_decide_access_and_tabs(client, msal, repo, real_cycle):
    assert page(client, msal, repo, set()).status_code == 403
    assert page(client, msal, repo, {"surveys_exec"}).status_code == 403  # the executive scope lives on /app/heatmap, not here
    hr = page(client, msal, repo, {"surveys_hr"}).text
    assert all(t in hr for t in ("Калібрування", "Публікація й доступ")) and "href=\"/app/heatmap\"" in hr
    assert "демо-дані" not in hr and "<b>a0</b>" in hr


def test_calibration_and_release_are_real_rows_with_disabled_controls(client, msal, repo, real_cycle):
    cal = page(client, msal, repo, {"surveys_hr"}, "/app/results?tab=cal").text
    assert "a0" in cal and "<select disabled" in cal and re.search(r"<button[^>]*disabled[^>]*>Зберегти", cal)
    assert "Zed (немає відповідей)" in cal  # assigned, no report: visible to HR
    assert page(client, msal, repo, {"surveys_admin"}, "/app/results?tab=cal").status_code == 403  # R3: HR only
    first = page(client, msal, repo, {"surveys_admin"})  # the menu link: the tab an admin may open, without totals
    assert first.status_code == 200 and "Публікація звітів" in first.text and "Калібрування оцінок" not in first.text
    rel = page(client, msal, repo, {"surveys_admin"}, "/app/results?tab=rel").text
    assert rel.count('chip ok">Опубліковано') == 4 and rel.count('chip">Ще не опубліковано') == 1  # released_at is the real state
    assert not re.search(r"<button(?![^>]*disabled)[^>]*>(Випустити|Відкликати)", rel)


def test_no_cycle_shows_no_demo_state_even_in_test_mode(monkeypatch, msal, repo):
    monkeypatch.setattr(results, "latest_cycle", lambda conn, cycle=None: None)
    monkeypatch.setattr(web, "list_test_users", lambda conn: [{"work_email": "ann@x.test", "display_name": "Ann"}])
    repo.scopes["ann@x.test"] = {"surveys_hr"}
    real = TestClient(create_app(SETTINGS, connect=contextlib.nullcontext, repo=repo, msal_app=msal),
                      base_url="https://surveys.test", follow_redirects=False)
    sign_in(real, msal)
    text = real.get("/app/results?tab=cal").text
    assert "Агрегованих циклів ще немає" in text and "демо-дані" not in text
    test = TestClient(create_app(dataclasses.replace(SETTINGS, test_mode=True), connect=contextlib.nullcontext, repo=repo),
                      base_url="http://localhost", follow_redirects=False)
    csrf = re.search(r'name="csrf" value="([^"]+)"', test.get("/app/login").text).group(1)
    test.post("/app/test-login", data={"email": "ann@x.test", "csrf": csrf})
    for tab in ("cal", "rel"):
        text = test.get(f"/app/results?tab={tab}").text
        assert "Агрегованих циклів ще немає" in text and "демо-дані" not in text and "не в POC" not in text


def test_access_level_is_a_read_only_card_not_radios(client, msal, repo, monkeypatch):
    monkeypatch.setattr(results, "latest_cycle", lambda conn, cycle=None: {
        "id": CID, "name": "TEST H2", "status": "closed", "real_run": False, "report_access_level": "view", "manager_report_view": "full",
        "hr_sees_comments": True})
    monkeypatch.setattr(results, "load", lambda conn, cid: ([], REPORTS))
    monkeypatch.setattr(results, "load_unanswered", lambda conn, cid: [])
    monkeypatch.setattr(results.repo_viewlog, "openings", lambda conn, cid: [])
    rel = page(client, msal, repo, {"surveys_hr"}, "/app/results?tab=rel").text
    assert 'type="radio"' not in rel and "не в POC" not in rel
    assert "<b>Лише перегляд у порталі</b>" in rel and "не бачить" not in rel and "HR бачить коментарі" in rel and "керівник бачить повний звіт" in rel


def test_nav_entries_are_links():
    items = {i["label"]: i for g in nav_groups({"surveys_admin", "surveys_exec"}, "/app/results") for i in g["items"]}
    assert items["Результати циклу"]["href"] == "/app/results" and items["Теплова карта й 9-box"]["href"] == "/app/heatmap"
    assert items["Результати циклу"]["on"]


def test_publish_button_counts_only_what_is_left_and_the_map_link_opens_the_same_released_cycle(client, msal, repo, real_cycle, monkeypatch):
    left = sum(1 for r in REPORTS if r["released_at"] is None)
    text = page(client, msal, repo, {"surveys_hr"}, "/app/results?tab=rel").text
    assert 0 < left < len(REPORTS) and f"Опублікувати весь цикл ({left})" in text
    monkeypatch.setattr(results, "latest_cycle", lambda conn, cycle=None: {"id": CID, "name": "TEST H2", "real_run": False, "status": "released"})
    assert f'href="/app/heatmap?cycle={CID}"' in page(client, msal, repo, {"surveys_hr"}).text


def test_the_whole_cycle_csv_button_is_hidden_under_view_as(client, msal, repo, real_cycle, monkeypatch):
    monkeypatch.setattr(results, "export_available", lambda cycle: True)
    assert 'id="cycle-csv"' in page(client, msal, repo, {"surveys_hr"}, "/app/results?tab=rel").text
    monkeypatch.setattr(results, "viewing_as", lambda request: True)
    assert 'id="cycle-csv"' not in client.get("/app/results?tab=rel").text
