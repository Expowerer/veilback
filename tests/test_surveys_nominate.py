"""Unit tests (TestClient, fake SQL layer, no DB) of the nomination screen: RULES N1-N5. SQL: tests/integration."""
import contextlib
import re
import uuid

import psycopg
import pytest
from fastapi.testclient import TestClient

from veilback.web import repo_cycles, repo_nominate, repo_web
from veilback.web.screens import nominate
from veilback.web.web import create_app
from test_pulse_migrations import ADMIN_URL, admin, cycle, dbname  # noqa: F401  (fixtures and seeds)
from test_surveys_cycle_setup import SETTINGS, FakeRepo
from test_surveys_guards import web_conn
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
    assert nominate.status_of({**row, "approved": True})[1] == "Погоджено"
    assert nominate.status_of({**row, "approved": True, "nominated_by": "mia@x.test"})[1] == "Додано керівником"
    assert nominate.status_of({**row, "approved": True, "nominated_by": None})[1] == "Погоджено"  # seeded row


class FakeNom:
    """Stand-in for the SQL layer. Rights live in the SQL (integration tests); here only a scripted answer."""

    def __init__(self):
        self.rows = []  # {"reviewee", "reviewer", "approved", "nominated_by"}
        self.decide_ok = True
        self.decided = []

    def pick_cycle(self, conn, cid=None):
        return {"id": CID, "name": "Test cycle", "status": "draft", "peers_open": True, "closes_at": None}

    def open_cycles(self, conn, me):
        cycle = repo_nominate.pick_cycle(conn, None)  # the patched one of the test
        return [] if cycle is None else [{"takes_part": True, **cycle}]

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

    def add_peer(self, conn, cid, reviewee, reviewer, by, approved, mx, mode=None):
        self.rows.append({"reviewee": reviewee, "reviewer": reviewer, "approved": approved, "nominated_by": by})
        return True

    def list_rejected(self, conn, cid, reviewee):
        return []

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
                 "approve", "remove", "holds_fixed_role", "open_cycles", "list_rejected"):
        monkeypatch.setattr(repo_nominate, name, getattr(fake, name))
    app = create_app(SETTINGS, connect=contextlib.nullcontext, repo=repo, msal_app=msal)
    client = TestClient(app, base_url="https://surveys.test", follow_redirects=False)

    def sign_in(email):
        msal.email = email
        client.get("/app/login")
        client.get("/app/auth/callback", params={"state": STATE, "code": "c"})
        return re.search(r'name="csrf" value="([^"]+)"', client.get("/app/").text).group(1)
    return client, fake, sign_in


def test_n1_add_stores_a_pending_row_with_csrf(env, monkeypatch):  # rule: N1, N2
    client, fake, sign_in = env
    _mode(monkeypatch, "employee", status="draft")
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


def test_w4_a_manager_or_report_cannot_be_nominated_or_approved_as_peer(env, monkeypatch):  # rule: W4
    client, fake, sign_in = env
    _mode(monkeypatch, "employee", status="draft")
    fake.fixed = frozenset({("bob@x.test", "cat@x.test")})  # cat is bob's manager or direct report in this cycle
    token = sign_in("bob@x.test")
    r = client.post("/app/nominate/add", data={"cycle": str(CID), "colleague": "cat@x.test", "csrf": token})
    assert r.status_code == 400 and "впізнати" in r.text and fake.rows == []
    data = {"cycle": str(CID), "reviewee": "bob@x.test", "reviewer": "cat@x.test", "action": "approve", "csrf": token}
    assert client.post("/app/nominate/decide", data=data).status_code == 400 and not fake.decided


def test_n6_launched_removal_answers_the_same_with_or_without_a_ballot(env, monkeypatch):  # rule: N6
    client, fake, sign_in = env
    _mode(monkeypatch, "employee")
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
        "id": CID, "name": "Draft", "status": "draft", "closes_at": None, "peers_open": True})
    token = sign_in("mia@x.test")
    r = client.post("/app/nominate/decide", data={"cycle": str(CID), "reviewee": "dan@x.test",
                                                  "reviewer": "cat@x.test", "action": "remove", "csrf": token})
    assert r.status_code == 303 and fake.decided[-1][0] == "remove"


def test_admin_picks_is_only_the_explicit_admin_mode():  # lane S
    assert nominate.admin_picks({"reviewer_mode": "admin"})
    assert not nominate.admin_picks({"reviewer_mode": "employee"}) and not nominate.admin_picks({})


