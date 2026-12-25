"""«Копіювати цикл» builds the people anew: today's directory, ready forms, the last peers proposed, and the managers set
by hand in the source applied again. Needs VEILBACK_TEST_PG_ADMIN_URL (skipped without it)."""
import pytest

from test_pulse_migrations import ADMIN_URL, admin, dbname  # noqa: F401  (fixtures)
from test_surveys_guards import web_conn
from test_surveys_peer_lists import MAX_PEERS, World, ballot, w, web  # noqa: F401  (fixtures)
from test_surveys_people import app_on, signed
from veilback.core import trial
from veilback.jobs import notify_sender
from veilback.web import repo_copy, repo_cycles, repo_nominate, repo_trial

pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")


def copy(web, w, src, people="reviewed", actor=None):
    return repo_copy.copy_cycle(web, src, "TEST copy", people, actor or w.hr, MAX_PEERS, False)


def managers(w, cid):
    return dict(w.conn.execute("SELECT role, reviewer FROM participant WHERE cycle_id = %s AND reviewee = %s "
                               "AND role IN ('manager', 'manager2')", (cid, w.a)).fetchall())


def move(w, person, boss):
    w.conn.execute("UPDATE directory SET manager_email = %s WHERE work_email = %s", (boss, person))


def named(web, w, src, cid, actor=None):
    return [(n["was"], n["now"], n["reason"]) for n in repo_copy.not_carried(web, src, cid, actor or w.hr)]


@pytest.mark.parametrize("launch_source", [World.launch, World.launch_older])
def test_after_a_move_the_copy_the_approver_the_letters_the_recipient_and_the_page_agree(w, web, dbname,  # noqa: F811
                                                                                         launch_source):
    src = w.cycle(people=("a",))
    w.peers(src, w.a, ["p1", "p2"])  # nobody approved them: the list waits after the launch
    launch_source(w, src)
    move(w, w.a, w.z)
    done = copy(web, w, src)
    cid = done["id"]
    assert managers(w, cid) == {"manager": w.z}
    # the forms are ready as in a fresh draft, also after a source whose list was still waiting
    assert w.conn.execute("SELECT bool_and(approved) FROM participant WHERE cycle_id = %s AND role IN ('self', 'manager')",
                          (cid,)).fetchone()[0] is True
    assert named(web, w, src, cid) == [(w.m, w.z, "directory")]
    for n in (w.p1, w.p2):
        assert repo_nominate.add_peer(web, cid, w.a, n, w.a, False, MAX_PEERS)
    assert repo_cycles.set_recipients(web, cid, w.a, True, False, w.hr) == "ok"  # the manager's tick, given anew
    w.conn.execute("UPDATE cycle SET closes_at = now() + interval '5 days' WHERE id = %s", (cid,))  # a copy has none
    w.launch(cid)
    client = signed(app_on(dbname), w.a)
    page = client.get(f"/app/nominate?cycle={cid}").text
    card = page[page.index("Ваш керівник"):page.index("Мій список")]
    assert f"Z {w.tag}" in card and f"M {w.tag}" not in card
    assert [r[0] for r in w.conn.execute("SELECT person_key FROM report_recipient WHERE cycle_id = %s "
                                         "AND role = 'manager'", (cid,)).fetchall()] == [f"k-z-{w.tag}"]
    assert repo_nominate.approve_list(web, cid, w.a, w.m, [w.p1, w.p2]) == "denied"
    assert repo_nominate.approve_list(web, cid, w.a, w.z, [w.p1, w.p2]) == "ok"
    with web_conn(dbname, role="surveys_notify") as conn:  # the letters: the manager of today, not the old one
        got = {r["email"] for r in conn.execute(notify_sender.PARTICIPANTS_SQL, (cid,)).fetchall()}
    assert got == {w.a, w.z, w.p1, w.p2}
    assert ballot(web, cid, w.z, w.a, "manager") and ballot(web, cid, w.a, w.a, "self")


