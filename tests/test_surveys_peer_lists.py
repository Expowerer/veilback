"""Migration 0150: the list of peers is decided per person, also after the launch, and goes out whole or not at all.
Needs VEILBACK_TEST_PG_ADMIN_URL (skipped without it)."""
import re
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from older_cycle import older_rules
from test_pulse_migrations import ADMIN_URL, admin, dbname  # noqa: F401  (fixtures)
from test_surveys_guards import web_conn
from test_surveys_people import app_on, post, signed
from veilback.core import protocol
from veilback.jobs import apply_migrations, notify_sender
from veilback.web import holders, repo_copy, repo_cycles, repo_late, repo_nominate, repo_web
from veilback.web.screens.nominate import LIST_REFUSED, MAX_PEERS

pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")

INSERT = "INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved, nominated_by) VALUES (%s, %s, %s, %s, %s, %s)"


class World:
    """One company per test: a and b report to m, p1..p4 are peers, hr is the admin, z is the named approver."""

    def __init__(self, conn):
        self.conn, tag = conn, uuid.uuid4().hex[:6]
        self.tag = tag
        for n in ("a", "b", "m", "p1", "p2", "p3", "p4", "hr", "z"):
            setattr(self, n, f"{n}-{tag}@x.test")
            boss = f"m-{tag}@x.test" if n in ("a", "b") else None
            conn.execute("INSERT INTO directory (work_email, display_name, manager_email, person_key) VALUES (%s, %s, %s, %s)",
                         (getattr(self, n), f"{n.upper()} {tag}", boss, f"k-{n}-{tag}"))
        conn.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_admin', %s)",
                     (self.hr, f"k-hr-{tag}"))

    def cycle(self, mode="employee", peers_open=True, people=("a", "b"), approver=None):
        cid = uuid.uuid4()
        self.conn.execute("INSERT INTO cycle (id, name, kind, reviewer_mode, peers_open, peer_approver, closes_at) "
                          "VALUES (%s, %s, '360', %s, %s, %s, %s)", (cid, "TEST " + self.tag, mode, peers_open, approver,
                                                                    datetime.now(timezone.utc) + timedelta(days=5)))
        for n in people:
            who = getattr(self, n)
            self.conn.execute(INSERT, (cid, who, who, "self", True, None))
            self.conn.execute(INSERT, (cid, who, self.m, "manager", True, None))
        return cid

    def peers(self, cid, who, names, approved=False):
        for n in names:
            self.conn.execute(INSERT, (cid, who, getattr(self, n), "peer", approved, who))

    def launch(self, cid):
        self.conn.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))

    def launch_older(self, cid):
        """Launched before 0190: only the peers of an undecided list wait."""
        with older_rules(self.conn):
            self.launch(cid)

    def rows(self, cid, who):
        return dict(self.conn.execute("SELECT reviewer, approved FROM participant WHERE cycle_id = %s AND role = 'peer' "
                                      "AND reviewee = %s", (cid, who)).fetchall())

    def finish(self, cid):
        with self.conn.transaction():
            self.conn.execute("SET LOCAL session_replication_role = replica")
            self.conn.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))


@pytest.fixture
def w(admin):  # noqa: F811
    return World(admin)


@pytest.fixture
def web(admin, dbname):  # noqa: F811
    with web_conn(dbname) as conn:
        yield conn


def ballot(web, cid, reviewer, reviewee, role="peer"):
    return repo_web.claim_issuance(web, cid, reviewer, reviewee, role, uuid.uuid4().bytes * 2) is not None


