"""HR support screen (RULES L4, L5): scope gate (`surveys_hr` only) and the mapping of refusals. The DB rules are in
tests/integration/test_surveys_reissue_db.py. Rows come from monkeypatched repo_reissue functions."""
import contextlib
import re
import uuid

import pytest
from fastapi.testclient import TestClient

from veilback.web import repo_reissue
from veilback.web.web import create_app
from test_surveys_cycle_setup import SETTINGS, FakeCycles, FakeRepo
from test_surveys_web_shell import STATE, FakeMsal

CID = uuid.uuid4()
ROW = {"reviewer": "p@x.test", "reviewer_name": "Pat P", "reviewee": "q@x.test", "reviewee_name": "Quinn Q",
       "role": "peer"}


@pytest.fixture
def client(monkeypatch):
    calls = []
    monkeypatch.setattr(repo_reissue, "list_launched", lambda conn: [{"id": CID, "name": "Річне ревʼю"}])
    monkeypatch.setattr(repo_reissue, "find_rows",
                        lambda conn, cid, q, actor: calls.append(("lookup", q, actor)) or ([ROW] if q == "p@x.test" else []))

    def reissue(conn, cid, reviewer, reviewee, role, actor):
        calls.append(("reissue", reviewer, reviewee, role, actor))
        if reviewee == "twice@x.test":
            raise repo_reissue.Refused(*repo_reissue.REFUSALS["SV103"])

    monkeypatch.setattr(repo_reissue, "reissue", reissue)
    monkeypatch.setattr(repo_reissue, "mark_done", lambda conn, cid, *a: calls.append(("done", *a)) or True)
    msal, app_repo = FakeMsal(), FakeRepo()
    app = create_app(SETTINGS, connect=contextlib.nullcontext, repo=app_repo, msal_app=msal, cycles_repo=FakeCycles())
    c = TestClient(app, base_url="https://surveys.test", follow_redirects=False)
    c.msal, c.calls = msal, calls
    return c


def sign_in(c, email):
    c.msal.email = email
    c.get("/app/login")
    c.get("/app/auth/callback", params={"state": STATE, "code": "c"})


def form(c, **over):
    token = re.search(r'name="csrf" value="([^"]+)"', c.get("/app/").text).group(1)
    return {"csrf": token, "cycle": str(CID), "reviewer": "p@x.test", "reviewee": "q@x.test", "role": "peer",
            "q": "p@x", **over}


def search(client, q, cycle=CID):
    """The address goes in the body of a POST, never in the address line."""
    return client.post("/app/admin/support/search", data={"csrf": form(client)["csrf"], "cycle": str(cycle), "q": q})


def test_L5_only_surveys_hr_opens_the_screen(client):  # rule: L5, L4
    sign_in(client, "ann@x.test")  # surveys_admin, not surveys_hr
    assert client.get("/app/admin/support").status_code == 403
    sign_in(client, "bob@x.test")  # surveys_hr
    html = search(client, "p@x.test").text
    assert "Дати повторний доступ до форми" in html and "Позначити виконаним" in html and "Pat P" in html
    assert "Виконано" not in html and "Не почав" not in html  # F-a: no state column while launched


def test_L4_lookup_is_exact_full_email_and_audited_with_the_actor(client):  # rule: L4
    sign_in(client, "bob@x.test")
    assert "Pat P" not in search(client, "p@x").text  # no prefix
    client.get("/app/admin/support", params={"cycle": str(CID)})  # empty query: nothing looked up
    assert client.calls == [("lookup", "p@x", "bob@x.test")]


def test_L5_posts_are_hr_only_and_pass_the_actor(client):  # rule: L5, L4
    sign_in(client, "ann@x.test")
    assert client.post("/app/admin/support/reissue", data=form(client)).status_code == 403
    assert client.calls == []
    sign_in(client, "bob@x.test")
    r = client.post("/app/admin/support/reissue", data=form(client))
    assert r.status_code == 303 and "msg=ok" in r.headers["location"]
    r = client.post("/app/admin/support/done", data=form(client))
    assert "msg=ok" in r.headers["location"]
    assert client.calls == [("reissue", "p@x.test", "q@x.test", "peer", "bob@x.test"),
                            ("done", "p@x.test", "q@x.test", "peer", "bob@x.test")]


def test_L5_refusal_looks_like_success_no_hint_of_done(client):  # rule: L5, L4 (F-a)
    sign_in(client, "bob@x.test")
    r = client.post("/app/admin/support/reissue", data=form(client, reviewee="twice@x.test"))
    assert "msg=ok" in r.headers["location"]
    html = client.get("/app/admin/support", params={"cycle": str(CID), "msg": "ok"}).text
    assert "Запит оброблено" in html
    assert "<script>" not in client.get("/app/admin/support", params={"msg": "<script>"}).text  # never echoed


def test_L5_bad_role_or_cycle_is_400_not_a_write(client):  # rule: L5
    sign_in(client, "bob@x.test")
    assert client.post("/app/admin/support/reissue", data=form(client, role="boss")).status_code == 400
    assert client.post("/app/admin/support/done", data=form(client, cycle="nope")).status_code == 400
    assert client.calls == []