def test_the_page_names_the_manager_set_by_hand_who_really_approves(w, web, dbname):  # noqa: F811
    cid = w.cycle(people=())
    repo_cycles.generate_participants(web, cid, w.hr, [w.a])
    assert repo_cycles.set_manager(web, cid, w.a, w.z, w.hr) == "ok"
    w.launch(cid)
    client = signed(app_on(dbname), w.a)
    page = client.get(f"/app/nominate?cycle={cid}").text
    card = page[page.index("Ваш керівник"):page.index("Мій список")]
    assert f"Z {w.tag}" in card and f"M {w.tag}" not in card


def test_the_same_people_get_the_proposal_of_their_last_peers(w, web):
    src = w.cycle(people=("a",))
    w.peers(src, w.a, ["p1", "p2", "p3"])
    assert repo_nominate.approve_list(web, src, w.a, w.m, [w.p1, w.p2, w.p3]) == "ok"
    w.launch(src)
    w.finish(src)
    done = copy(web, w, src)
    assert w.rows(done["id"], w.a) == {w.p1: False, w.p2: False, w.p3: False} and done["proposed"] == 1
    assert repo_nominate.peer_lists(web, done["id"])[w.a]["prefilled"]


def test_hand_made_managers_are_applied_again_and_those_that_cannot_be_are_named(w, web):
    src = w.cycle(people=())
    repo_cycles.generate_participants(web, src, w.hr, [w.a])
    assert repo_cycles.set_manager(web, src, w.a, w.z, w.hr) == "ok"
    assert repo_cycles.set_second_manager(web, src, w.a, w.p4, w.hr) == "ok"
    cid = copy(web, w, src)["id"]
    assert managers(w, cid) == {"manager": w.z, "manager2": w.p4} and named(web, w, src, cid) == []
    # the copier would be naming themself
    mine = copy(web, w, src, actor=w.z)["id"]
    assert managers(w, mine) == {"manager": w.m, "manager2": w.p4}
    assert named(web, w, src, mine, w.z) == [(w.z, w.m, "self")]
    # the hand-set manager left: the directory's one, and the name is told
    w.conn.execute("DELETE FROM directory WHERE work_email = %s", (w.z,))
    done = copy(web, w, src)
    assert managers(w, done["id"]) == {"manager": w.m, "manager2": w.p4}
    assert [r["reviewer"] for r in repo_copy.left_behind(web, src, False)["reviewers"]] == [w.z]


def test_a_manager_taken_off_by_hand_stays_off_and_is_named(w, web):
    src = w.cycle(people=())
    repo_cycles.generate_participants(web, src, w.hr, [w.a])
    assert repo_cycles.set_manager(web, src, w.a, "", w.hr) == "ok"
    cid = copy(web, w, src)["id"]
    assert managers(w, cid) == {} and named(web, w, src, cid) == [("", "", "removed")]
    assert managers(w, copy(web, w, cid)["id"]) == {}  # and in a copy of the copy


def test_marks_left_on_every_row_by_the_earlier_copy_are_not_read_as_changes_by_hand(w, web):
    src = w.cycle(people=("a",))  # its manager row is m
    w.conn.execute("UPDATE participant SET set_by = %s WHERE cycle_id = %s AND role = 'manager'", (w.hr, src))
    w.conn.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, 'participants', %s, "
                   "'copied: 1 people')", (src, w.hr))
    move(w, w.a, w.z)
    cid = copy(web, w, src)["id"]
    assert managers(w, cid) == {"manager": w.z} and named(web, w, src, cid) == [(w.m, w.z, "directory")]


def test_a_copy_of_a_trial_takes_the_person_and_none_of_the_made_up(w, web):
    src = repo_trial.create(web, f"k-a-{w.tag}")
    repo_trial.set_people(web, src, w.a, [trial.PEERS[0][0]])
    done = copy(web, w, src, "peers")
    assert managers(w, done["id"]) == {"manager": w.m} and w.rows(done["id"], w.a) == {}
    assert (done["people"], done["gone"], done["skipped_peers"], done["skipped_reviewers"]) == (1, 0, 0, 0)
    assert named(web, w, src, done["id"]) == []
    assert w.conn.execute("SELECT trial_owner FROM cycle WHERE id = %s", (done["id"],)).fetchone()[0] is None