# --- the group goes out whole
def test_one_undecided_name_holds_the_whole_list_and_nobody_else(w, web):
    cid = w.cycle()
    w.peers(cid, w.a, ["p1", "p2"], approved=True)  # decided one by one in the draft
    w.peers(cid, w.a, ["p3"])
    w.peers(cid, w.b, ["p1", "p2", "p3"], approved=True)
    w.launch_older(cid)
    assert set(w.rows(cid, w.a).values()) == {False}  # also the two approved before: they would be «the early ones»
    assert set(w.rows(cid, w.b).values()) == {True}
    assert ballot(web, cid, w.a, w.a, "self") and ballot(web, cid, w.m, w.a, "manager")
    assert not ballot(web, cid, w.p1, w.a) and ballot(web, cid, w.p1, w.b)
    assert [t["reviewee"] for t in repo_web.list_my_tasks(web, w.p1)] == [w.b]
    assert repo_nominate.add_peer(web, cid, w.a, w.p4, w.m, False, MAX_PEERS)
    assert repo_web.list_my_cycles(web, w.p4) == []  # only proposed: not told
    assert repo_nominate.remove(web, cid, w.a, w.p4, w.m, False)
    # the approval sends all three in one step
    assert repo_nominate.approve_list(web, cid, w.a, w.m, [w.p1, w.p2, w.p3]) == "ok"
    assert set(w.rows(cid, w.a).values()) == {True} and all(ballot(web, cid, p, w.a) for p in (w.p1, w.p2, w.p3))
    sent = w.conn.execute("SELECT recipient, created_at FROM notify_added WHERE cycle_id = %s", (cid,)).fetchall()
    assert sorted(r[0] for r in sent) == [w.p1, w.p2, w.p3] and len({r[1] for r in sent}) == 1  # one time for the group
    # the group keeps the threshold of a list of the launch: nothing is added for a list that came whole
    assert w.conn.execute("SELECT count(*) FROM late_reviewer_count WHERE cycle_id = %s", (cid,)).fetchone()[0] == 0


def test_a_list_that_went_out_is_closed_like_a_list_of_the_launch(w, web):
    cid = w.cycle()
    w.peers(cid, w.a, ["p1", "p2", "p3"])
    w.launch(cid)
    assert repo_nominate.approve_list(web, cid, w.a, w.hr, [w.p1, w.p2, w.p3]) == "ok"
    assert repo_nominate.approve_list(web, cid, w.a, w.hr, [w.p1, w.p2, w.p3]) == "fixed"
    assert not repo_nominate.add_peer(web, cid, w.a, w.p4, w.hr, True, MAX_PEERS)
    assert not repo_nominate.remove(web, cid, w.a, w.p1, w.hr, True)
    for sql, args in ((INSERT, (cid, w.a, w.p4, "peer", False, w.a)),
                      ("UPDATE participant SET approved = false WHERE cycle_id = %s AND reviewer = %s", (cid, w.p1)),
                      ("UPDATE peer_list SET held = true WHERE cycle_id = %s", (cid,))):
        with pytest.raises(psycopg.Error):
            web.execute(sql, args)
    # the narrow door of 0087 is as before: one more reviewer, one answer more
    assert repo_late.add(web, cid, w.a, [(w.p4, "peer")], False, w.hr, MAX_PEERS) == 1
    assert repo_late.late_counts(web, cid) == {(w.a, "peer"): 1}


def test_no_way_around_the_approval_of_a_waiting_list(w, web):
    cid = w.cycle()
    w.peers(cid, w.a, ["p1", "p2"])
    w.launch_older(cid)
    for sql, args in ((INSERT, (cid, w.a, w.p3, "peer", True, w.a)),  # an approved row
                      (INSERT, (cid, w.a, w.p3, "report", False, None)),
                      (INSERT, (cid, w.m, w.p3, "peer", False, w.m)),  # a person without a waiting list
                      ("UPDATE participant SET approved = true WHERE cycle_id = %s AND reviewer = %s", (cid, w.p1)),
                      ("UPDATE participant SET reviewer = %s WHERE cycle_id = %s AND reviewer = %s", (w.p4, cid, w.p1)),
                      ("UPDATE peer_list SET held = false WHERE cycle_id = %s", (cid,)),
                      ("INSERT INTO peer_list (cycle_id, reviewee, held) VALUES (%s, %s, true)", (cid, w.b)),
                      ("SELECT note_peer_approval(%s)", (cid,))):
        with pytest.raises(psycopg.Error):
            web.execute(sql, args)
    assert not repo_nominate.approve(web, cid, w.a, w.p1, w.hr, True)  # one row of it: never
    with pytest.raises(repo_late.Refused) as e:  # «Додати людей» would make one early peer
        repo_late.add(web, cid, w.a, [(w.p3, "peer")], False, w.hr, MAX_PEERS)
    assert e.value.code == "held"
    assert repo_late.add(web, cid, w.a, [(w.p3, "report")], False, w.hr, MAX_PEERS) == 1  # another group is not held
    assert set(w.rows(cid, w.a).values()) == {False}


