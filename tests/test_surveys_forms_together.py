"""Migrations 0195-0199: all forms about a person go out together, one deadline for everybody, its extension, no second
access, the manager of the cycle. Needs VEILBACK_TEST_PG_ADMIN_URL (skipped without it)."""
import uuid
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from test_pulse_migrations import ADMIN_URL, admin, dbname  # noqa: F401  (fixtures)
from test_surveys_guards import web_conn
from test_surveys_peer_lists import INSERT, World, ballot
from test_surveys_people import app_on, post, signed
from veilback.web import holders, repo_cycles, repo_late, repo_manage, repo_nominate, repo_reissue, repo_web
from veilback.web.screens.answer_form import can_decline, keep_until, past_deadline

pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")


@pytest.fixture
def w(admin):  # noqa: F811
    w = World(admin)
    w.hrp = f"hrp-{w.tag}@x.test"  # the HR right only, no administrator
    admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, %s, %s)",
                  (w.hrp, f"HRP {w.tag}", f"k-hrp-{w.tag}"))
    admin.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_hr', %s)",
                  (w.hrp, f"k-hrp-{w.tag}"))
    return w


@pytest.fixture
def web(admin, dbname):  # noqa: F811
    with web_conn(dbname) as conn:
        yield conn


def lapse(conn, cid):
    """The deadline passed a second ago."""
    with conn.transaction():
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute("UPDATE cycle SET closes_at = now() - interval '1 second' WHERE id = %s", (cid,))


def accepting(conn, cid) -> bool:
    return conn.execute("SELECT count(*) FROM cycle_accepting WHERE id = %s", (cid,)).fetchone()[0] == 1


def test_no_form_about_a_person_goes_out_before_their_list_and_then_all_at_once(w, web):
    cid = w.cycle()
    w.conn.execute(INSERT, (cid, w.m, w.a, "report", True, None))  # a direct report's form about the manager: nobody's list
    w.peers(cid, w.a, ["p1", "p2"])
    w.peers(cid, w.b, ["p1", "p2", "p3"], approved=True)  # approved in the draft: goes out at the launch
    w.launch(cid)
    assert not ballot(web, cid, w.a, w.a, "self") and not ballot(web, cid, w.m, w.a, "manager")
    assert ballot(web, cid, w.b, w.b, "self") and ballot(web, cid, w.m, w.b, "manager")
    assert repo_web.list_my_tasks(web, w.p3) and not any(t["reviewee"] == w.a for t in repo_web.list_my_tasks(web, w.m))
    with pytest.raises(repo_late.Refused) as e:  # no single early form, of any role
        repo_late.add(web, cid, w.a, [(w.p4, "report")], False, w.hr, 50)
    assert e.value.code == "held"
    assert not repo_late.no_self_forms(web, cid)
    assert repo_nominate.approve_list(web, cid, w.a, w.a, [w.p1, w.p2]) == "denied"
    assert repo_nominate.approve_list(web, cid, w.a, w.hrp, [w.p1, w.p2]) == "ok"  # HR, for one person
    assert ballot(web, cid, w.a, w.a, "self") and ballot(web, cid, w.m, w.a, "manager") and ballot(web, cid, w.p1, w.a)
    sent = w.conn.execute("SELECT recipient, created_at FROM notify_added WHERE cycle_id = %s", (cid,)).fetchall()
    assert sorted(r[0] for r in sent) == sorted([w.a, w.m, w.p1, w.p2]) and len({r[1] for r in sent}) == 1
    assert repo_nominate.approve_list(web, cid, w.a, w.hr, [w.p1, w.p2]) == "fixed"  # once
    assert w.conn.execute("SELECT count(*) FROM held_form WHERE cycle_id = %s", (cid,)).fetchone()[0] == 0


def test_an_empty_list_is_approved_and_hr_never_approves_their_own(w, web):
    cid = w.cycle(peers_open=False)
    w.conn.execute(INSERT, (cid, w.hrp, w.hrp, "self", True, None))
    w.launch(cid)  # no approved list at all: the launch is allowed, nobody has a form
    assert web.execute("SELECT peers_open FROM cycle WHERE id = %s", (cid,)).fetchone()["peers_open"]
    assert not ballot(web, cid, w.a, w.a, "self")
    assert repo_nominate.approve_list(web, cid, w.hrp, w.hrp, []) == "denied"
    assert repo_nominate.approve_list(web, cid, w.a, w.m, []) == "ok"
    assert ballot(web, cid, w.a, w.a, "self") and ballot(web, cid, w.m, w.a, "manager")
    assert not ballot(web, cid, w.b, w.b, "self")  # another person's list holds nobody else up


