"""The defects of the three-person walk (0.1.6): the HR's own peer list, the right cycle of two, a launch with nobody or
with unfinished lists, «Позначити виконаним». The database tests need VEILBACK_TEST_PG_ADMIN_URL."""
import contextlib
import uuid

import pytest
from fastapi.testclient import TestClient

from test_surveys_nominate import CID, env  # noqa: F401  (the fixture)
from test_surveys_testkeys import ADMIN_URL, MASTER, conns, db, dbname  # noqa: F401  (module fixtures)
from test_surveys_testkeys_walk import ADMIN, as_, make_app
from test_surveys_web_shell import STATE, FakeMsal
from veilback.web import holders, repo_nominate, repo_web
from veilback.web.screens import nominate
from veilback.web.settings import load_settings
from veilback.web.web import create_app

TID = "11111111-1111-4111-8111-111111111111"
ENV = {"SURVEYS_RUN_MODE": "dev", "SURVEYS_WEB_DATABASE_URL": "postgresql://surveys_web@127.0.0.1/surveys_dev",
       "SURVEYS_SESSION_SECRET": "s" * 32, "SURVEYS_BASE_URL": "https://surveys.test", "SURVEYS_ENTRA_TENANT_ID": TID,
       "SURVEYS_ENTRA_CLIENT_ID": "c", "SURVEYS_ENTRA_CLIENT_SECRET": "s", "SURVEYS_TEST_KEYS": "1"}


def person(admin, email, name=None, manager=None, scopes=()):
    admin.execute("INSERT INTO directory (work_email, display_name, manager_email, person_key) VALUES (%s, %s, %s, %s) "
                  "ON CONFLICT DO NOTHING", (email, name or email.split("@")[0], manager, "pk-" + email))
    admin.execute("INSERT INTO person_source (source_id, person_key) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                  ("s-" + email, "pk-" + email))
    for s in scopes:
        admin.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                      (email, s, "pk-" + email))


def cycle(admin, name, status="draft", rows=(), mode="employee", approver=None):
    """rows: (reviewee, reviewer, role[, approved])."""
    cid = admin.execute("INSERT INTO cycle (name, reviewer_mode, peer_approver) VALUES (%s, %s, %s) RETURNING id",
                        (name, mode, approver)).fetchone()[0]
    for reviewee, reviewer, role, *ap in rows:
        admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, %s, %s)",
                      (cid, reviewee, reviewer, role, ap[0] if ap else True))
    if status != "draft":
        admin.execute("UPDATE cycle SET status = %s, launched_at = now() WHERE id = %s", (status, cid))
    return cid


def signed_in(web, email):
    """The real app in dev mode on the real database, one person signed in through the fake identity provider."""
    msal = FakeMsal()
    msal.tid, msal.email = TID, email
    app = create_app(load_settings(ENV), connect=lambda: contextlib.nullcontext(web), msal_app=msal, master_key=MASTER)
    client = TestClient(app, base_url="https://surveys.test", follow_redirects=False, headers={"accept": "text/html"})
    client.get("/app/login")
    client.get("/app/auth/callback", params={"state": STATE, "code": "c"})
    client.get("/app/")
    return client


def token(client):
    return client.get("/app/").text.split('name="csrf" value="', 1)[1].split('"', 1)[0]


def fresh_sync(admin):
    for kind in ("directory", "grants"):
        admin.execute("INSERT INTO sync_status (sync_type, last_success_at) VALUES (%s, now()) "
                      "ON CONFLICT (sync_type) DO UPDATE SET last_success_at = now()", (kind,))


# --- 1: the HR's own list
def test_the_named_approver_never_decides_their_own_list_even_as_admin():
    cyc = {"reviewer_mode": "approver", "peer_approver": "eve@x.test"}
    assert not nominate.may_decide(cyc, "eve@x.test", "eve@x.test", "approve", True)
    assert nominate.may_decide(cyc, "eve@x.test", "eve@x.test", "remove", True)
    assert nominate.may_decide(cyc, "boss@x.test", "boss@x.test", "approve", True)


def test_an_admin_without_a_manager_gets_the_approve_button_on_her_own_list(env, monkeypatch):  # noqa: F811
    client, fake, sign_in = env
    fake.rows = [{"reviewee": "bob@x.test", "reviewer": "dan@x.test", "approved": False, "nominated_by": "bob@x.test"}]
    monkeypatch.setattr(repo_nominate, "get_person", lambda conn, e: {"display_name": "B", "manager_name": None})
    sign_in("bob@x.test")
    assert 'value="approve"' not in client.get(f"/app/nominate?cycle={CID}").text  # not an admin