def _mode(monkeypatch, mode, approver=None, status="launched"):
    monkeypatch.setattr(repo_nominate, "pick_cycle", lambda conn, cid=None: {
        "id": CID, "name": "Test cycle", "status": status, "closes_at": None, "reviewer_mode": mode,
        "peer_approver": approver, "peers_open": True})


@pytest.mark.parametrize("mode", ["employee", "manager", "approver", "admin"])
def test_after_the_launch_nobody_adds_or_approves(env, monkeypatch, mode):
    client, fake, sign_in = env
    _mode(monkeypatch, mode, "zed@x.test")
    pending = {"reviewee": "dan@x.test", "reviewer": "cat@x.test", "approved": False, "nominated_by": "dan@x.test"}
    decider = "zed@x.test" if mode == "approver" else "mia@x.test"
    for who, reviewee in (("dan@x.test", "dan@x.test"), (decider, "dan@x.test"), ("ann@x.test", "bob@x.test"),
                          ("ann@x.test", "ann@x.test")):
        token = sign_in(who)
        fake.rows = [dict(pending)]
        base = {"cycle": str(CID), "csrf": token}
        add = client.post("/app/nominate/add", data={**base, "colleague": "bob@x.test", "reviewee": reviewee})
        approve = client.post("/app/nominate/decide", data={**base, "reviewee": "dan@x.test", "reviewer": "cat@x.test",
                                                            "action": "approve"})
        for r in (add, approve):  # 403 = this person never had the right; anybody who had it gets the reason
            assert r.status_code == 403 or (r.status_code == 400 and nominate.LAUNCHED_FIXED in r.text)
        assert fake.rows == [pending] and fake.decided == []
        if who == "ann@x.test":
            assert add.status_code == approve.status_code == 400
        page = client.get("/app/nominate").text
        assert 'action="/app/nominate/add"' not in page and ">Затвердити<" not in page
        assert 'id="list-frozen"' in page or (mode == "admin" and who != "ann@x.test")  # not named to them


def test_manager_mode_refuses_a_self_proposal_and_stores_the_managers_add_as_approved(env, monkeypatch):
    client, fake, sign_in = env
    _mode(monkeypatch, "manager")
    _mode(monkeypatch, "manager", status="draft")
    token = sign_in("dan@x.test")
    data = {"cycle": str(CID), "colleague": "cat@x.test"}
    assert client.post("/app/nominate/add", data={**data, "csrf": token}).status_code == 403 and fake.rows == []
    page = client.get("/app/nominate").text
    assert 'action="/app/nominate/add"' not in page and "колег обирає керівник" in page
    assert "Пропонувати самому в цьому циклі не потрібно" in page
    token = sign_in("mia@x.test")
    assert client.post("/app/nominate/add", data={**data, "reviewee": "dan@x.test", "csrf": token}).status_code == 303
    assert fake.rows == [{"reviewee": "dan@x.test", "reviewer": "cat@x.test", "approved": True,
                          "nominated_by": "mia@x.test"}]


def test_approver_mode_routes(env, monkeypatch):
    client, fake, sign_in = env
    _mode(monkeypatch, "approver", "zed@x.test", status="draft")
    token = sign_in("dan@x.test")
    assert client.post("/app/nominate/add", data={"cycle": str(CID), "colleague": "cat@x.test",
                                                  "csrf": token}).status_code == 303
    assert fake.rows[0]["approved"] is False
    decide = {"cycle": str(CID), "reviewee": "dan@x.test", "reviewer": "cat@x.test", "action": "approve"}
    token = sign_in("mia@x.test")  # dan's directory manager: neither approves, removes nor adds
    for action in ("approve", "remove"):
        assert client.post("/app/nominate/decide", data={**decide, "action": action, "csrf": token}).status_code == 403
    assert client.post("/app/nominate/add", data={"cycle": str(CID), "colleague": "bob@x.test",
                                                  "reviewee": "dan@x.test", "csrf": token}).status_code == 403
    assert not fake.decided and len(fake.rows) == 1
    assert "Cat C" not in client.get("/app/nominate").text.split("<datalist")[0]
    token = sign_in("zed@x.test")
    page = client.get("/app/nominate").text
    assert "Списки на погодження" in page and ">Погодити<" in page and "Додати колегу для" not in page
    assert client.post("/app/nominate/decide", data={**decide, "csrf": token}).status_code == 303
    assert client.post("/app/nominate/decide", data={**decide, "reviewee": "zed@x.test", "csrf": token}).status_code == 403
    token = sign_in("ann@x.test")
    assert client.post("/app/nominate/decide", data={**decide, "csrf": token}).status_code == 303
    assert len(fake.decided) == 2


