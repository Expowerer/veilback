"""Run mode real|test|dev: one env value, aliases, refusals, and every dev/test feature off in real mode."""
import dataclasses
import logging
import uuid

import pytest

from veilback.core import run_mode as rm
from veilback.jobs import ai_paraphrase
from veilback.web import dev_fake_fill, holders
from veilback.web.settings import load_settings
from test_surveys_view_as import ADMIN, DEV, SETTINGS, csrf_of, make, msal, sign_in  # noqa: F401  (fixtures)

BASE = {
    "SURVEYS_WEB_DATABASE_URL": "postgresql://surveys_web@db:5432/surveys_dev", "SURVEYS_SESSION_SECRET": "s" * 32,
    "SURVEYS_BASE_URL": "http://localhost:18090",
    "SURVEYS_ENTRA_TENANT_ID": "7f1c0a3e-1b7d-4c1c-9d54-2f6a1a1b2c3d", "SURVEYS_ENTRA_CLIENT_ID": "cid",
}
REAL_ENV = {**BASE, "SURVEYS_ENTRA_CLIENT_SECRET": "x"}
CYCLE = {"name": "TEST Річне ревʼю", "status": "draft"}


@pytest.mark.parametrize("env,expected", [
    ({}, "real"), ({"SURVEYS_RUN_MODE": " Real "}, "real"), ({"SURVEYS_RUN_MODE": "test"}, "test"),
    ({"SURVEYS_RUN_MODE": "dev"}, "dev"), ({"SURVEYS_RUN_MODE": ""}, "real"),
    ({"SURVEYS_TEST_MODE": "1"}, "test"), ({"SURVEYS_DEV_TEST_LAUNCH": "1"}, "dev"),
    ({"SURVEYS_TEST_MODE": "0"}, "real"),
    ({"SURVEYS_RUN_MODE": "test", "SURVEYS_TEST_MODE": "1"}, "test"),
])
def test_mode_and_aliases(env, expected):
    assert rm.run_mode(env) == expected


@pytest.mark.parametrize("env", [
    {"SURVEYS_RUN_MODE": "prod"}, {"SURVEYS_RUN_MODE": "1"},
    {"SURVEYS_RUN_MODE": "real", "SURVEYS_TEST_MODE": "1"},  # a legacy flag never loosens an explicit real
    {"SURVEYS_RUN_MODE": "real", "SURVEYS_DEV_TEST_LAUNCH": "1"},
    {"SURVEYS_RUN_MODE": "test", "SURVEYS_DEV_TEST_LAUNCH": "1"},
    {"SURVEYS_TEST_MODE": "1", "SURVEYS_DEV_TEST_LAUNCH": "1"},
])
def test_invalid_or_contradictory_mode_refuses_start(env):
    with pytest.raises(rm.RunModeError):
        rm.run_mode(env)
    with pytest.raises(rm.RunModeError):
        load_settings({**REAL_ENV, **env})


def test_settings_follow_the_mode():
    real = load_settings(REAL_ENV)
    assert not real.test_mode and not real.dev_test_launch
    assert load_settings({**BASE, "SURVEYS_RUN_MODE": "test"}).test_mode
    dev = load_settings({**REAL_ENV, "SURVEYS_RUN_MODE": "dev"})
    assert dev.dev_test_launch and not dev.test_mode


def test_dev_mode_keeps_the_dev_database_rule():
    with pytest.raises(RuntimeError, match="refused"):
        load_settings({**REAL_ENV, "SURVEYS_RUN_MODE": "dev",
                       "SURVEYS_WEB_DATABASE_URL": "postgresql://surveys_web@db:5432/surveys"})


def test_real_mode_dev_routes_do_not_exist(msal):
    c = make(msal, SETTINGS)
    sign_in(c, msal, "ann@x.test")
    assert c.app.state.run_mode == "real"
    assert c.post(f"/app/admin/progress/{uuid.uuid4()}/fake-fill", data={"csrf": csrf_of(c), "share": "70"}).status_code == 404
    assert c.post("/app/view-as", data={"email": "bob@x.test", "csrf": csrf_of(c)}).status_code in (404, 405)


def test_dev_and_test_apps_report_their_mode(msal):
    assert make(msal, DEV).app.state.run_mode == "dev"
    assert make(msal, dataclasses.replace(SETTINGS, test_mode=True)).app.state.run_mode == "test"


def test_startup_log_names_the_mode_and_features(msal, caplog):
    with caplog.at_level(logging.INFO, logger="surveys.web"):
        make(msal, SETTINGS)
    assert "run mode: real; off: dev fake fill" in caplog.text and "outside-AI" in caplog.text


def test_real_mode_refuses_every_launch_path_even_for_a_test_name():
    with pytest.raises(holders.Refused):
        holders.require_test_cycle(CYCLE, False, False)
    with pytest.raises(holders.Refused):  # 2-of-2 holders and the TEST name are not an admission either
        holders.check_launch(CYCLE, False, ["a@x.test", "b@x.test"], {}, allow_two=False)
    holders.require_test_cycle(CYCLE, True, False)  # test mode: available
    holders.require_test_cycle({"name": "any"}, False, True)  # dev: available


def test_fake_fill_refuses_outside_dev_mode(monkeypatch):
    for env in ({}, {"SURVEYS_RUN_MODE": "test"}):
        for k in ("SURVEYS_RUN_MODE", "SURVEYS_TEST_MODE", "SURVEYS_DEV_TEST_LAUNCH"):
            monkeypatch.delenv(k, raising=False)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        with pytest.raises(rm.RunModeError):
            dev_fake_fill.start_background(None, b"k", uuid.uuid4(), [])


def test_ai_paraphrase_refuses_a_key_in_real_mode_only():
    for key_args in ({"api_key": "k"}, {"api_key": None, "openrouter_key": "k"}):
        with pytest.raises(rm.RunModeError):
            ai_paraphrase.make_paraphraser(env={}, **key_args)
        for mode in ("test", "dev"):
            assert ai_paraphrase.make_paraphraser(env={"SURVEYS_RUN_MODE": mode}, **key_args) is not None
    assert ai_paraphrase.make_paraphraser(None, env={}) is not None  # no key = nothing leaves the process