def test_the_manager_named_in_the_cycle_approves(w, web):
    cid = w.cycle(people=("a",))
    w.conn.execute("UPDATE participant SET reviewer = %s WHERE cycle_id = %s AND role = 'manager'", (w.z, cid))
    w.peers(cid, w.a, ["p1"])
    w.launch(cid)
    assert repo_nominate.approve_list(web, cid, w.a, w.m, [w.p1]) == "denied"  # the directory's manager
    assert next(c for c in repo_nominate.open_cycles(web, w.z) if c["id"] == cid)["to_decide"]
    assert repo_nominate.approve_list(web, cid, w.a, w.z, [w.p1]) == "ok"


def test_after_the_deadline_nothing_is_accepted_until_it_is_extended(w, web):
    cid = w.cycle(people=("a",))
    w.peers(cid, w.a, ["p1", "p2"], approved=True)
    w.launch(cid)
    assert ballot(web, cid, w.p1, w.a) and accepting(w.conn, cid)
    lapse(w.conn, cid)
    assert not ballot(web, cid, w.p2, w.a) and not accepting(w.conn, cid)
    assert repo_web.find_issuance(web, cid, w.p1, w.a, "peer") is None  # the retry of a permit too
    assert w.conn.execute("SELECT count(*) FROM cycle_launched WHERE id = %s", (cid,)).fetchone()[0] == 1  # not closed
    assert w.conn.execute("SELECT count(*) FROM due_cycles() x WHERE x = %s", (cid,)).fetchone()[0] == 0
    assert not repo_web.set_declined(web, cid, w.p2, w.a, "peer", True)
    with pytest.raises(psycopg.Error):  # the database itself, not only the page
        web.execute("INSERT INTO issuance (cycle_id, reviewer, reviewee, role, blinded_hash) VALUES (%s, %s, %s, 'peer', %s)",
                    (cid, w.p2, w.a, b"x" * 32))
    with pytest.raises(psycopg.Error):
        web.execute("UPDATE cycle SET closes_at = now() + interval '1 day' WHERE id = %s", (cid,))
    with pytest.raises(psycopg.Error):
        web.execute("UPDATE cycle SET extended_from = now() WHERE id = %s", (cid,))
    later = datetime.now(timezone.utc) + timedelta(days=2)
    for who in (w.a, w.m, w.p1):
        assert repo_manage.move_deadline(web, cid, who, later) == "denied"
    assert repo_manage.move_deadline(web, cid, w.hrp, later) == "ok"
    assert ballot(web, cid, w.p2, w.a) and accepting(w.conn, cid)
    assert w.conn.execute("SELECT extended_from < now() FROM cycle WHERE id = %s", (cid,)).fetchone()[0]
    assert repo_manage.move_deadline(web, cid, w.hr, later - timedelta(hours=1)) == "earlier"
    w.finish(cid)
    assert repo_manage.move_deadline(web, cid, w.hr, later + timedelta(days=1)) == "status"  # closing is final


def test_a_manager_does_not_decline_and_only_a_form_that_did_not_arrive_is_opened_again(w, web):
    cid = w.cycle(people=("a",))
    w.peers(cid, w.a, ["p1", "p2"], approved=True)
    w.launch(cid)
    assert not repo_web.set_declined(web, cid, w.m, w.a, "manager", True)
    assert repo_web.set_declined(web, cid, w.p2, w.a, "peer", True)
    assert ballot(web, cid, w.p1, w.a)

    def journal():
        return w.conn.execute("SELECT actor, detail FROM cycle_audit WHERE cycle_id = %s AND action = 'ballot_reissue' "
                              "ORDER BY id", (cid,)).fetchall()

    def notices():
        return w.conn.execute("SELECT count(*) FROM notify_reopened WHERE cycle_id = %s", (cid,)).fetchone()[0]

    repo_reissue.reissue(web, cid, w.p1, w.a, "peer", w.hrp)  # not arrived, before the deadline
    assert repo_web.find_issuance(web, cid, w.p1, w.a, "peer") is None and ballot(web, cid, w.p1, w.a)
    assert notices() == 1
    w.conn.execute("UPDATE participant SET done = true WHERE cycle_id = %s AND reviewer = %s AND role = 'manager'", (cid, w.m))
    with pytest.raises(repo_reissue.Refused) as e:  # arrived: never
        repo_reissue.reissue(web, cid, w.m, w.a, "manager", w.hrp)
    assert e.value.key == "already_done"
    ballot(web, cid, w.a, w.a, "self")
    lapse(w.conn, cid)
    with pytest.raises(repo_reissue.Refused) as e:
        repo_reissue.reissue(web, cid, w.a, w.a, "self", w.hrp)
    assert e.value.key == "closed_form"
    assert w.conn.execute("SELECT count(*) FROM issuance WHERE cycle_id = %s AND reviewer = %s", (cid, w.a)).fetchone()[0] == 1
    assert notices() == 1  # nothing was issued by the two refused requests
    rows = journal()  # ... and each request left the same kind of line, carried out or not
    assert [tuple(r) for r in rows] == [(w.hrp, f"повторна видача ({role})") for role in ("peer", "manager", "self")]


