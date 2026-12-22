"""A failed sign-in logs ONE line with a fixed reason class, and never an e-mail, a token or any claim value."""
import contextlib
import logging

import pytest
from fastapi.testclient import TestClient

from veilback.web import auth
from veilback.web.web import create_app
from test_surveys_web_shell import SETTINGS, STATE, FakeRepo, FakeMsal, sign_in


def records(caplog):
    return [r for r in caplog.records if r.name == "surveys.web" and "sign-in failed" in r.getMessage()]


def make(msal):
    app = create_app(SETTINGS, connect=contextlib.nullcontext, repo=FakeRepo(), msal_app=msal)
    return TestClient(app, base_url="https://surveys.test", follow_redirects=False)


@pytest.mark.parametrize("setup,reason", [
    (lambda m: setattr(m, "omit_email", True), "no_email_claim"),
    (lambda m: setattr(m, "tid", "other-tenant"), "wrong_tenant"),
    (lambda m: setattr(m, "upn", "someone.else@x.test"), "email_mismatch"),
    (lambda m: setattr(m, "acct", "1"), "guest_account"),
    (lambda m: (setattr(m, "oid", ""), setattr(m, "sub", "")), "no_account_id"),
])
def test_reason_class_is_logged_and_the_page_message_stays_generic(caplog, setup, reason):
    msal = FakeMsal()
    setup(msal)
    c = make(msal)
    with caplog.at_level(logging.INFO, logger="surveys.web"):
        sign_in(c, msal, "ann@x.test")
    recs = records(caplog)
    assert [r.getMessage() for r in recs] == [f"sign-in failed: reason={reason}"]
    assert "Не вдалося увійти." in c.get("/app/").text


def test_not_in_directory_logs_its_reason_without_the_address(caplog):
    msal = FakeMsal()
    c = make(msal)
    with caplog.at_level(logging.DEBUG, logger="surveys.web"):
        sign_in(c, msal, "eve.secret@x.test")
    assert [r.getMessage() for r in records(caplog)] == ["sign-in failed: reason=not_in_directory"]
    ours = " ".join(r.getMessage() for r in caplog.records if r.name.startswith("surveys"))
    assert "eve.secret" not in ours and "oid-eve" not in ours


def test_wrong_browser_and_unknown_state_and_idp_error_log_no_token_or_error_text(caplog):
    msal = FakeMsal()
    secret_error = "AADSTS-secret-detail-token-abc123"
    msal.acquire_token_by_auth_code_flow = lambda flow, params: {"error": secret_error}
    c = make(msal)
    with caplog.at_level(logging.DEBUG):
        c.get("/app/login")
        c.get("/app/auth/callback", params={"state": "nope", "code": "SECRETCODE"})  # unknown state
        c.cookies.clear()
        c.get("/app/login")
        c.cookies.clear()  # no pre-auth cookie: wrong browser
        c.get("/app/auth/callback", params={"state": STATE, "code": "SECRETCODE"})
        c.get("/app/login")
        c.get("/app/auth/callback", params={"state": STATE, "code": "SECRETCODE"})  # IdP error
    reasons = [r.getMessage() for r in records(caplog)]
    assert reasons == ["sign-in failed: reason=unknown_state", "sign-in failed: reason=wrong_browser",
                       "sign-in failed: reason=idp_error"]
    ours = " ".join(r.getMessage() for r in caplog.records if r.name.startswith("surveys"))  # not the test client's own log
    assert "SECRETCODE" not in ours and secret_error not in ours


def test_every_signin_error_carries_a_fixed_reason_class():
    assert auth.SignInError("x").reason == "other"
    with pytest.raises(auth.SignInError) as exc:
        auth.pick_test_user("nobody@x.test", ["a@x.test"])
    assert exc.value.reason == "not_test_user" and "nobody" not in exc.value.reason