def test_approver_mode_label_for_an_admins_add():
    row = {"approved": True, "nominated_by": "ann@x.test", "reviewee": "bob@x.test"}
    assert nominate.status_of(row, "approver")[1] == "Додано адміністратором"

def test_the_picker_opens_by_itself_only_after_its_button_was_pressed(env, monkeypatch):
    """One's own list keeps a closed «Додати колег» on a plain page load; a list opened by its button comes open."""
    client, fake, sign_in = env
    _mode(monkeypatch, "employee", status="draft")
    sign_in("dan@x.test")
    page = client.get("/app/nominate").text
    assert 'action="/app/nominate/add"' in page and 'data-adder="Додати колег">' in page
    assert "data-open" not in page
    token = sign_in("mia@x.test")
    opened = client.post("/app/nominate/pick", data={"cycle": str(CID), "reviewee": "dan@x.test", "csrf": token})
    assert opened.status_code == 200 and opened.text.count(' data-open>') == 1


# --- the approver rule in SQL (real Postgres)
needs_pg = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")


def _with_mode_columns(admin):
    """Migration 0064 (another lane) adds these; only when it is not in the tree yet."""
    if admin.execute("SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'cycle' "
                     "AND column_name = 'peer_approver'").fetchone() is None:
        admin.execute("ALTER TABLE cycle ADD COLUMN peer_approver text")
        admin.execute("ALTER TABLE cycle DROP CONSTRAINT cycle_reviewer_mode_check")
        admin.execute("ALTER TABLE cycle ADD CONSTRAINT cycle_reviewer_mode_check "
                      "CHECK (reviewer_mode IN ('employee', 'admin', 'manager', 'approver'))")


@needs_pg
def test_sql_in_approver_mode_only_the_approver_or_an_admin_decides(admin, dbname):  # noqa: F811  # rule: N4
    _with_mode_columns(admin)
    cid = cycle(admin, kind="360")
    admin.execute("UPDATE cycle SET reviewer_mode = 'approver', peer_approver = 'Boss@x.test' WHERE id = %s", (cid,))
    admin.execute("INSERT INTO directory (work_email, display_name, manager_email) VALUES "
                  "('a@x.test', 'A', 'mgr@x.test'), ('boss@x.test', 'Boss', 'mgr@x.test')")
    for reviewee in ("a@x.test", "boss@x.test"):
        for peer in ("p@x.test", "q@x.test"):
            admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) "
                          "VALUES (%s, %s, %s, 'peer', false)", (cid, reviewee, peer))
    with web_conn(dbname) as web:
        assert repo_nominate.pick_cycle(web, cid)["peer_approver"] == "Boss@x.test"
        for fn in (repo_nominate.approve, repo_nominate.remove):
            assert not fn(web, cid, "a@x.test", "p@x.test", "mgr@x.test", False)  # the directory manager
            assert not fn(web, cid, "boss@x.test", "p@x.test", "mgr@x.test", False)
        assert not repo_nominate.approve(web, cid, "boss@x.test", "p@x.test", "boss@x.test", False)  # own list
        assert repo_nominate.approve(web, cid, "a@x.test", "p@x.test", "boss@x.test", False)
        assert repo_nominate.remove(web, cid, "a@x.test", "q@x.test", "boss@x.test", False)
        assert repo_nominate.approve(web, cid, "boss@x.test", "p@x.test", "adm@x.test", True)
        admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role) VALUES (%s, 'a@x.test', 'm@x.test', "
                      "'manager')", (cid,))
        admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) "
                      "VALUES (%s, 'a@x.test', 'm@x.test', 'peer', false)", (cid,))
        assert not repo_nominate.approve(web, cid, "a@x.test", "m@x.test", "boss@x.test", False)  # W4 still refuses


@needs_pg
def test_sql_in_employee_mode_the_directory_manager_still_decides(admin, dbname):  # noqa: F811  # rule: N4
    _with_mode_columns(admin)
    cid = cycle(admin, kind="360")
    admin.execute("INSERT INTO directory (work_email, display_name, manager_email) VALUES ('emp@x.test', 'E', 'mgr@x.test')")
    admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) "
                  "VALUES (%s, 'emp@x.test', 'p@x.test', 'peer', false)", (cid,))
    with web_conn(dbname) as web:
        assert not repo_nominate.approve(web, cid, "emp@x.test", "p@x.test", "other@x.test", False)
        assert repo_nominate.approve(web, cid, "emp@x.test", "p@x.test", "mgr@x.test", False)