def test_a_waiting_list_can_still_change_and_the_approval_is_of_what_was_seen(w, web):
    cid = w.cycle()
    w.peers(cid, w.a, ["p1", "p2"])
    w.launch(cid)
    assert repo_nominate.add_peer(web, cid, w.a, w.p3, w.hr, True, MAX_PEERS)  # «approved» counts for nothing here
    assert w.rows(cid, w.a)[w.p3] is False
    assert repo_nominate.approve_list(web, cid, w.a, w.m, [w.p1, w.p2]) == "changed"
    assert repo_nominate.remove(web, cid, w.a, w.p1, w.a, False)  # the person takes an own proposal back
    assert repo_nominate.approve_list(web, cid, w.a, w.m, [w.p2, w.p3]) == "ok"  # two peers: a warning, not a refusal


def test_who_may_approve_a_list_and_what_is_stored(w, web):
    cid = w.cycle()
    w.peers(cid, w.a, ["p1", "p2", "p3"])
    w.peers(cid, w.b, ["p1", "p2", "p3"])
    w.launch(cid)
    seen = [w.p1, w.p2, w.p3]
    for who in (w.a, w.b, w.p1, w.z, "nobody@x.test"):
        assert repo_nominate.approve_list(web, cid, w.a, who, seen) == "denied"
    assert repo_nominate.approve_list(web, cid, w.a, w.m, seen) == "ok"
    assert repo_nominate.approve_list(web, cid, w.b, w.hr, seen) == "ok"  # HR for one person; the others go the usual way
    lists = repo_nominate.peer_lists(web, cid)
    assert (lists[w.a]["approved_by"], lists[w.a]["approved_role"]) == (w.m, "manager")
    assert (lists[w.b]["approved_by"], lists[w.b]["approved_role"]) == (w.hr, "hr")
    # the named approver replaces the manager, never for their own list
    cid = w.cycle(mode="approver", approver=w.z, people=("a", "z"))
    w.peers(cid, w.a, ["p1", "p2", "p3"])
    w.peers(cid, w.z, ["p1", "p2", "p3"])
    w.launch(cid)
    assert repo_nominate.approve_list(web, cid, w.a, w.m, seen) == "denied"
    assert repo_nominate.approve_list(web, cid, w.z, w.z, seen) == "denied"
    assert repo_nominate.approve_list(web, cid, w.a, w.z, seen) == "ok"
    assert repo_nominate.peer_lists(web, cid)[w.a]["approved_role"] == "approver"


def test_the_choice_is_not_open_to_people_unless_an_admin_opened_it(w, web):
    cid = w.cycle(peers_open=False)
    w.peers(cid, w.a, ["p1", "p2", "p3"])
    w.launch_older(cid)
    assert w.b not in repo_nominate.peer_lists(web, cid)  # nobody was asked to choose: an empty list is no waiting list
    assert repo_nominate.approve_list(web, cid, w.a, w.m, [w.p1, w.p2, w.p3]) == "denied"
    assert repo_nominate.approve_list(web, cid, w.a, w.hr, [w.p1, w.p2, w.p3]) == "ok"