def test_a_form_type_without_a_question_is_not_sent(w, web):
    cid = w.cycle(people=("a",))
    w.conn.execute("INSERT INTO cycle_question (cycle_id, question_id, text, has_comment, position, roles) "
                   "VALUES (%s, 'q1', 'Q', false, 1, ARRAY['self', 'manager', 'report'])", (cid,))
    w.peers(cid, w.a, ["p1"], approved=True)
    w.launch(cid)
    assert ballot(web, cid, w.a, w.a, "self") and ballot(web, cid, w.m, w.a, "manager")  # no list to wait for
    assert w.rows(cid, w.a) == {}


def test_a_direct_report_is_added_in_a_draft(w, web):
    cid = w.cycle(people=("a",))
    assert repo_cycles.add_direct_report(web, cid, w.a, w.p1, w.hr) == "ok"
    assert repo_cycles.add_direct_report(web, cid, w.a, w.p1, w.hr) == "refused"
    assert repo_cycles.add_direct_report(web, cid, w.a, w.m, w.hr) == "refused"  # the manager: one group each
    assert repo_cycles.add_direct_report(web, cid, w.a, w.a, w.hr) == "bad_reviewer"
    assert w.conn.execute("SELECT role FROM participant WHERE cycle_id = %s AND reviewer = %s", (cid, w.p1)).fetchone()[0] == "report"


def test_a_cycle_without_a_deadline_is_not_launched(w, web):
    cid = w.cycle(people=("a",))
    w.conn.execute("UPDATE cycle SET closes_at = NULL, real_run = false WHERE id = %s", (cid,))
    assert holders.readiness(web, cid)["no_deadline"]
    with pytest.raises(holders.Refused):
        holders.check_real_cycle(web, {"id": cid, "ai_paraphrase": False, "free_text": False, "closes_at": None})


def test_a_cycle_without_a_deadline_is_refused_before_any_key_is_made(w, web, dbname, monkeypatch):  # noqa: F811
    cid = w.cycle(people=("a",))
    w.conn.execute("UPDATE cycle SET closes_at = NULL, free_text = true WHERE id = %s", (cid,))
    monkeypatch.setattr(repo_web, "generate_role_keys", lambda *a: pytest.fail("signing keys were made"))
    monkeypatch.setattr(holders, "build_keys", lambda *a: pytest.fail("the answer key was made"))
    with pytest.raises(holders.Refused):
        holders.launch(web, cid, w.hr, [], b"k" * 32, 2048, None)
    w.conn.execute("INSERT INTO sync_status (sync_type, last_success_at) VALUES ('directory', now()), ('grants', now()) "
                   "ON CONFLICT (sync_type) DO UPDATE SET last_success_at = now()")
    for data in ({}, {"test_keys": "1"}):
        page = post(signed(app_on(dbname), w.hr), f"/app/admin/cycles/{cid}/launch", **data)
        assert page.status_code == 400 and "немає дедлайну" in page.text
        assert 'id="summary-launch"' in page.text  # the note about comments stays on the refused page


def test_the_people_who_run_the_system_hold_no_key(monkeypatch):
    monkeypatch.setenv(holders.ENV_SYSTEM_PEOPLE, "Dev@x.test, ops@x.test")
    assert holders.system_people() == {"dev@x.test", "ops@x.test"}
    active = {e: {"email": e} for e in ("dev@x.test", "b@x.test", "c@x.test")}
    with pytest.raises(holders.Refused):
        holders.check_launch({"name": "TEST x", "status": "draft"}, True, list(active), active)


def test_the_browser_keeps_the_copy_past_the_deadline_and_the_page_locks_it():
    gone = datetime.now(timezone.utc) - timedelta(seconds=1)
    assert past_deadline({"owner_rules": True, "closes_at": gone})
    assert not past_deadline({"owner_rules": False, "closes_at": gone})  # launched before: answering goes on
    assert datetime.fromisoformat(keep_until(gone, True)) > datetime.now(timezone.utc) + timedelta(days=170)
    assert keep_until(gone, False) == gone.isoformat()
    form = {"role": "manager", "done": False, "owner_rules": True, "cycle_status": "launched",
            "closes_at": datetime.now(timezone.utc) + timedelta(days=1)}
    assert not can_decline(form) and can_decline({**form, "role": "peer"}) and can_decline({**form, "owner_rules": False})
