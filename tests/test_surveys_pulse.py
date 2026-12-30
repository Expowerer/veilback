"""Pulse screens without a database: rights, the respondent page, the pure rules. The SQL, launch, results and CSV run on the
Postgres tier in test_pulse_web.py."""
import contextlib
import dataclasses
import json
import re
from datetime import date

import pytest
from fastapi.testclient import TestClient

from test_surveys_web_shell import IdentityFake
from veilback.core.pulse_aggregate import aggregate_wave
from veilback.web import repo_pulse, testkeys, web
from veilback.web.screens import answer_form
from veilback.web.settings import Settings, load_settings
from veilback.web.web import create_app

ROLES = {"adm@x.test": {"surveys_admin", "surveys_pulse"}, "hr@x.test": {"surveys_hr"}, "emp@x.test": set()}


class Repo(IdentityFake):
    def get_person(self, conn, email):
        return {"work_email": email} if email.lower() in ROLES else None

    def record_signin(self, conn, email):
        pass

    def get_scopes(self, conn, email):
        return set(ROLES.get(email.lower(), ()))

    def list_peer_choices(self, conn, email):
        return []

    def list_my_cycles(self, conn, email):
        return []

    def list_my_waves(self, conn, email):
        return []

    def list_my_tasks(self, conn, email):
        return []


def client(monkeypatch, email=None):
    monkeypatch.setattr(web, "list_test_users", lambda conn: [{"work_email": e, "display_name": e} for e in ROLES])
    settings = Settings("postgresql://surveys_web@h/surveys_dev", "", "", "", "s" * 32, "http://localhost", test_mode=True)
    c = TestClient(create_app(settings, connect=contextlib.nullcontext, repo=Repo(), msal_app=object()),
                   base_url="http://localhost", follow_redirects=False)
    c.csrf = ""
    if email:
        c.csrf = re.search(r'name="csrf" value="([^"]+)"', c.get("/app/login").text).group(1)
        c.post("/app/test-login", data={"csrf": c.csrf, "email": email})
    return c


CID = "00000000-0000-0000-0000-0000000000c1"


def test_own_waves_link_to_a_working_form_with_the_honest_wording(monkeypatch):
    monkeypatch.setattr(repo_pulse, "my_waves", lambda conn, email: [
        {"cycle_id": CID, "name": "TEST Pulse", "closes_on": date(2099, 1, 5), "issued": False}])
    monkeypatch.setattr(repo_pulse, "wave_keys", lambda conn, cid, email: None)  # no key row: the link has no code
    monkeypatch.setattr(repo_pulse, "my_seg_label", lambda conn, cid, email: None)  # a wave without segments
    monkeypatch.setattr(repo_pulse, "wave_questions", lambda conn, cid: [
        {"position": 1, "code": "enps", "scale": "nps11"}, {"position": 2, "code": "impact", "scale": "agree5"}])
    c = client(monkeypatch, "emp@x.test")
    page = c.get("/app/pulse").text.split("<main", 1)[1]
    assert f'href="/app/pulse/answer/{CID}"' in page and "Бюлетень ще не отримано" in page
    assert "не проходив незалежної перевірки безпеки" in page and "style=" not in page
    form = c.get(f"/app/pulse/answer/{CID}")
    body = form.text.split("<main", 1)[1]
    radios = re.findall(r'<input type="radio"[^>]*>', body)
    assert len(radios) == (11 + 1) + (5 + 1) and not [r for r in radios if "disabled" in r]  # every score + a blank
    assert "Модель така сама, як у 360°" in body and "не проходив незалежної перевірки безпеки" in body
    assert "pulse_form.js" in form.text and '<script type="importmap">' in form.text and "style=" not in body
    importmap = re.search(r'<script type="importmap">(.*?)</script>', form.text, re.S).group(1)
    assert form.headers["content-security-policy"] == answer_form.page_csp(importmap)  # its hash only, no unsafe-inline
    assert c.get("/app/pulse/answer/00000000-0000-0000-0000-0000000000c2").status_code == 404  # not my wave
    assert client(monkeypatch).get("/app/pulse").status_code == 401


@pytest.mark.parametrize("who,status", [("emp@x.test", 403), (None, 401)])
def test_builder_launch_close_and_results_need_a_role(monkeypatch, who, status):
    c = client(monkeypatch, who)
    cid = "00000000-0000-0000-0000-000000000001"
    for path in ("/app/pulse/new", "/app/pulse/results", f"/app/pulse/waves/{cid}", f"/app/pulse/waves/{cid}/results",
                 f"/app/pulse/waves/{cid}/results.csv"):
        assert c.get(path).status_code == status
    if who:  # (an anonymous POST stops at the CSRF check, 403, before the sign-in check)
        for path in (f"/app/pulse/waves/{cid}/launch", f"/app/pulse/waves/{cid}/close", "/app/pulse/series"):
            assert c.post(path, data={"csrf": c.csrf}).status_code == status
        assert client(monkeypatch, "hr@x.test").get("/app/pulse/new").status_code == 403  # HR reads, never builds


