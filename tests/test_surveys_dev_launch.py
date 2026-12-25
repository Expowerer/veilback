"""Surveys dev launch flag: SURVEYS_DEV_TEST_LAUNCH=1 lets TEST cycles launch in the
real (Entra) mode on the dev database, and keeps their comment text when no paraphrase exists. No DB: fake repo."""
import contextlib
import re
import uuid
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from veilback.web import access, holders, cycle_frame
from veilback.web.web import create_app
from veilback.jobs import aggregate_destroy as job
from veilback.jobs import unlock_worker
from test_surveys_cycle_setup import SETTINGS, FakeRepo
from test_surveys_web_shell import STATE, FakeMsal
from veilback.web.settings import load_settings

ENTRA_ENV = {
    "SURVEYS_DEV_TEST_LAUNCH": "1",
    "SURVEYS_WEB_DATABASE_URL": "postgresql://surveys_web@db:5432/surveys_dev",
    "SURVEYS_SESSION_SECRET": "s" * 32,
    "SURVEYS_BASE_URL": "https://surveys-dev.example.test",
    "SURVEYS_ENTRA_TENANT_ID": str(uuid.uuid4()),
    "SURVEYS_ENTRA_CLIENT_ID": "cid",
    "SURVEYS_ENTRA_CLIENT_SECRET": "real-secret",
}


def test_flag_loads_in_entra_mode_on_surveys_dev_and_is_off_without_it():
    s = load_settings(ENTRA_ENV)
    assert s.dev_test_launch and not s.test_mode and s.entra_client_secret == "real-secret"
    assert not load_settings({k: v for k, v in ENTRA_ENV.items() if k != "SURVEYS_DEV_TEST_LAUNCH"}).dev_test_launch


@pytest.mark.parametrize("extra", [
    {"SURVEYS_WEB_DATABASE_URL": "postgresql://surveys_web@db:5432/surveys"},
    {"SURVEYS_ENV": "prod"},
    {"DEPLOY_ENV": "Production"},
])
def test_flag_refused_off_surveys_dev_or_with_prod_env_words(extra):
    with pytest.raises(RuntimeError, match="SURVEYS_DEV_TEST_LAUNCH=1 refused"):
        load_settings({**ENTRA_ENV, **extra})


class Cycles:
    def __init__(self, name):
        self.cycle = {"id": uuid.uuid4(), "name": name, "status": "draft", "closes_at": None,
                      "kind": "360", "real_run": False, "test_keys": False}

    def get_cycle(self, conn, cid):
        return self.cycle


def launch_page_status(monkeypatch, settings, name):
    monkeypatch.setattr(holders, "list_candidates", lambda conn: [])
    monkeypatch.setattr(holders, "list_cycle_holders", lambda conn, cid: [])
    monkeypatch.setattr(holders, "readiness", lambda conn, cid: {"rows": 1, "thin": [], "pending": []})
    monkeypatch.setattr(holders, "question_count", lambda conn, cid: 1)
    monkeypatch.setattr(access, "summary", lambda conn, cid: None)  # no database behind this page
    monkeypatch.setattr(access, "launch_obstacle", lambda conn, cid, actor=None: None)
    monkeypatch.setattr(cycle_frame, "unshown_questions", lambda conn, cycle: 0)
    cycles, msal = Cycles(name), FakeMsal()
    app = create_app(settings, connect=contextlib.nullcontext, repo=FakeRepo(), msal_app=msal, cycles_repo=cycles)
    client = TestClient(app, base_url="https://surveys.test", follow_redirects=False)
    client.get("/app/login")
    client.get("/app/auth/callback", params={"state": STATE, "code": "c"})  # ann = surveys_admin
    r = client.get(f"/app/admin/cycles/{cycles.cycle['id']}/launch")
    return r.status_code, r.text