def test_an_empty_list_waits_where_people_choose_and_ends_with_the_deadline(w, web):
    cid = w.cycle()
    w.launch_older(cid)
    assert repo_nominate.approve_list(web, cid, w.a, w.m, []) == "empty"
    assert repo_nominate.add_peer(web, cid, w.a, w.p1, w.a, False, MAX_PEERS)
    w.conn.execute("DELETE FROM directory WHERE work_email = %s", (w.p1,))
    assert repo_nominate.approve_list(web, cid, w.a, w.m, [w.p1]) == "people"
    assert repo_nominate.list_nominations(web, cid, [w.a])[0]["blocked"] == "gone"
    assert repo_nominate.remove(web, cid, w.a, w.p1, w.m, False)
    assert repo_nominate.add_peer(web, cid, w.a, w.p2, w.a, False, MAX_PEERS)
    w.conn.execute("UPDATE directory SET manager_email = %s WHERE work_email = %s", (w.a, w.p2))
    assert repo_nominate.approve_list(web, cid, w.a, w.m, [w.p2]) == "conflict"
    with w.conn.transaction():
        w.conn.execute("SET LOCAL session_replication_role = replica")
        w.conn.execute("UPDATE cycle SET closes_at = now() - interval '1 minute' WHERE id = %s", (cid,))
    assert repo_nominate.approve_list(web, cid, w.a, w.m, [w.p2]) == "deadline"
    assert not repo_nominate.add_peer(web, cid, w.a, w.p3, w.a, False, MAX_PEERS)


def test_an_addition_and_the_approval_wait_for_each_other(w, web, dbname):  # noqa: F811
    cid = w.cycle()
    w.peers(cid, w.a, ["p1", "p2", "p3"])
    w.launch(cid)
    result = []
    with web_conn(dbname) as other:
        with web.transaction():
            assert repo_nominate.approve_list(web, cid, w.a, w.m, [w.p1, w.p2, w.p3]) == "ok"

            def late():
                try:
                    result.append(repo_nominate.add_peer(other, cid, w.a, w.p4, w.a, False, MAX_PEERS))
                except psycopg.errors.RaiseException:  # past the statement's own check: the trigger has the last word
                    result.append(False)
            thread = threading.Thread(target=late)
            thread.start()
            time.sleep(0.5)
        thread.join(10)
    assert result == [False] and w.p4 not in w.rows(cid, w.a)


def test_a_cycle_launched_before_the_upgrade_keeps_its_behaviour(w, web):
    cid = w.cycle()
    w.peers(cid, w.a, ["p1"], approved=True)
    w.peers(cid, w.a, ["p2"])
    with w.conn.transaction():
        w.conn.execute("SET LOCAL session_replication_role = replica")  # launched without the trigger of 0150
        w.conn.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
    assert w.rows(cid, w.a) == {w.p1: True, w.p2: False} and ballot(web, cid, w.p1, w.a)
    assert repo_nominate.approve_list(web, cid, w.a, w.hr, [w.p1, w.p2]) == "fixed"
    assert not repo_nominate.add_peer(web, cid, w.a, w.p3, w.hr, True, MAX_PEERS)
    assert repo_late.add(web, cid, w.a, [(w.p3, "peer")], False, w.hr, MAX_PEERS) == 1


def test_mail_and_the_daily_warning_do_not_see_a_waiting_list(w, admin, dbname):  # noqa: F811
    cid = w.cycle(people=("a",))
    w.peers(cid, w.a, ["p1", "p2", "p3"])
    w.launch_older(cid)
    with web_conn(dbname, role="surveys_notify") as conn:
        assert {r["email"] for r in conn.execute(notify_sender.PARTICIPANTS_SQL, (cid,)).fetchall()} == {w.a, w.m}
        now = datetime.now(timezone.utc)
        notify_sender.queue_events(conn, now)
        with web_conn(dbname) as web:
            assert repo_nominate.approve_list(web, cid, w.a, w.m, [w.p1, w.p2, w.p3]) == "ok"
        notify_sender.queue_events(conn, now)
    got = admin.execute("SELECT recipient, count(*) FROM notify_outbox WHERE cycle_id = %s AND kind = 'launched' GROUP BY 1",
                        (cid,)).fetchall()
    assert dict(got) == {w.a: 1, w.m: 1, w.p1: 1, w.p2: 1, w.p3: 1}  # one letter each