@needs_pg
def test_sql_a_peer_is_added_only_while_the_cycle_keeps_the_mode_the_route_saw(admin, dbname):  # noqa: F811
    _with_mode_columns(admin)
    cid = cycle(admin, kind="360")
    admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) "
                  "VALUES (%s, 'emp@x.test', 'emp@x.test', 'self', true)", (cid,))
    admin.execute("UPDATE cycle SET reviewer_mode = 'approver', peer_approver = 'boss@x.test' WHERE id = %s", (cid,))
    with web_conn(dbname) as web:
        add = lambda peer, **kw: repo_nominate.add_peer(web, cid, "emp@x.test", peer, "mgr@x.test", True, 6, **kw)  # noqa: E731
        assert not add("p@x.test", mode="employee")
        assert add("p@x.test", mode="approver") and add("q@x.test")


def _cycle(name, **over):
    return {"id": CID, "name": name, "status": "launched", "closes_at": None, "reviewer_mode": "employee", "peer_approver": None,
            "takes_part": False, "to_decide": False, "leads": False, **over}


@pytest.mark.parametrize("cycle", [
    _cycle("Foreign cycle"),  # nothing to do in it
    _cycle("Admin draft", status="draft", reviewer_mode="admin", peers_open=True, takes_part=True),  # the admin picks the peers
    _cycle("Early draft", status="draft", takes_part=True)])  # peer choice is not open yet
def test_a_cycle_that_is_not_the_persons_business_is_not_named(env, monkeypatch, cycle):
    client, _fake, sign_in = env
    monkeypatch.setattr(repo_nominate, "open_cycles", lambda conn, me: [cycle])
    sign_in("bob@x.test")
    page = client.get("/app/nominate")
    assert page.status_code == 200 and cycle["name"] not in page.text and "Зараз немає циклу" in page.text


def test_the_switcher_and_the_heading_say_which_cycle_is_a_draft(env, monkeypatch):
    client, _fake, sign_in = env
    draft = _cycle("New cycle", status="draft", peers_open=True, takes_part=True)
    monkeypatch.setattr(repo_nominate, "open_cycles", lambda conn, me: [_cycle("Old cycle", takes_part=True), draft])
    monkeypatch.setattr(repo_nominate, "pick_cycle", lambda conn, cid=None: draft)
    sign_in("bob@x.test")
    page = client.get("/app/nominate").text
    assert "Old cycle · Триває збір" in page and "New cycle · Вибір колег" in page
    assert "Цикл ще не запущено" in page


def test_a_draft_is_closed_to_people_until_an_admin_opens_peer_choice(env, monkeypatch):
    client, fake, sign_in = env
    draft = _cycle("Early draft", status="draft", takes_part=True, peers_open=False)
    monkeypatch.setattr(repo_nominate, "pick_cycle", lambda conn, cid=None: draft)
    monkeypatch.setattr(repo_nominate, "open_cycles", lambda conn, me: [draft])
    calls = []
    monkeypatch.setattr(repo_nominate, "set_peers_open", lambda conn, cid, who, value: calls.append((cid, who, value)) or True)
    token = sign_in("bob@x.test")
    assert client.get(f"/app/nominate?cycle={CID}").status_code == 404
    assert client.post("/app/nominate/add", data={"cycle": str(CID), "colleague": "cat@x.test", "csrf": token}).status_code == 404
    assert client.post("/app/nominate/open", data={"cycle": str(CID), "open": "1", "csrf": token}).status_code == 403
    assert fake.rows == [] and calls == []
    token = sign_in("ann@x.test")  # the admin
    page = client.get(f"/app/nominate?cycle={CID}").text
    assert "Чернетка" in page and "Відкрити вибір колег" in page
    r = client.post("/app/nominate/open", data={"cycle": str(CID), "open": "1", "csrf": token})
    assert r.status_code == 303 and calls == [(CID, "ann@x.test", True)]
    draft["peers_open"] = True
    assert "Закрити вибір колег" in client.get(f"/app/nominate?cycle={CID}").text
    sign_in("bob@x.test")
    page = client.get("/app/nominate").text
    assert "Early draft" in page and "Вибір колег" in page and "Закрити вибір колег" not in page


