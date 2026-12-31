"""The "Вхід і бюлетень" screen: ballot state per own form, test-mode honesty, nav link, CSP-safe script."""
import contextlib
import pathlib
import re
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from veilback.web import web
from veilback.web.screens import answer_form, signin_ballot
from veilback.web.screens.signin_ballot import ballot_state
from veilback.web.web import create_app
from test_surveys_web_shell import CYCLE, SETTINGS, FakeMsal, FakeRepo, sign_in


def row(reviewee, done, issued):
    return {"cycle_id": CYCLE, "cycle_name": "Cycle One", "reviewee": reviewee, "role": "peer", "done": done,
            "issued": issued, "reviewee_name": reviewee.split("@")[0].title()}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(signin_ballot, "list_ballot_rows", lambda conn, email: [
        row("bob@x.test", False, False), row("cat@x.test", False, True), row("dan@x.test", True, True)])
    msal = FakeMsal()
    c = TestClient(create_app(SETTINGS, connect=contextlib.nullcontext, repo=FakeRepo(), msal_app=msal),
                   base_url="https://surveys.test", follow_redirects=False)
    sign_in(c, msal)
    return c


def test_state_per_row_comes_from_done_and_issuance():  # rules: D1, F4
    assert [ballot_state(r) for r in (row("a", False, False), row("a", False, True), row("a", True, True))] == [
        "none", "issued", "done"]


def test_page_shows_each_forms_ballot_state_and_the_nav_link(client):  # rules: D1, B8, F6
    html = client.get("/app/signin").text
    assert "Ще не надіслано" in html and "Надіслано ✓" in html
    assert "SSO" not in html and "cookie" not in html and "дозвіл" not in html  # 0.1.23: no machinery on this page
    trust = (pathlib.Path(signin_ballot.__file__).parents[1] / "templates" / "trust.html").read_text(encoding="utf-8")
    assert "Вона не знає, яка відповідь ваша." in trust and "Самооцінка й відповідь керівника не анонімні." in trust
    assert re.search(r'<a class="nav on" href="/app/signin">', html)  # the nav entry is a live link, current here
    assert 'data-browser-key="sv-ballot:' in html  # the browser-side cell is filled by the script, not the server


def test_script_is_external_with_sri_and_no_inline(client):  # rule: W5
    r = client.get("/app/signin")
    assert f'integrity="{signin_ballot.BALLOT_JS_SRI}"' in r.text
    assert "unsafe-inline" not in r.headers["content-security-policy"]
    assert not re.findall(r"<script(?![^>]*\bsrc=)[^>]*>", r.text)


def test_test_mode_names_no_sign_in_machinery(monkeypatch):
    monkeypatch.setattr(signin_ballot, "list_ballot_rows", lambda conn, email: [])
    app = create_app(replace(SETTINGS, test_mode=True), connect=contextlib.nullcontext, repo=FakeRepo())
    c = TestClient(app, base_url="https://surveys.test", follow_redirects=False)
    monkeypatch.setattr(web, "list_test_users", lambda conn: [{"work_email": "ann@x.test", "display_name": "Ann"}])
    tok = re.search(r'name="csrf" value="([^"]+)"', c.get("/app/login").text).group(1)
    c.post("/app/test-login", data={"email": "ann@x.test", "csrf": tok})
    page = c.get("/app/signin")
    assert page.status_code == 200 and "SSO" not in page.text and "Моя участь" in page.text


