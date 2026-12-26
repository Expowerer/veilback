"""Unit tests (TestClient, no DB) of the team screen: R2 (averages only, unreleased = no figures), N4 (pending
nominations of my reports), empty state for a non-manager, demo text only in test mode. SQL is in repo_team.py."""
import contextlib
import datetime
import re
import uuid

import pytest
from fastapi.testclient import TestClient

from veilback.web import repo_nominate, repo_team, web
from veilback.web.screens.team import report_row
from veilback.web.settings import Settings
from veilback.web.web import create_app
from test_surveys_cycle_setup import FakeRepo
from test_surveys_web_shell import STATE, FakeMsal

CID = uuid.uuid4()
SECRET = "ТАЄМНИЙ-КОМЕНТАР"
PAYLOAD = {"total": {"average": {"shown": True, "mean": 4.3}, "comments": {"peer": [SECRET]}}}


def person(name, email, released=True, ack=None):
    return {"email": email, "display_name": name, "cycle_id": CID, "cycle_name": "TEST H2 2026", "released": released,
            "released_at": datetime.datetime(2026, 12, 15) if released else None, "acknowledged_at": ack,
            "payload": PAYLOAD if released else None, "reviewee": email if released else None,
            "link_key": f"key-of-{name}" if released else None}


TEAM = [person("Оксана Мельник", "oksana@x.test", ack=datetime.datetime(2026, 12, 16)),
        person("Андрій Коваль", "andrii@x.test"), person("Наталія Гнатюк", "nat@x.test", released=False)]
NOMS = [{"reviewee": "andrii@x.test", "reviewer": "olena@x.test", "approved": False, "name": "Олена Ткачук"},
        {"reviewee": "andrii@x.test", "reviewer": "max@x.test", "approved": True, "name": "Максим Лисенко"}]


def client(monkeypatch, email, team, test_mode=False):
    monkeypatch.setattr(repo_team, "direct_reports", lambda conn, e: team if e == "mgr@x.test" else [])
    monkeypatch.setattr(repo_nominate, "pick_cycle", lambda conn, cid=None: {"id": CID, "name": "TEST H2 2026"})
    monkeypatch.setattr(repo_nominate, "list_nominations", lambda conn, cid, emails: NOMS)
    monkeypatch.setattr(repo_nominate, "open_cycles", lambda conn, me: [
        {"status": "draft", "peers_open": True, "leads": True, **repo_nominate.pick_cycle(conn)}])
    repo = FakeRepo()
    repo.scopes = {"mgr@x.test": set(), "eve@x.test": set()}
    if test_mode:
        monkeypatch.setattr(web, "list_test_users", lambda conn: [{"work_email": email, "display_name": "X"}])
        s = Settings("postgresql://surveys_web@h/surveys_dev", "", "", "", "s" * 32, "http://localhost", test_mode=True, manual_scores=True)
        c = TestClient(create_app(s, connect=contextlib.nullcontext, repo=repo, msal_app=object()),
                       base_url="http://localhost", follow_redirects=False)
        tok = re.search(r'name="csrf" value="([^"]+)"', c.get("/app/login").text).group(1)
        c.post("/app/test-login", data={"csrf": tok, "email": email})
        return c
    s = Settings("postgresql://surveys_web@h/surveys", "cid", "tid", "sec", "s" * 32, "https://surveys.test", manual_scores=True)
    msal = FakeMsal()
    msal.email = email
    c = TestClient(create_app(s, connect=contextlib.nullcontext, repo=repo, msal_app=msal),
                   base_url="https://surveys.test", follow_redirects=False)
    c.get("/app/login")
    c.get("/app/auth/callback", params={"state": STATE, "code": "c"})
    return c


def test_r2_manager_sees_averages_and_links_only_for_released_reports(monkeypatch):  # rule: R2
    r = client(monkeypatch, "mgr@x.test", TEAM).get("/app/team")
    assert r.status_code == 200
    assert "4.3" in r.text and "Опубліковано 15 грудня" in r.text and "Ознайомлено 16 грудня" in r.text
    assert r.text.count("Звіту для вас поки немає") == 1  # one text whatever the reason
    assert r.text.count("Відкрити звіт") == 2 and f"/app/reports/{CID}/key-of-Оксана" in r.text and "oksana@x.test" not in r.text
    assert SECRET not in r.text  # R2: comments never reach this page
    assert "3 прямі підлеглі" in r.text


def test_the_number_of_direct_reports_agrees_with_its_noun(monkeypatch):  # 11.5
    one = client(monkeypatch, "mgr@x.test", [TEAM[1]]).get("/app/team").text  # the person of the pending list
    assert "1 прямий підлеглий" in one


def test_a_second_manager_has_no_direct_report_and_no_row_tells_of_a_report(monkeypatch):
    nothing = {"email": "z@x.test", "display_name": "Zed", "released": False, "cycle_id": None}
    text = client(monkeypatch, "mgr@x.test", [*TEAM, {**nothing, "direct": False}]).get("/app/team").text
    assert "3 прямі підлеглі" in text and "не в прямому підпорядкуванні" in text
    assert "Звіту для вас поки немає" in text and "Звіту немає" not in text