@pytest.mark.skipif(not ADMIN_URL, reason="needs a scratch PostgreSQL")
def test_opening_peer_choice_works_only_in_a_draft_where_people_choose(admin, dbname):  # noqa: F811
    with web_conn(dbname) as web:
        cid = admin.execute("INSERT INTO cycle (name) VALUES ('TEST stage') RETURNING id").fetchone()[0]
        for value in (True, True, False):
            assert repo_nominate.set_peers_open(web, cid, "ann@x.test", value)
            assert repo_nominate.pick_cycle(web, cid)["peers_open"] is value
        assert admin.execute("SELECT detail FROM cycle_audit WHERE cycle_id = %s ORDER BY id", (cid,)).fetchall() == [
            ("peer choice opened",), ("peer choice closed",)]  # the repeated click wrote nothing
        admin.execute("UPDATE cycle SET reviewer_mode = 'admin' WHERE id = %s", (cid,))
        assert not repo_nominate.set_peers_open(web, cid, "ann@x.test", True)


@pytest.mark.skipif(not ADMIN_URL, reason="needs a scratch PostgreSQL")
def test_sql_after_the_launch_nobody_adds_or_approves_and_a_mode_change_closes_the_choice(admin, dbname):  # noqa: F811
    cid = admin.execute("INSERT INTO cycle (name) VALUES ('TEST late') RETURNING id").fetchone()[0]
    admin.execute("INSERT INTO directory (work_email, display_name, manager_email) VALUES "
                  "('late-a@x.test', 'A', 'late-mgr@x.test'), ('late-b@x.test', 'B', NULL), ('late-c@x.test', 'C', NULL)")
    admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role) VALUES (%s, 'late-a@x.test', 'late-a@x.test', 'self')", (cid,))

    def home(who):
        return [(c["name"], bool(c["to_decide"]), bool(c["adds"])) for c in repo_web.list_peer_choices(web, who)]

    with web_conn(dbname) as web:
        assert home("late-a@x.test") == home("late-mgr@x.test") == []  # the admin still prepares the draft
        repo_nominate.set_peers_open(web, cid, "adm@x.test", True)
        assert home("late-a@x.test") == [("TEST late", False, False)] and home("late-mgr@x.test") == home("late-b@x.test") == []
        assert repo_nominate.add_peer(web, cid, "late-a@x.test", "late-b@x.test", "late-a@x.test", False, 6)
        assert home("late-mgr@x.test") == [("TEST late", True, False)]
        with admin.transaction():
            admin.execute("SET LOCAL session_replication_role = replica")
            admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
        assert home("late-a@x.test") == home("late-mgr@x.test") == []  # nothing is left to decide
        for who, approved in (("late-a@x.test", False), ("late-mgr@x.test", True), ("adm@x.test", True)):
            assert not repo_nominate.add_peer(web, cid, "late-a@x.test", "late-c@x.test", who, approved, 6)
        for who, is_admin in (("late-mgr@x.test", False), ("adm@x.test", True)):
            assert not repo_nominate.approve(web, cid, "late-a@x.test", "late-b@x.test", who, is_admin)
        assert not repo_nominate.remove(web, cid, "late-a@x.test", "late-b@x.test", "late-a@x.test", False)  # own withdrawal
        assert repo_nominate.remove(web, cid, "late-a@x.test", "late-b@x.test", "late-mgr@x.test", False)  # still pending

        other = admin.execute("INSERT INTO cycle (name, peers_open, reviewer_mode) VALUES ('TEST mode', true, 'manager') "
                              "RETURNING id").fetchone()[0]
        admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role) VALUES (%s, 'late-a@x.test', 'late-a@x.test', 'self')", (other,))
        assert home("late-mgr@x.test") == [("TEST mode", False, True)] and home("late-a@x.test") == []
        for mode, is_open in (("employee", True), ("admin", False), ("employee", False)):
            assert repo_cycles.save_draft(web, other, "TEST mode", "summary", False, None, [("Q", False)], reviewer_mode=mode)
            assert repo_nominate.pick_cycle(web, other)["peers_open"] is is_open


def test_a_peer_added_by_somebody_who_does_not_lead_the_person_is_labelled_as_added_by_the_administrator():
    row = {"reviewee": "a@x.test", "approved": True, "nominated_by": "boss@x.test"}
    led = {("a@x.test", "boss@x.test")}
    assert nominate.status_of(row, "employee", led)[1] == "Додано керівником"
    assert nominate.status_of({**row, "nominated_by": "adm@x.test"}, "employee", led)[1] == "Додано адміністратором"
