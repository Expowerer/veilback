"""Revoked grants and stale copies: view-as follows current grants (not the session), real-cycle mode refuses
impersonation, and privileged actions stop when a synced copy is too old (ballot flow stays open). No DB: the
sync_status SQL and the transactional stamp are proven on the Postgres tier."""
import dataclasses

import pytest

from veilback.web import dev_gate
from veilback.web.settings import load_settings
from test_surveys_web_shell import CYCLE
from test_surveys_view_as import ADMIN, DEV, DEV_ENV, Repo, csrf_of, make, msal, sign_in, start  # noqa: F401

REAL_CYCLE = dataclasses.replace(DEV, impersonation=False)


def revoked_session(msal):
    repo = Repo()
    c = make(msal, repo=repo)
    sign_in(c, msal, ADMIN)
    assert c.get("/app/view-as").status_code == 200
    c.csrf = csrf_of(c)
    repo.scopes[ADMIN] = set()  # the last grant is revoked, the session is still valid
    return c, repo


def test_picker_start_and_routes_refused_after_the_last_grant_is_revoked(msal):
    c, repo = revoked_session(msal)
    r = c.get("/app/view-as?q=bo")
    assert r.status_code == 403 and "Bob" not in r.text and "bob@x.test" not in r.text
    assert c.post("/app/view-as", data={"email": "bob@x.test", "csrf": c.csrf}).status_code == 403
    assert repo.audit == [] and "view_as" not in c.cookies.get("surveys_session", "")
    assert c.get("/app/screen/admin").status_code in (401, 403)


def test_an_open_view_as_session_ends_when_the_operator_loses_every_grant(msal):
    repo = Repo()
    c = make(msal, repo=repo)
    sign_in(c, msal, ADMIN)
    start(c)
    assert "Ви переглядаєте як" in c.get("/app/account", headers={"accept": "text/html"}).text
    repo.scopes[ADMIN] = set()
    assert c.get("/app/account", headers={"accept": "text/html"}).status_code == 303  # signed out


def test_real_cycle_mode_refuses_view_as_entirely(msal):
    c = make(msal, REAL_CYCLE)
    sign_in(c, msal, ADMIN)
    assert c.get("/app/view-as").status_code == 404
    assert c.post("/app/view-as", data={"email": "bob@x.test", "csrf": csrf_of(c)}).status_code == 404
    assert "Переглянути як" not in c.get("/app/account").text


def test_env_allowlist_without_the_impersonation_switch_is_refused():
    env = {k: v for k, v in DEV_ENV.items() if k != "SURVEYS_ALLOW_IMPERSONATION"}
    with pytest.raises(RuntimeError, match="real-cycle"):
        load_settings(env)
    assert load_settings({k: v for k, v in env.items() if k != "SURVEYS_VIEW_AS_ADMINS"}).impersonation is False


# --- stale copies -------------------------------------------------------------------------------------------------

def stale_client(msal, ages, settings=DEV):
    repo = Repo()
    repo.ages = ages
    c = make(msal, dataclasses.replace(settings, impersonation=True), repo=repo)
    sign_in(c, msal, "ann@x.test")  # holds surveys_hr
    return c


@pytest.mark.parametrize("ages,refused", [
    ({"directory": 60.0, "grants": 60.0}, False),           # fresh
    ({"directory": 60.0, "grants": 90000.0}, True),         # grants older than 24h
    ({"directory": 90000.0, "grants": 60.0}, True),         # directory older than 24h
    ({"grants": 60.0}, True),                               # directory never synced
    ({}, True),                                             # nothing ever synced
])
def test_privileged_screen_follows_the_age_of_both_copies(msal, ages, refused):
    c = stale_client(msal, ages)
    r = c.get("/app/screen/hr")
    assert (r.status_code == 503) is refused
    if refused:
        assert "Зараз цю дію виконати не можна" in r.json()["detail"]


def test_ballot_flow_and_ordinary_pages_stay_open_when_copies_are_stale(msal):
    c = stale_client(msal, {})
    assert c.get("/app/account").status_code == 200
    assert c.get("/app/").status_code == 200
    r = c.post(f"/app/cycles/{CYCLE}/ballots", content=b"not json", headers={"x-csrf-token": csrf_of(c)})
    assert r.status_code == 400  # reaches the issuance handler's own validation, not the freshness refusal
    assert not dev_gate.privileged_path(f"/app/cycles/{CYCLE}/ballots") and dev_gate.privileged_path("/app/launch/x")


def test_only_the_respondent_pulse_paths_join_the_ballot_flow():
    for path in ("", "/", f"/answer/{CYCLE}", f"/answer/{CYCLE}/keys", f"/answer/{CYCLE}/ballot"):
        assert not dev_gate.privileged_path("/app/pulse" + path), path
    for path in ("/new", "/results", "/series", f"/series/{CYCLE}", f"/series/{CYCLE}/waves", f"/waves/{CYCLE}", f"/waves/{CYCLE}/launch",
                 f"/waves/{CYCLE}/close", f"/waves/{CYCLE}/results", f"/waves/{CYCLE}/results.csv", "/answer", f"/answer/{CYCLE}/x"):
        assert dev_gate.privileged_path("/app/pulse" + path), path


def test_max_age_is_configurable_and_validated():
    assert load_settings({**DEV_ENV, "SURVEYS_SYNC_MAX_AGE_SECONDS": "600"}).sync_max_age_seconds == 600
    assert load_settings(DEV_ENV).sync_max_age_seconds == 86400
    with pytest.raises(RuntimeError):
        load_settings({**DEV_ENV, "SURVEYS_SYNC_MAX_AGE_SECONDS": "0"})


def test_view_as_start_is_refused_when_copies_are_stale(msal):
    c = stale_client(msal, {"directory": 1.0})
    c.get("/app/logout")
    sign_in(c, msal, ADMIN)
    assert c.get("/app/view-as").status_code == 503
