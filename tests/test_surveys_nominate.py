"""Unit tests (TestClient, fake SQL layer, no DB) of the nomination screen: RULES N1-N5. SQL: tests/integration."""
import contextlib
import re
import uuid

import psycopg
import pytest
from fastapi.testclient import TestClient

from veilback.web import repo_nominate
from veilback.web.screens import nominate
from veilback.web.web import create_app
from test_surveys_cycle_setup import SETTINGS, FakeRepo
from test_surveys_web_shell import STATE, FakeMsal

CID = uuid.uuid4()
PEOPLE = [{"work_email": e, "display_name": n, "department": "Dev"} for e, n in (
    ("ann@x.test", "Ann Admin"), ("bob@x.test", "Bob B"), ("cat@x.test", "Cat C"), ("dan@x.test", "Dan D"),
    ("mia@x.test", "Mia Manager"), ("dup1@x.test", "Same Name"), ("dup2@x.test", "Same Name"))]


def test_n2_resolve_colleague():  # rule: N2
    r = nominate.resolve_colleague
    assert r("CAT@x.test", PEOPLE, "bob@x.test") == ("cat@x.test", None)
    assert r(" cat c ", PEOPLE, "bob@x.test") == ("cat@x.test", None)
    assert r("bob@x.test", PEOPLE, "bob@x.test")[0] is None  # not oneself
    assert r("Same Name", PEOPLE, "bob@x.test")[0] is None  # ambiguous name
    assert r("nobody", PEOPLE, "bob@x.test")[0] is None and r("", PEOPLE, "bob@x.test")[0] is None


def test_n2_duplicate_and_max():  # rule: N2
    assert nominate.check_add("cat@x.test", ["cat@x.test"])
    assert nominate.check_add("cat@x.test", [f"p{i}@x.test" for i in range(nominate.MAX_PEERS)])
    assert nominate.check_add("cat@x.test", ["dan@x.test"]) is None


def test_n3_status_chip():  # rule: N3
    row = {"approved": False, "nominated_by": "bob@x.test", "reviewee": "bob@x.test"}
    assert nominate.status_of(row)[1] == "Очікує рішення"
    assert nominate.status_of({**row, "approved": True})[1] == "Затверджено"
    assert nominate.status_of({**row, "approved": True, "nominated_by": "mia@x.test"})[1] == "Додано керівником"
    assert nominate.status_of({**row, "approved": True, "nominated_by": None})[1] == "Затверджено"  # seeded row


class FakeNom:
    """Stand-in for the SQL layer. Rights live in the SQL (integration tests); here only a scripted answer."""

    def __init__(self):
        self.rows = []  # {"reviewee", "reviewer", "approved", "nominated_by"}
        self.decide_ok = True
        self.decided = []

    def pick_cycle(self, conn, cid=None):
        return {"id": CID, "name": "Test cycle", "status": "launched", "closes_at": None}

    def directory_people(self, conn):
        return PEOPLE

    def get_person(self, conn, email):
        return {"work_email": email, "display_name": "X", "manager_email": "mia@x.test",
                "manager_name": "Mia Manager", "manager_department": "Dev"}

    def reviewees(self, conn, cid, manager=None):
        everyone = [{"work_email": e, "display_name": e} for e in ("bob@x.test", "dan@x.test")]
        return everyone if manager is None else [p for p in everyone if p["work_email"] == "dan@x.test"
                                                 and manager == "mia@x.test"]

    def list_nominations(self, conn, cid, emails):
        return [dict(r, name=r["reviewer"], department=None) for r in self.rows if r["reviewee"] in emails]

    def add_peer(self, conn, cid, reviewee, reviewer, by, approved, mx):
        self.rows.append({"reviewee": reviewee, "reviewer": reviewer, "approved": approved, "nominated_by": by})
        return True

    fixed = frozenset()  # (reviewee, reviewer) pairs that hold a manager/report row (W4)

    def holds_fixed_role(self, conn, cid, reviewee, reviewer):
        return (reviewee.lower(), reviewer.lower()) in self.fixed

    def approve(self, *a):
        self.decided.append(("approve", *a))
        return self.decide_ok

    def remove(self, *a):
        self.decided.append(("remove", *a))
        return self.decide_ok


@pytest.fixture
def env(monkeypatch):
    fake, msal, repo = FakeNom(), FakeMsal(), FakeRepo()
    repo.scopes.update({"bob@x.test": set(), "mia@x.test": set(), "dan@x.test": set(), "zed@x.test": set()})
    for name in ("pick_cycle", "directory_people", "get_person", "reviewees", "list_nominations", "add_peer",
                 "approve", "remove", "holds_fixed_role"):
        monkeypatch.setattr(repo_nominate, name, getattr(fake, name))
    app = create_app(SETTINGS, connect=contextlib.nullcontext, repo=repo, msal_app=msal)
    client = TestClient(app, base_url="https://surveys.test", follow_redirects=False)

    def sign_in(email):
        msal.email = email
        client.get("/app/login")
        client.get("/app/auth/callback", params={"state": STATE, "code": "c"})
        return re.search(r'name="csrf" value="([^"]+)"', client.get("/app/").text).group(1)
    return client, fake, sign_in


