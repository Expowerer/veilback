"""Unit tests (TestClient, fake repo, no DB) of the acknowledge block: RULES E1-E4."""
import contextlib
import datetime
import re

from fastapi.testclient import TestClient

from veilback.web import repo_report
from test_surveys_report import SETTINGS, FakeReports
from veilback.web.web import create_app
from test_surveys_cycle_setup import FakeRepo
from test_surveys_web_shell import STATE, FakeMsal


def session(monkeypatch, email, acked=None):
    fake = FakeReports()
    fake.row["acknowledged_at"] = acked
    fake.install(monkeypatch)
    calls = []
    monkeypatch.setattr(repo_report, "acknowledge", lambda conn, cid, em: calls.append((cid, em)) or True)
    repo = FakeRepo()
    repo.scopes = {"ann@x.test": set(), "mgr@x.test": set(), "hr@x.test": {"surveys_hr"}}
    msal = FakeMsal()
    client = TestClient(create_app(SETTINGS, connect=contextlib.nullcontext, repo=repo, msal_app=msal),
                        base_url="https://surveys.test", follow_redirects=False)
    msal.email = email
    client.get("/app/login")
    client.get("/app/auth/callback", params={"state": STATE, "code": "c"})
    return client, fake, calls


def test_e1_only_the_reviewee_gets_the_button_and_can_post(monkeypatch):  # rule: E1
    client, fake, calls = session(monkeypatch, "ann@x.test")
    page = client.get(f"/app/reports/{fake.cid}/ann@x.test")
    assert "Підтвердити ознайомлення" in page.text and "Очікує ознайомлення" in page.text and "RECEIPT slot" not in page.text
    token = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    url = f"/app/reports/{fake.cid}/ann@x.test/ack"
    assert client.post(url, data={"csrf": "wrong"}).status_code == 403  # CSRF
    assert client.post(url, data={"csrf": token}).status_code == 303
    assert calls == [(fake.cid, "ann@x.test")]
    for who in ("mgr@x.test", "hr@x.test"):  # a manager or HR can neither see the button nor acknowledge for her
        other, fake2, calls2 = session(monkeypatch, who)
        assert "Підтвердити ознайомлення" not in other.get(f"/app/reports/{fake2.cid}/ann@x.test").text
        other.get("/app/home")
        tok = re.search(r'name="csrf" value="([^"]+)"', other.get("/app/account").text).group(1)
        assert other.post(f"/app/reports/{fake2.cid}/ann@x.test/ack", data={"csrf": tok}).status_code == 403
        assert calls2 == []


def test_e3_after_acknowledging_everyone_sees_the_date_and_the_button_is_gone(monkeypatch):  # rule: E3
    when = datetime.datetime(2026, 12, 16)
    for who in ("ann@x.test", "mgr@x.test", "hr@x.test"):
        client, fake, _ = session(monkeypatch, who, acked=when)
        text = client.get(f"/app/reports/{fake.cid}/ann@x.test").text
        assert "Ознайомлено 16.12.2026" in text and "Підтвердити ознайомлення" not in text
