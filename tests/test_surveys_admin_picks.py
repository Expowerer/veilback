"""Admin-picks reviewer mode (lane S): only a surveys_admin writes peer rows, and the group threshold does not move."""
import pytest

from veilback.web import repo_nominate
from test_surveys_nominate import CID, env  # noqa: F401  (the fixture)
from test_surveys_report_build import _build, _sub


@pytest.fixture
def admin_env(env, monkeypatch):  # noqa: F811
    client, fake, sign_in = env
    monkeypatch.setattr(repo_nominate, "pick_cycle", lambda conn, cid=None: {
        "id": CID, "name": "Draft", "status": "draft", "closes_at": None, "reviewer_mode": "admin"})
    return client, fake, sign_in


def test_admin_mode_refuses_employee_and_manager_writes_and_hides_the_lists(admin_env, monkeypatch):
    client, fake, sign_in = admin_env
    for who, reviewee in (("bob@x.test", "bob@x.test"), ("mia@x.test", "dan@x.test")):  # worker, manager
        token = sign_in(who)
        assert client.post("/app/nominate/add", data={"cycle": str(CID), "colleague": "cat@x.test",
                                                      "reviewee": reviewee, "csrf": token}).status_code == 404
        decide = {"cycle": str(CID), "reviewee": reviewee, "reviewer": "cat@x.test", "action": "approve", "csrf": token}
        assert client.post("/app/nominate/decide", data=decide).status_code == 404
        assert client.get(f"/app/nominate?cycle={CID}").status_code == 404
        assert "Зараз немає циклу" in client.get("/app/nominate").text  # a draft the admin is still preparing is not offered
    monkeypatch.setattr(repo_nominate, "pick_cycle", lambda conn, cid=None: {
        "id": CID, "name": "Live", "status": "launched", "closes_at": None, "reviewer_mode": "admin"})
    token = sign_in("bob@x.test")
    assert client.post("/app/nominate/add", data={"cycle": str(CID), "colleague": "cat@x.test", "csrf": token}).status_code == 403
    assert "Зараз немає циклу" in client.get("/app/nominate").text  # nothing to do there, so it is not offered
    page = client.get(f"/app/nominate?cycle={CID}").text
    assert "призначає адміністратор" in page and "Запропонувати" not in page
    assert fake.rows == [] and fake.decided == []


def test_admin_mode_admin_assigns_approved_rows_and_sees_the_short_list_marker(admin_env):
    client, fake, sign_in = admin_env
    token = sign_in("ann@x.test")
    r = client.post("/app/nominate/add", data={"cycle": str(CID), "colleague": "cat@x.test",
                                               "reviewee": "bob@x.test", "csrf": token})
    assert r.status_code == 303
    assert fake.rows == [{"reviewee": "bob@x.test", "reviewer": "cat@x.test", "approved": True,
                          "nominated_by": "ann@x.test"}]
    assert "менше 3 колег" in client.get("/app/nominate").text  # min count still stated to the admin


def test_admin_assigned_peer_group_is_still_hidden_below_k_and_shown_from_k():
    two = _build([_sub("b@x", "peer", s) for s in (3, 4)])
    three = _build([_sub("b@x", "peer", s) for s in (3, 4, 5)])
    assert two.reports["b@x"]["questions"][0]["groups"]["peer"] == {"shown": False}
    assert three.reports["b@x"]["questions"][0]["groups"]["peer"]["shown"] is True