# --- the last cycle's peers as a proposal
def test_the_peers_of_the_last_cycle_are_proposed_and_the_person_confirms(w, web):
    old = w.cycle(people=("a",))
    w.peers(old, w.a, ["p4"], approved=True)
    w.launch(old)
    w.finish(old)
    last = w.cycle(people=("a",))
    w.peers(last, w.a, ["p1", "p2", "p3", "b", "z"], approved=True)
    w.launch(last)
    w.finish(last)
    w.conn.execute("DELETE FROM directory WHERE work_email = %s", (w.p3,))  # left
    w.conn.execute("UPDATE directory SET manager_email = %s WHERE work_email = %s", (w.a, w.b))  # now a direct report
    w.conn.execute("UPDATE directory SET manager_email = %s WHERE work_email = %s", (w.z, w.a))  # z is now the manager
    cid = w.cycle(people=())
    added = repo_cycles.generate_participants(web, cid, w.hr, [w.a, w.p1])
    assert added["proposed"] == 1  # p1 was rated in no cycle: an empty list
    assert w.rows(cid, w.a) == {w.p1: False, w.p2: False} and w.rows(cid, w.p1) == {}
    mine = next(c for c in repo_web.list_peer_choices(web, w.a) if c["id"] == cid)
    assert mine["own_unconfirmed"]
    # the approver is not asked yet; the person removes, adds and confirms
    assert not any(c["id"] == cid for c in repo_web.list_peer_choices(web, w.z))
    assert repo_nominate.remove(web, cid, w.a, w.p2, w.a, False)
    assert repo_nominate.add_peer(web, cid, w.a, w.p4, w.a, False, MAX_PEERS)
    assert repo_nominate.peer_lists(web, cid)[w.a]["entered_at"] is None  # still theirs to finish
    assert repo_nominate.confirm(web, cid, w.a) and not repo_nominate.confirm(web, cid, w.a)
    assert next(c for c in repo_web.list_peer_choices(web, w.z) if c["id"] == cid)["to_decide"]
    whole = repo_nominate.peer_lists(web, cid)[w.a]
    assert whole["prefilled"] and (whole["entered_by"], whole["entered_role"]) == (w.a, "self")
    # a proposal is never an approval: the launch holds the list
    w.launch(cid)
    assert not ballot(web, cid, w.p1, w.a)
    assert repo_nominate.approve_list(web, cid, w.a, w.z, [w.p1, w.p4]) == "ok" and ballot(web, cid, w.p1, w.a)


def test_a_copy_brings_a_proposal_or_in_admin_mode_the_list_and_never_a_manager(w, web):
    for mode, approved in (("employee", False), ("admin", True)):
        src = w.cycle(mode=mode, people=("a",))
        w.peers(src, w.a, ["p1", "p2"], approved=True)
        w.conn.execute("UPDATE directory SET manager_email = %s WHERE work_email = %s", (w.p2, w.a))
        done = repo_copy.copy_cycle(web, src, "TEST copy", "peers", w.hr, MAX_PEERS, False)
        assert w.rows(done["id"], w.a) == {w.p1: approved}
        assert (done["peers"], done["skipped_peers"]) == (1, 1)
        w.conn.execute("UPDATE directory SET manager_email = %s WHERE work_email = %s", (w.m, w.a))


def test_no_proposal_from_a_cycle_of_another_administrator(w, web):
    """0207: the names chosen there would show on the «Participants» step of somebody who may not open that cycle."""
    src = w.cycle(people=("a",))
    w.peers(src, w.a, ["p1", "p2"], approved=True)
    w.launch(src)
    w.finish(src)
    w.conn.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_admin', %s)",
                   (w.z, f"k-z-{w.tag}"))
    w.conn.execute("INSERT INTO cycle_admin (cycle_id, person_key, owner, added_by) VALUES (%s, %s, true, '') "
                   "ON CONFLICT DO NOTHING", (src, f"k-z-{w.tag}"))
    cid = w.cycle(people=())
    assert "proposed" not in repo_cycles.generate_participants(web, cid, w.hr, [w.a]) and w.rows(cid, w.a) == {}
    theirs = w.cycle(people=())
    assert repo_cycles.generate_participants(web, theirs, w.z, [w.a])["proposed"] == 1
    assert set(w.rows(theirs, w.a)) == {w.p1, w.p2}