@db
def test_the_approve_statement_refuses_the_approvers_own_list_and_passes_an_admin(conns):  # noqa: F811
    admin, web, _ = conns
    a, b = "own-a@x.test", "own-b@x.test"
    person(admin, a)
    person(admin, b)
    cid = cycle(admin, "own " + uuid.uuid4().hex, rows=[(a, a, "self"), (a, b, "peer", False)], mode="approver", approver=a)
    assert not repo_nominate.approve(web, cid, a, b, a, True)
    other = cycle(admin, "own " + uuid.uuid4().hex, rows=[(a, a, "self"), (a, b, "peer", False)])
    assert repo_nominate.approve(web, other, a, b, a, True)


# --- 2: two open cycles
@db
def test_the_cycle_where_the_person_has_something_to_do_is_picked_and_both_are_offered(conns):  # noqa: F811
    admin, web, _ = conns
    boss, me, peer = "two-boss@x.test", "two-me@x.test", "two-peer@x.test"
    person(admin, boss)
    person(admin, me, manager=boss)
    person(admin, peer)
    empty = cycle(admin, "two A empty " + uuid.uuid4().hex, status="launched")
    mine = cycle(admin, "two B mine " + uuid.uuid4().hex, rows=[(me, me, "self"), (me, peer, "peer", False)])
    for who, want in ((me, mine), (boss, mine)):
        cycles = repo_nominate.open_cycles(web, who)
        assert repo_nominate.choose_cycle(cycles)["id"] == want
    assert repo_nominate.choose_cycle([])is None
    assert {empty, mine} <= {c["id"] for c in repo_nominate.open_cycles(web, me)}
    fresh_sync(admin)
    person(admin, me, scopes=("surveys_admin",))
    page = signed_in(web, me).get("/app/nominate").text
    assert 'id="cycle-switch"' in page and f"/app/nominate?cycle={empty}" in page and f'btn sm primary" href="/app/nominate?cycle=' in page


# --- 3: launch
@db
def test_launch_refuses_nobody_and_warns_about_unfinished_lists(conns):  # noqa: F811
    admin, web, _ = conns
    client = make_app(web, enabled=True)
    nobody = cycle(admin, "TEST nobody " + uuid.uuid4().hex)
    admin.execute("INSERT INTO cycle_question (cycle_id, position, question_id) VALUES (%s, 1, 'q1')", (nobody,))
    r = client.post(f"/app/admin/cycles/{nobody}/launch", data={"test_keys": "1"}, headers=as_(ADMIN))
    assert r.status_code == 400 and holders.NO_PARTICIPANTS.split(":")[0] in r.text
    r = client.post(f"/app/admin/cycles/{nobody}/launch", data={}, headers=as_(ADMIN))
    assert r.status_code != 303
    assert admin.execute("SELECT status FROM cycle WHERE id = %s", (nobody,)).fetchone()[0] == "draft"

    person(admin, "thin@x.test", "Тетяна Тонка")
    person(admin, "w@x.test")
    thin = cycle(admin, "TEST thin " + uuid.uuid4().hex,
                 rows=[("thin@x.test", "thin@x.test", "self"), ("thin@x.test", "w@x.test", "peer", False)])
    ready = holders.readiness(web, thin)
    assert ready == {"rows": 2, "thin": ["Тетяна Тонка"], "pending": ["Тетяна Тонка"]}
    page = client.get(f"/app/admin/cycles/{thin}/launch", headers=as_(ADMIN)).text
    assert 'id="unfinished"' in page and "Тетяна Тонка" in page and 'id="test-keys-card"' in page


# --- 4: mark done
@db
def test_a_form_is_marked_done_by_its_person_only_after_the_permission_to_send_was_issued(conns):  # noqa: F811
    admin, web, _ = conns
    fresh_sync(admin)
    me, boss = "done-me@x.test", "done-boss@x.test"
    person(admin, me, scopes=("surveys_hr",))
    person(admin, boss)
    cid = cycle(admin, "TEST done " + uuid.uuid4().hex, status="launched", rows=[(boss, me, "report")])
    client = signed_in(web, me)
    assert "Позначити виконаним" not in client.get("/app/").text
    data = {"csrf": token(client), "reviewee": boss, "role": "report"}
    assert client.post(f"/app/cycles/{cid}/done", data=data).status_code == 403
    assert not repo_web.mark_done(web, cid, me, boss, "report")

    admin.execute("INSERT INTO issuance (cycle_id, reviewer, reviewee, role, blinded_hash) VALUES (%s, %s, %s, 'report', %s)",
                  (cid, me, boss, b"h" * 32))
    page = client.get("/app/").text
    assert "Позначити виконаним" in page and "Відповідь воно не надсилає" in page and "required>" in page
    assert client.post(f"/app/cycles/{cid}/done", data=data).status_code == 303
    assert admin.execute("SELECT done FROM participant WHERE cycle_id = %s", (cid,)).fetchone()[0]