@pytest.mark.parametrize("test_mode", [True, False])
def test_form_links_carry_the_launch_code_in_the_fragment_in_test_mode_only(monkeypatch, test_mode):  # rule: F2
    from veilback.web import repo_web
    from veilback.web.screens import answer_form
    from veilback.core.blind_ballot import keyset_code
    roles = ("self", "manager", "peer", "report")
    der = {r: bytes([i + 1]) * 40 for i, r in enumerate(roles)}
    monkeypatch.setattr(signin_ballot, "list_ballot_rows", lambda conn, email: [row("bob@x.test", False, False)])
    monkeypatch.setattr(repo_web, "list_cycle_keys", lambda conn, cid, email: [
        {"role": r, "sign_public_key": der[r]} for r in roles])
    monkeypatch.setattr(answer_form, "get_hpke_key", lambda conn, cid, email: {"hpke_public_key": b"\x09" * 32})
    monkeypatch.setattr(answer_form, "list_reviews", lambda conn, email: [
        {**row("bob@x.test", False, False)}])
    app = create_app(replace(SETTINGS, test_mode=test_mode), connect=contextlib.nullcontext, repo=FakeRepo(),
                     msal_app=(msal := FakeMsal()))
    c = TestClient(app, base_url="https://surveys.test", follow_redirects=False)
    if test_mode:
        monkeypatch.setattr(web, "list_test_users", lambda conn: [{"work_email": "ann@x.test", "display_name": "Ann"}])
        tok = re.search(r'name="csrf" value="([^"]+)"', c.get("/app/login").text).group(1)
        c.post("/app/test-login", data={"email": "ann@x.test", "csrf": tok})
    else:
        sign_in(c, msal)
    want = f"/app/reviews/a/{answer_form.assignment_handle(CYCLE, 'peer', 'bob@x.test')}"  # N4: a handle, not the reviewee
    code = keyset_code(der, b"\x09" * 32)
    for page in ("/app/signin", "/app/reviews"):
        html = c.get(page).text
        assert (f'href="{want}#k={code}"' in html) == test_mode, page
        assert test_mode or f'href="{want}"' in html


@pytest.mark.parametrize("dev_flag, name, carries", [
    (True, "TEST HR round", True), (True, "Real cycle", True), (False, "TEST HR round", False), (False, "Real cycle", False)])
def test_dev_flag_puts_the_code_in_links_of_every_cycle(monkeypatch, dev_flag, name, carries):  # rule: F2
    from veilback.web import repo_web
    from veilback.core.blind_ballot import keyset_code
    roles = ("self", "manager", "peer", "report")
    der = {r: bytes([i + 1]) * 40 for i, r in enumerate(roles)}
    named = {**row("bob@x.test", False, False), "cycle_name": name}
    monkeypatch.setattr(signin_ballot, "list_ballot_rows", lambda conn, email: [named])
    monkeypatch.setattr(answer_form, "list_reviews", lambda conn, email: [named])
    monkeypatch.setattr(answer_form, "get_hpke_key", lambda conn, cid, email: {"hpke_public_key": b"\x09" * 32})
    keys = lambda conn, cid, email: [{"role": r, "sign_public_key": der[r]} for r in roles]  # noqa: E731
    monkeypatch.setattr(repo_web, "list_cycle_keys", keys)
    repo = FakeRepo()
    repo.list_cycle_keys = keys  # the landing page asks the repo it was built with
    repo.list_my_cycles = lambda conn, email: [{"id": CYCLE, "name": name}]
    msal = FakeMsal()
    c = TestClient(create_app(replace(SETTINGS, dev_test_launch=dev_flag), connect=contextlib.nullcontext, repo=repo,
                              msal_app=msal), base_url="https://surveys.test", follow_redirects=False)
    sign_in(c, msal)
    want = f"/app/reviews/a/{answer_form.assignment_handle(CYCLE, 'peer', 'bob@x.test')}"
    code = keyset_code(der, b"\x09" * 32)
    assert re.fullmatch(r"[0-9a-f]{64}", code)
    for page in ("/app/", "/app/signin", "/app/reviews"):
        html = c.get(page).text
        assert f'href="{want}"' in html or f'href="{want}#k={code}"' in html, page
        assert (f'href="{want}#k={code}"' in html) == carries, page


@pytest.mark.parametrize("rows, says", [
    ([(False, False)], "Ви ще нічого не надсилали."), ([(True, True)], "Усі ваші форми надіслано."),
    ([(True, True), (False, False)], "Частину форм уже надіслано."),
    ([(True, True), (False, True)], "Якщо вона не дійшла, напишіть HR.")])
def test_only_a_form_that_was_started_and_not_sent_sends_the_person_to_hr(client, monkeypatch, rows, says):
    monkeypatch.setattr(signin_ballot, "list_ballot_rows", lambda conn, email: [
        row(f"p{i}@x.test", done, issued) for i, (done, issued) in enumerate(rows)])
    page = client.get("/app/signin").text
    texts = ("Ви ще нічого не надсилали.", "Усі ваші форми надіслано.", "Частину форм уже надіслано.", "напишіть HR")
    assert says in page and sum(t in page for t in texts) == 1