@pytest.mark.parametrize("flagged", [True, False])
def test_the_results_page_of_a_wave_on_test_keys_warns(monkeypatch, flagged):
    res = aggregate_wave([{"enps": 9}] * 10, {"enps": "nps11"}, k_total=10)
    monkeypatch.setattr(repo_pulse, "get_wave", lambda conn, cid: {
        "cycle_id": CID, "series_id": CID, "name": "TEST Pulse", "status": "closed", "aggregated": True, "audience_count": 12})
    monkeypatch.setattr(repo_pulse, "wave_result", lambda conn, cid: res)
    monkeypatch.setattr(repo_pulse, "get_series", lambda conn, sid: {"name": "S"})
    monkeypatch.setattr(repo_pulse, "segment_results", lambda conn, cid: [])
    monkeypatch.setattr(testkeys, "is_flagged", lambda conn, cid: flagged)
    page = client(monkeypatch, "hr@x.test").get(f"/app/pulse/waves/{CID}/results")
    assert page.status_code == 200 and (testkeys.NO_ANONYMITY in page.text) is flagged


def test_close_date_is_three_working_days_ahead():
    assert repo_pulse.min_close_date(date(2026, 12, 22)) == date(2026, 12, 25)  # Tue -> Fri
    assert repo_pulse.min_close_date(date(2026, 12, 24)) == date(2026, 12, 29)  # Thu -> skips the weekend
    with pytest.raises(repo_pulse.Refused):
        repo_pulse.parse_close_date("2026-12-24", date(2026, 12, 22))
    assert repo_pulse.parse_close_date("2026-12-25", date(2026, 12, 22)) == date(2026, 12, 25)


def test_a_stored_payload_comes_back_as_the_core_result_and_shows_only_shown_cells():
    subs = [{"enps": s, "impact": 5 if i < 2 else None} for i, s in enumerate((10, 9, 8, 7, 6, 10, 9, 9, 3, 10, 10))]
    res = aggregate_wave(subs, {"enps": "nps11", "impact": "agree5"}, k_total=10)
    back = repo_pulse.wave_result_from_payload(json.loads(json.dumps(dataclasses.asdict(res))))
    assert back == res
    cells = repo_pulse.shown_cells(back)
    assert ("", "received", 11) in cells and any(c[:2] == ("enps", "score") for c in cells)
    assert not [c for c in cells if c[0] == "impact"]  # 2 answers < k: hidden, no cell


def test_the_real_launch_setting_refuses_to_start_in_real_mode():
    env = {"SURVEYS_WEB_DATABASE_URL": "postgresql://w@h/surveys", "SURVEYS_SESSION_SECRET": "s", "SURVEYS_BASE_URL": "https://x",
           "SURVEYS_ENTRA_TENANT_ID": "00000000-0000-0000-0000-000000000001", "SURVEYS_ENTRA_CLIENT_ID": "c",
           "SURVEYS_ENTRA_CLIENT_SECRET": "s"}
    load_settings(env)
    with pytest.raises(RuntimeError, match="SURVEYS_PULSE_REAL_LAUNCH=1 refused"):
        load_settings({**env, "SURVEYS_PULSE_REAL_LAUNCH": "1"})


def test_a_test_or_dev_wave_may_close_from_tomorrow_a_real_one_keeps_three_working_days():
    tue = date(2026, 12, 22)
    assert repo_pulse.parse_close_date("2026-12-23", tue, real=False) == date(2026, 12, 23)
    for raw, real in (("2026-12-22", False), ("2026-12-24", True)):
        with pytest.raises(repo_pulse.Refused):
            repo_pulse.parse_close_date(raw, tue, real=real)


def test_a_refusal_on_a_wave_page_is_a_page_in_ukrainian_not_raw_json(monkeypatch):
    monkeypatch.setattr(repo_pulse, "get_wave", lambda conn, cid: {
        "cycle_id": CID, "series_id": CID, "name": "TEST Pulse", "status": "closed", "aggregated": False})
    c = client(monkeypatch, next(e for e, scopes in ROLES.items() if "surveys_admin" in scopes))
    html = {"accept": "text/html"}
    monkeypatch.setattr(repo_pulse, "list_series", lambda conn: [])
    c.csrf = re.search(r'name="csrf" value="([^"]+)"', c.get("/app/pulse/new").text).group(1)  # signing in renews it
    for r in (c.get(f"/app/pulse/waves/{CID}/results", headers=html), c.get(f"/app/pulse/waves/{CID}/results.csv", headers=html),
              c.post(f"/app/pulse/waves/{CID}/remind", data={"csrf": c.csrf}, headers=html),
              c.post(f"/app/pulse/waves/{CID}/fake-fill", data={"csrf": c.csrf}, headers=html)):
        assert r.headers["content-type"].startswith("text/html"), r.status_code
        assert r.status_code == 409 and "Дію не виконано" in r.text or r.status_code == 404