def test_n4_pending_nominations_only_with_decide_buttons(monkeypatch):  # rule: N4
    r = client(monkeypatch, "mgr@x.test", TEAM).get("/app/team")
    assert "Олена Ткачук" in r.text and "Максим Лисенко" not in r.text  # approved ones are not waiting
    assert r.text.count('action="/app/nominate/decide"') == 2
    assert "демо-дані" not in r.text  # outside test mode no demo text at all


def test_a_launched_cycle_has_no_decide_buttons_and_says_why(monkeypatch):
    c = client(monkeypatch, "mgr@x.test", TEAM)
    monkeypatch.setattr(repo_nominate, "pick_cycle", lambda conn, cid=None: {
        "id": CID, "name": "TEST H2 2026", "status": "launched"})
    text = c.get("/app/team").text
    assert 'action="/app/nominate/decide"' not in text and "Олена Ткачук" not in text
    assert 'id="list-frozen"' in text and "списки колег зафіксовано" in text


def test_no_fake_shared_work_column_even_in_test_mode(monkeypatch):
    r = client(monkeypatch, "mgr@x.test", TEAM, test_mode=True).get("/app/team")
    assert r.status_code == 200 and "ТЕСТОВИЙ РЕЖИМ" in r.text
    assert "демо-дані" not in r.text and "Спільна робота" not in r.text and "Олена Ткачук" in r.text


def test_a_person_without_reports_gets_an_empty_state_and_the_anonymous_a_401(monkeypatch):
    r = client(monkeypatch, "eve@x.test", TEAM).get("/app/team")
    assert r.status_code == 200 and "немає людей" in r.text and "Олена" not in r.text
    anon = TestClient(create_app(Settings("postgresql://surveys_web@h/surveys", "cid", "tid", "sec", "s" * 32,
                                          "https://surveys.test"), connect=contextlib.nullcontext, repo=FakeRepo(),
                                 msal_app=FakeMsal()), base_url="https://surveys.test", follow_redirects=False)
    assert anon.get("/app/team").status_code == 401


def test_a_bad_payload_shows_no_figure():
    row = report_row({**person("A B", "a@x.test"), "payload": {"total": {"average": {"shown": False}}}})
    assert row["avg"] is None and row["link"]


def test_a_total_with_nothing_to_count_says_so_in_words(monkeypatch):
    short = {"total": {"average": {"shown": False, "short": True}}}  # formula 3, cycles launched from now on
    row = {**person("Андрій Коваль", "andrii@x.test"), "payload": short}
    assert report_row(row)["avg"] is None and report_row(row)["short"]
    assert "Недостатньо даних" in client(monkeypatch, "mgr@x.test", [row]).get("/app/team").text


def test_each_section_is_labelled_with_its_own_cycle(monkeypatch):
    other = [{**p, "cycle_name": "TEST H1 2026"} for p in TEAM]
    monkeypatch.setattr(repo_nominate, "pick_cycle", lambda conn, cid=None: {"id": CID, "name": "TEST H2 2026"})
    text = client(monkeypatch, "mgr@x.test", other).get("/app/team").text
    assert "Звіти команди · TEST H1 2026" in text and "Колеги на затвердження · TEST H2 2026" in text


def test_approver_mode_pending_lists_go_to_the_approver_not_the_manager(monkeypatch):
    def open_team(email, team):
        c = client(monkeypatch, email, team)
        monkeypatch.setattr(repo_nominate, "pick_cycle", lambda conn, cid=None: {
            "id": CID, "name": "TEST H2 2026", "reviewer_mode": "approver", "peer_approver": "eve@x.test"})
        monkeypatch.setattr(repo_nominate, "reviewees", lambda conn, cid, manager=None: [
            {"work_email": e, "display_name": e} for e in ("andrii@x.test", "eve@x.test")])
        monkeypatch.setattr(repo_nominate, "list_nominations", lambda conn, cid, emails: [
            n for n in NOMS if n["reviewee"] in emails])
        return c.get("/app/team").text

    manager = open_team("mgr@x.test", TEAM)
    assert 'action="/app/nominate/decide"' not in manager and "затверджує призначена людина" in manager
    approver = open_team("eve@x.test", TEAM)  # no direct reports of her own
    assert approver.count('action="/app/nominate/decide"') == 2 and "Олена Ткачук" in approver
    assert "Відкрити звіт" not in approver


def test_a_manager_who_adds_the_peers_is_told_so_and_can_switch_cycles(monkeypatch):
    c = client(monkeypatch, "mgr@x.test", TEAM)
    base = {"status": "draft", "peers_open": True, "closes_at": None, "peer_approver": None, "leads": True, "to_decide": False}
    one = {**base, "id": uuid.uuid4(), "name": "TEST one", "reviewer_mode": "manager"}
    two = {**base, "id": uuid.uuid4(), "name": "TEST two", "reviewer_mode": "employee"}
    monkeypatch.setattr(repo_nominate, "open_cycles", lambda conn, me: [one, two])
    monkeypatch.setattr(repo_nominate, "list_nominations", lambda conn, cid, emails: [])
    page = c.get(f"/app/team?cycle={one['id']}").text
    assert 'id="manager-adds"' in page and f'href="/app/nominate?cycle={one["id"]}"' in page
    assert f'href="/app/team?cycle={two["id"]}"' in page and "TEST two · Вибір колег" in page
    page = c.get(f"/app/team?cycle={two['id']}").text
    assert 'id="manager-adds"' not in page and "Номінацій, що чекають рішення, немає" in page