def test_n1_add_stores_a_pending_row_with_csrf(env):  # rule: N1, N2
    client, fake, sign_in = env
    assert client.get("/app/nominate").status_code == 401
    token = sign_in("bob@x.test")
    data = {"cycle": str(CID), "colleague": "cat@x.test"}
    assert client.post("/app/nominate/add", data=data).status_code == 403  # no CSRF token
    assert client.post("/app/nominate/add", data={**data, "csrf": token}).status_code == 303
    assert fake.rows == [{"reviewee": "bob@x.test", "reviewer": "cat@x.test", "approved": False,
                          "nominated_by": "bob@x.test"}]
    assert client.post("/app/nominate/add", data={**data, "csrf": token}).status_code == 400  # duplicate
    assert client.post("/app/nominate/add", data={**data, "colleague": "bob@x.test", "csrf": token}).status_code == 400
    page = client.get("/app/nominate")
    assert page.status_code == 200 and "Очікує рішення" in page.text and "Запропонувати" in page.text


def test_n4_add_for_someone_else_needs_manager_or_admin(env):  # rule: N4, N5
    client, fake, sign_in = env
    token = sign_in("zed@x.test")  # neither manager of dan nor admin
    data = {"cycle": str(CID), "colleague": "cat@x.test", "reviewee": "dan@x.test", "csrf": token}
    assert client.post("/app/nominate/add", data=data).status_code == 403
    token = sign_in("mia@x.test")  # dan's manager: stored approved, marked as added by the manager
    assert client.post("/app/nominate/add", data={**data, "csrf": token}).status_code == 303
    assert fake.rows[0]["approved"] is True and fake.rows[0]["nominated_by"] == "mia@x.test"
    token = sign_in("ann@x.test")  # admin may add for anyone, including bob who is not mia's report
    assert client.post("/app/nominate/add", data={**data, "reviewee": "bob@x.test", "csrf": token}).status_code == 303


def test_n4_decide_is_refused_when_sql_says_no(env):  # rule: N4
    client, fake, sign_in = env
    token = sign_in("bob@x.test")
    data = {"cycle": str(CID), "reviewee": "bob@x.test", "reviewer": "cat@x.test", "action": "approve", "csrf": token}
    fake.decide_ok = False
    assert client.post("/app/nominate/decide", data=data).status_code == 403
    fake.decide_ok = True
    assert client.post("/app/nominate/decide", data=data).status_code == 303
    assert client.post("/app/nominate/decide", data={**data, "action": "drop"}).status_code == 400
    assert fake.decided[-1][-1] is False  # a non-admin is passed to the SQL as non-admin


def test_w4_a_manager_or_report_cannot_be_nominated_or_approved_as_peer(env):  # rule: W4
    client, fake, sign_in = env
    fake.fixed = frozenset({("bob@x.test", "cat@x.test")})  # cat is bob's manager or direct report in this cycle
    token = sign_in("bob@x.test")
    r = client.post("/app/nominate/add", data={"cycle": str(CID), "colleague": "cat@x.test", "csrf": token})
    assert r.status_code == 400 and "впізнати" in r.text and fake.rows == []
    data = {"cycle": str(CID), "reviewee": "bob@x.test", "reviewer": "cat@x.test", "action": "approve", "csrf": token}
    assert client.post("/app/nominate/decide", data=data).status_code == 400 and not fake.decided


def test_n6_launched_removal_answers_the_same_with_or_without_a_ballot(env, monkeypatch):  # rule: N6
    client, fake, sign_in = env
    token = sign_in("mia@x.test")
    data = {"cycle": str(CID), "reviewee": "dan@x.test", "action": "remove", "csrf": token}

    def refused(*a):  # the SQL refuses an approved peer: no ballot -> False; ballot -> the trigger's refusal
        if a[3] == "ben@x.test":
            return False
        raise psycopg.errors.RaiseException("a ballot was already issued for this assignment (rule N6)")
    monkeypatch.setattr(repo_nominate, "remove", refused)
    a = client.post("/app/nominate/decide", data={**data, "reviewer": "ben@x.test"})
    b = client.post("/app/nominate/decide", data={**data, "reviewer": "cat@x.test"})
    assert (a.status_code, a.headers.get("location"), a.text) == (b.status_code, b.headers.get("location"), b.text)
    assert a.status_code == 400 and nominate.REMOVE_FIXED in a.text


def test_n6_draft_removal_still_works(env, monkeypatch):  # rule: N6
    client, fake, sign_in = env
    monkeypatch.setattr(repo_nominate, "pick_cycle", lambda conn, cid=None: {
        "id": CID, "name": "Draft", "status": "draft", "closes_at": None})
    token = sign_in("mia@x.test")
    r = client.post("/app/nominate/decide", data={"cycle": str(CID), "reviewee": "dan@x.test",
                                                  "reviewer": "cat@x.test", "action": "remove", "csrf": token})
    assert r.status_code == 303 and fake.decided[-1][0] == "remove"


def test_admin_picks_is_only_the_explicit_admin_mode():  # lane S
    assert nominate.admin_picks({"reviewer_mode": "admin"})
    assert not nominate.admin_picks({"reviewer_mode": "employee"}) and not nominate.admin_picks({})
