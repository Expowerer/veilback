"""Person identity = (tenant id, immutable account id), not the address (RULES W3). Unit level: the token -> identity step
and the web flow around it. The SQL (bind_identity, key-based grants/reports, the migration backfill) is Postgres-tier."""
import contextlib

import pytest
from fastapi.testclient import TestClient
from test_surveys_web_shell import SETTINGS, STATE, FakeMsal, FakeRepo, sign_in

from veilback.web import auth
from veilback.web.web import create_app


def identity(msal, tenant="tid"):
    stash = auth.FlowStash()
    _, nonce = auth.start_sign_in(msal, "https://x/cb", stash)
    return auth.complete_sign_in(msal, stash, {"state": STATE}, nonce, tenant)


def make(repo=None):
    repo, msal = repo or FakeRepo(), FakeMsal()
    app = create_app(SETTINGS, connect=contextlib.nullcontext, repo=repo, msal_app=msal)
    return TestClient(app, base_url="https://surveys.test", follow_redirects=False), repo, msal


def test_w3_identity_is_tenant_plus_oid_and_the_address_is_only_an_attribute():  # rule: W3
    msal = FakeMsal()
    msal.oid = "OID-1"
    who = identity(msal)
    assert (who.tenant_id, who.account_id, who.email, who.key) == ("tid", "oid-1", "ann@x.test", "tid:oid-1")
    msal.email = "ann.renamed@x.test"  # same account, new address: same identity key
    assert identity(msal).key == who.key


def test_w3_sub_only_when_there_is_no_oid_and_no_id_at_all_is_refused():  # rule: W3
    msal = FakeMsal()
    msal.oid, msal.sub = "", "Sub-9"
    assert identity(msal).account_id == "sub-9"
    msal.sub = None
    with pytest.raises(auth.SignInError):
        identity(msal)


def test_w3_guest_accounts_are_refused():  # rule: W3 (policy: members of the tenant only)
    msal = FakeMsal()
    msal.acct = "1"
    with pytest.raises(auth.SignInError):
        identity(msal)
    msal.acct, msal.upn, msal.email = None, "ann_x.test#EXT#@t.onmicrosoft.com", "ann_x.test#ext#@t.onmicrosoft.com"
    with pytest.raises(auth.SignInError):
        identity(msal)


def test_w3_login_binds_by_account_not_by_address_and_a_rename_keeps_the_session():  # rule: W3
    client, repo, msal = make()
    msal.oid = "o-ann"
    sign_in(client, msal)
    assert repo.bind_calls == [("tid", "o-ann", "ann@x.test")]
    assert "ann@x.test" in client.get("/app/").text
    repo.people = {"ann.new@x.test", "bob@x.test"}  # the directory renamed her; the bound account follows
    repo.bound[("tid", "o-ann")] = "ann.new@x.test"
    assert "ann.new@x.test" in client.get("/app/").text


def test_w3_a_new_account_on_a_bound_persons_address_inherits_nothing():  # rule: W3
    client, repo, msal = make()
    msal.oid = "o-ann"
    sign_in(client, msal)  # ann's account is bound to ann@x.test
    other, _, msal2 = make(repo)
    msal2.oid = "o-someone-else"  # reused address / second tenant / rehire with a new account: same address, new account
    sign_in(other, msal2, "ann@x.test")
    assert "Your account is not in the directory" in other.get("/app/").text
    assert not other.get("/app/").text.count("Cycle One")
    msal2.tid = "another-tenant"  # wrong tenant is refused before any binding
    sign_in(other, msal2, "bob@x.test")
    assert [c[1] for c in repo.bind_calls] == ["o-ann", "o-someone-else"]