def test_peers_an_admin_assigned_are_never_shown_to_the_person_later(w, web):
    src = w.cycle(mode="admin", people=("a",))
    w.peers(src, w.a, ["p1", "p2", "p3"], approved=True)
    w.launch(src)
    w.finish(src)
    cid = w.cycle(people=())
    assert "proposed" not in repo_cycles.generate_participants(web, cid, w.hr, [w.a]) and w.rows(cid, w.a) == {}
    # a copy (and a copy of the copy) keeps them for the admin, until the draft is one where the person sees the list
    first = repo_copy.copy_cycle(web, src, "TEST c1", "peers", w.hr, MAX_PEERS, False)["id"]
    second = repo_copy.copy_cycle(web, first, "TEST c2", "peers", w.hr, MAX_PEERS, False)["id"]
    for new in (first, second):
        assert len(w.rows(new, w.a)) == 3
        assert repo_nominate.add_peer(web, new, w.a, w.p4, w.hr, True, MAX_PEERS)  # an admin's own change does not free them
        w.conn.execute("UPDATE cycle SET reviewer_mode = 'employee' WHERE id = %s", (new,))
        assert w.rows(new, w.a) == {} and w.a not in repo_nominate.peer_lists(web, new)
    own = w.cycle(mode="admin", people=("a",))  # a list made for this very cycle stays
    assert repo_nominate.add_peer(web, own, w.a, w.p1, w.hr, True, MAX_PEERS)
    w.conn.execute("UPDATE cycle SET reviewer_mode = 'employee' WHERE id = %s", (own,))
    assert w.rows(own, w.a) == {w.p1: True}


def test_a_new_manager_learns_no_name_of_the_last_cycle_until_the_person_confirms(w, web, dbname):  # noqa: F811
    src = w.cycle(people=("a",))
    w.peers(src, w.a, ["p1", "p2", "p3"])
    assert repo_nominate.approve_list(web, src, w.a, w.m, [w.p1, w.p2, w.p3]) == "ok"
    w.launch(src)
    w.finish(src)
    drafts = [w.cycle(people=()) for _ in range(2)]
    for cid in drafts:
        assert repo_cycles.generate_participants(web, cid, w.hr, [w.a])["proposed"] == 1
    cid, other = drafts
    app = app_on(dbname)

    def page(client, cycle):
        return client.get(f"/app/nominate?cycle={cycle}").text.split("</datalist>")[1]
    old = signed(app, w.m)
    assert f"P1 {w.tag}" in page(old, cid)  # approved that list, so knows it
    w.conn.execute("UPDATE directory SET manager_email = %s WHERE work_email = %s", (w.z, w.a))
    w.conn.execute("UPDATE participant SET reviewer = %s WHERE cycle_id = ANY(%s) AND role = 'manager'", (w.z, drafts))
    new, person = signed(app, w.z), signed(app, w.a)
    assert "data-names-hidden" in page(new, cid) and not re.search(r"P[123] |p[123]-", page(new, cid))
    assert f"P1 {w.tag}" in page(person, cid)
    # a guessed name gets the same refusal as a wrong one
    for path, form in (("decide", {"action": "remove"}), ("decide", {"action": "approve"}), ("approve-list", {})):
        for guess in (w.p1, w.p4):
            assert post(new, f"/app/nominate/{path}", cycle=str(cid), reviewee=w.a, reviewer=guess, seen=guess, **form).status_code == 403
    assert len(w.rows(cid, w.a)) == 3
    # adding a name, on the hidden list or not, starts a new list
    assert post(new, "/app/nominate/add", cycle=str(cid), reviewee=w.a, colleague=w.p1).status_code == 303
    assert w.rows(cid, w.a) == {w.p1: True} and f"P1 {w.tag}" in page(new, cid)
    assert post(person, "/app/nominate/confirm", cycle=str(other)).status_code == 303
    assert f"P1 {w.tag}" in page(new, other)  # now it is the person's own choice for this cycle