def test_entra_mode_launch_needs_the_flag_or_a_test_cycle_name_in_test_mode(monkeypatch):  # rule: K10.1
    dev = replace(SETTINGS, dev_test_launch=True)
    code, text = launch_page_status(monkeypatch, dev, "TEST HR 2027")
    assert code == 200 and "На dev відповіді тестові" in text and "починається з TEST" not in text
    assert launch_page_status(monkeypatch, dev, "Annual 2027")[0] == 200  # on dev every cycle is a test cycle
    assert launch_page_status(monkeypatch, SETTINGS, "TEST HR 2027")[0] == 409  # prod: no flag, as before
    assert launch_page_status(monkeypatch, SETTINGS, "Annual 2027")[0] == 409

class Conn:
    def __init__(self, name, real_run=False):
        self.name, self.real_run = name, real_run

    def execute(self, sql, params=None):
        return type("R", (), {"fetchone": lambda s: (self.real_run,)})()


DEV_JOB_ENV = {"SURVEYS_DEV_TEST_LAUNCH": "1", job.ENV_DSN: "postgresql://surveys_aggregate@db:5432/surveys_dev"}
CID = str(uuid.uuid4())


@pytest.mark.parametrize("env,name,real", [
    (DEV_JOB_ENV, "TEST HR 2027", False),  # the dev flag + TEST cycle keep the quote fallback
    (DEV_JOB_ENV, "Annual 2027", False),  # on surveys_dev every cycle is test data (K10.1, P4.1)
    ({}, "TEST HR 2027", True),  # no flag: drop
    ({}, "Annual 2027", True),
    ({"SURVEYS_TEST_MODE": "1"}, "Annual 2027", False),  # the POC test mode, unchanged
])
def test_comment_fallback_is_kept_only_for_test_cycles_with_the_dev_flag(env, name, real):
    assert job.real_data_for(Conn(name), CID, env) is real
    assert unlock_worker.paraphraser_from_env(env, real).drop_on_fallback is real
    assert job.real_data_for(Conn(name, real_run=True), CID, env) is True  # a real cycle, whatever the job's mode


@pytest.mark.parametrize("extra", [
    {job.ENV_DSN: "postgresql://surveys_aggregate@db:5432/surveys"},
    {"SURVEYS_ENV": "prod"},
])
def test_job_refuses_the_flag_off_surveys_dev(extra):
    with pytest.raises(job.AggregateError, match="refused"):
        job.real_data_for(Conn("TEST x"), CID, {**DEV_JOB_ENV, **extra})


# --- dev sign-in gate: only surveys-grant holders on dev ---

DENIED = "Доступ до тестування на dev лише для учасників тесту. Щоб долучитися, зверніться до HR"


def gate_client(settings, scopes):
    repo = FakeRepo()
    repo.scopes = scopes
    app = create_app(settings, connect=contextlib.nullcontext, repo=repo, msal_app=FakeMsal(), cycles_repo=Cycles("x"))
    client = TestClient(app, base_url="https://surveys.test", follow_redirects=False)
    client.get("/app/login")
    client.get("/app/auth/callback", params={"state": STATE, "code": "c"})
    return client, repo


def signed_in(client):
    return "ann@x.test" in client.get("/app/").text


def test_dev_gate_lets_a_grant_holder_in():
    client, repo = gate_client(replace(SETTINGS, dev_test_launch=True), {"ann@x.test": {"surveys_hr"}})
    assert signed_in(client) and repo.signins == ["ann@x.test"]


def test_dev_gate_refuses_a_non_holder_at_callback_without_session_or_signin_marker():
    client, repo = gate_client(replace(SETTINGS, dev_test_launch=True), {"ann@x.test": set(), "bob@x.test": {"surveys_hr"}})
    r = client.get("/app/")
    assert DENIED in r.text and not signed_in(client) and repo.signins == []


def test_dev_gate_signs_out_a_holder_who_loses_the_grant():
    client, repo = gate_client(replace(SETTINGS, dev_test_launch=True), {"ann@x.test": {"surveys_hr"}})
    assert client.get("/app/account").status_code != 401
    repo.scopes["ann@x.test"] = set()
    assert client.get("/app/account").status_code == 401  # per-request re-check; session cleared
    assert not signed_in(client)


def test_flag_off_a_non_holder_signs_in_as_before():
    client, repo = gate_client(SETTINGS, {"ann@x.test": set()})
    assert signed_in(client) and repo.signins == ["ann@x.test"]