def test_removing_the_person_from_a_draft_forgets_their_list(w, web):
    cid = w.cycle(people=("a",))
    assert repo_nominate.add_peer(web, cid, w.a, w.p1, w.a, False, MAX_PEERS)
    assert repo_nominate.peer_lists(web, cid)[w.a]["entered_role"] == "self"
    web.execute("DELETE FROM participant WHERE cycle_id = %s", (cid,))
    assert repo_nominate.peer_lists(web, cid) == {}


# --- the launch needs somebody to answer about everyone
def test_a_person_nobody_answers_about_is_named(w, web):
    cid = w.cycle(people=("a", "b"))
    w.conn.execute("UPDATE cycle SET forms_together = false WHERE id = %s", (cid,))  # a waiting list is no form
    w.conn.execute("DELETE FROM participant WHERE cycle_id = %s AND reviewee = %s AND role = 'manager'", (cid, w.a))
    w.conn.execute("UPDATE participant SET approved = false WHERE cycle_id = %s AND reviewee = %s AND role = 'self'", (cid, w.a))
    assert holders.readiness(web, cid)["no_forms"] == [f"A {w.tag}"]
    w.peers(cid, w.a, ["p1"], approved=True)
    assert holders.readiness(web, cid)["no_forms"] == []  # one peer is enough; the rest are warnings
    w.peers(cid, w.a, ["p2"])
    assert holders.readiness(web, cid)["no_forms"] == [f"A {w.tag}"]  # the list would be held


# --- the screens
def test_the_pages_of_a_waiting_list(w, web, dbname):  # noqa: F811
    cid = w.cycle()
    w.peers(cid, w.a, ["p1"])
    w.launch(cid)
    w.conn.execute("INSERT INTO sync_status SELECT x, now() FROM unnest(ARRAY['directory', 'grants']) x ON CONFLICT DO NOTHING")
    app = app_on(dbname)
    boss, person, stranger, hr = (signed(app, e) for e in (w.m, w.a, w.p4, w.hr))
    page = boss.get(f"/app/nominate?cycle={cid}").text
    assert 'id="peer-lists-wait"' in hr.get(f"/app/admin/progress/{cid}").text
    assert "data-approve-list" in page and "data-thin" in page and "чекає на погодження" in page
    assert "Затвердити</button>" not in page  # no single row after the launch
    assert 'id="lists-wait"' in boss.get(f"/app/team?cycle={cid}").text
    mine = person.get(f"/app/nominate?cycle={cid}").text
    assert "data-list-waits" in mine and "data-approve-list" not in mine and 'action="/app/nominate/add"' in mine
    form = {"cycle": str(cid), "reviewee": w.a, "seen": [w.p1]}
    for client, status in ((person, 403), (stranger, 404)):  # the cycle is not named to who has no list in it
        assert post(client, "/app/nominate/approve-list", **form).status_code == status
    assert post(person, "/app/nominate/confirm", cycle=str(cid)).status_code == 409  # nothing was proposed for them
    late = post(boss, "/app/nominate/decide", cycle=str(cid), reviewee=w.a, reviewer=w.p1, action="approve")
    assert late.status_code == 400 and "погоджують цілим" in late.text
    assert post(person, "/app/nominate/add", cycle=str(cid), colleague=w.p2).status_code == 303
    changed = post(boss, "/app/nominate/approve-list", **form)
    assert changed.status_code == 409 and LIST_REFUSED["changed"] in changed.text
    assert post(boss, "/app/nominate/approve-list", **{**form, "seen": [w.p1, w.p2]}).status_code == 303
    done = person.get(f"/app/nominate?cycle={cid}").text
    assert "data-list-waits" not in done and f"Погодив(ла): M {w.tag}" in done and 'action="/app/nominate/add"' not in done
    assert post(person, "/app/nominate/add", cycle=str(cid), colleague=w.p3).status_code == 400
    # HR works on the other list, for that one person
    assert post(hr, "/app/nominate/add", cycle=str(cid), reviewee=w.b, colleague=w.p3).status_code == 303
    assert post(hr, "/app/nominate/approve-list", cycle=str(cid), reviewee=w.b, seen=[w.p3]).status_code == 303
    assert w.rows(cid, w.b) == {w.p3: True}


def test_where_admins_assign_an_admin_with_a_manager_leaves_the_own_list_to_another_admin(w, web, dbname):  # noqa: F811
    cid = w.cycle(mode="admin", peers_open=False, people=())
    w.conn.execute("UPDATE directory SET manager_email = %s WHERE work_email = %s", (w.m, w.hr))
    for reviewer, role in ((w.hr, "self"), (w.m, "manager")):
        w.conn.execute(INSERT, (cid, w.hr, reviewer, role, True, None))
    w.peers(cid, w.hr, ["p1", "p2", "p3"])
    w.conn.execute("INSERT INTO sync_status SELECT x, now() FROM unnest(ARRAY['directory', 'grants']) x ON CONFLICT DO NOTHING")
    hr, path = signed(app_on(dbname), w.hr), f"/app/nominate?cycle={cid}"

    def mine():
        return hr.get(path).text.split("<h2>Мій список</h2>")[1].split('<div class="card">')[0]
    assert "data-approve-list" not in mine() and 'value="approve"' not in mine() and mine().count('value="remove"') == 3
    w.launch(cid)
    assert "data-approve-list" not in mine() and 'value="approve"' not in mine()
    whole = {"cycle": str(cid), "reviewee": w.hr, "seen": [w.p1, w.p2, w.p3]}
    assert post(hr, "/app/nominate/approve-list", **whole).status_code == 403
    w.conn.execute("INSERT INTO directory_grant (email, scope, person_key) SELECT work_email, 'surveys_admin', person_key FROM directory WHERE work_email = %s", (w.z,))
    assert post(signed(app_on(dbname), w.z), "/app/nominate/approve-list", **whole).status_code == 303
    assert "data-approve-list" not in mine() and set(w.rows(cid, w.hr).values()) == {True}


# --- the upgrade of a database with data
def test_the_upgrade_leaves_a_running_cycle_alone_and_holds_the_list_of_a_draft(dbname):  # noqa: F811
    name = "upgrade_" + uuid.uuid4().hex[:10]
    files = sorted((f for f in apply_migrations.MIGRATIONS.iterdir() if f.name.endswith(".sql")), key=lambda f: f.name)
    with psycopg.connect(ADMIN_URL, autocommit=True) as server:
        server.execute(f'CREATE DATABASE "{name}"')
        try:
            with psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=name), autocommit=True) as conn:
                def apply(wanted):
                    for f in wanted:
                        with conn.transaction():
                            conn.execute("SELECT set_config('surveys.protocol_namespace', %s, true)", (protocol.namespace(),))
                            conn.execute(f.read_text(encoding="utf-8"))
                apply(f for f in files if f.name < "0150")
                w = World(conn)
                running, waiting = w.cycle(people=("a",)), w.cycle(people=("a",))
                for cid in (running, waiting):
                    w.peers(cid, w.a, ["p1"], approved=True)
                    w.peers(cid, w.a, ["p2"])
                w.launch(running)
                apply(f for f in files if f.name >= "0150")
                assert w.rows(running, w.a) == {w.p1: True, w.p2: False}
                assert conn.execute("SELECT count(*) FROM peer_list").fetchone()[0] == 0
                w.launch(waiting)
                assert w.rows(waiting, w.a) == {w.p1: False, w.p2: False}
        finally:
            server.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
