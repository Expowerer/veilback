"""Fixes from the reviews of 0.1.20 (FIX_021_REVIEW.md, part D2): what the participation list, «mark done», the two counts,
the 1-2-1, the administrators' reminder, the reminder after an extension and the anonymous file say. Needs
VEILBACK_TEST_PG_ADMIN_URL, the last one pure."""
from datetime import datetime, timezone

import pytest

from test_pulse_migrations import ADMIN_URL, admin, dbname  # noqa: F401  (fixtures)
from test_surveys_020_letters import CLOSES, c, closed, kyiv, listed, mail_run  # noqa: F401  (c is a fixture)
from test_surveys_assistant import env, mail  # noqa: F401 (env is a fixture)
from test_surveys_archive import app_of, browsers, post
from test_surveys_guards import web_conn
from test_surveys_peer_lists import INSERT
from test_surveys_report_check import LINK, built, bulk, mailer, release
from veilback.core import notify as n
from veilback.jobs import notify_sender
from veilback.web import repo_one_to_one, repo_reissue
from older_cycle import before_owner_rules

needs_db = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")


def quiet(conn):
    """Write rows the triggers would refuse or change."""
    class Quiet:
        def __enter__(self):
            self.t = conn.transaction()
            self.t.__enter__()
            conn.execute("SET LOCAL session_replication_role = replica")

        def __exit__(self, *exc):
            return self.t.__exit__(*exc)
    return Quiet()


# ---- P4: «not shown» is decided by the forms given out, never by a refusal
@needs_db
def test_not_shown_comes_from_forms_given_out_and_a_declined_form_is_one_not_sent(c):
    people = c.people(11)
    two, declined, all_declined, sent = people[:4]
    cid = closed(c, people)  # one report form each about b, and one about a from the first
    with quiet(c.conn):
        c.conn.execute("DELETE FROM participant WHERE cycle_id = %s AND reviewee = ANY(%s)", (cid, [c.a, c.z]))
        for who, reviewees in ((two, [c.a]), (declined, [c.a, c.z]), (all_declined, [c.a, c.z]), (sent, [c.a, c.z])):
            for reviewee in reviewees:
                c.conn.execute(INSERT, (cid, reviewee, who, "report", True, None))
        c.conn.execute("UPDATE participant SET done = true WHERE cycle_id = %s AND reviewer = ANY(%s)", (cid, [two, sent]))
        c.conn.execute("UPDATE participant SET done = true WHERE cycle_id = %s AND reviewer = %s AND reviewee = %s",
                       (cid, declined, c.b))
        c.conn.execute("UPDATE participant SET declined = true WHERE cycle_id = %s AND ((reviewer = %s AND reviewee <> %s) "
                       "OR reviewer = %s)", (cid, declined, c.b, all_declined))
    listed(c, cid, c.z)
    c.conn.execute("INSERT INTO published_counts (cycle_id, destroyed) VALUES (%s, 1) "
                   "ON CONFLICT (cycle_id) DO UPDATE SET destroyed = 1", (cid,))  # the record of the aggregation
    states = dict(c.conn.execute("SELECT name, state FROM participation_list(%s, %s)", (c.z, cid)).fetchall())
    assert [states[f"R{i}"] for i in range(4)] == ["hidden", "not_all", "not_all", "all"]


# ---- P5: «mark done» writes the same journal line whether the form had been sent
@needs_db
def test_mark_done_leaves_the_same_line_for_a_sent_and_an_open_form(c, dbname):  # noqa: F811
    people = c.people(2)
    cid = c.running(people)
    before_owner_rules(c.conn, cid)
    c.sent(cid, people[:1])
    lines = []
    with web_conn(dbname) as web:
        for who in people:
            assert repo_reissue.mark_done(web, cid, who, c.b, "report", c.hr)
            lines.append(c.conn.execute("SELECT action, actor, detail FROM cycle_audit WHERE cycle_id = %s", (cid,)).fetchall())
    assert len(lines[0]) == 1 and lines[1] == lines[0] * 2
    assert c.conn.execute("SELECT reviewer FROM hr_marked_done WHERE cycle_id = %s", (cid,)).fetchall() == [(people[1],)]


@needs_db
def test_mark_done_is_refused_under_the_new_rules_with_one_text(c, dbname):  # noqa: F811
    people = c.people(2)
    cid = c.running(people)
    c.sent(cid, people[:1])
    with web_conn(dbname) as web:
        for who in people:
            with pytest.raises(repo_reissue.NoMarkDone):
                repo_reissue.mark_done(web, cid, who, c.b, "report", c.hr)
    assert c.conn.execute("SELECT count(*) FROM hr_marked_done WHERE cycle_id = %s", (cid,)).fetchone()[0] == 0
    assert c.conn.execute("SELECT count(*) FROM participant WHERE cycle_id = %s AND done", (cid,)).fetchone()[0] == 1


# ---- P6: the days and «few» are fixed at the first count
def days(c, cid):
    return c.conn.execute("SELECT moment, day::text, range FROM fill_moment WHERE cycle_id = %s ORDER BY day", (cid,)).fetchall()


@needs_db
def test_an_extension_after_the_first_count_neither_moves_nor_repeats_a_count(c):
    cid = c.running(c.people(12))
    c.count(kyiv(3, 8))
    assert days(c, cid) == [("middle", "2027-03-08", "low"), ("near", "2027-03-12", None)]
    c.conn.execute("UPDATE cycle SET closes_at = %s WHERE id = %s", (kyiv(3, 30, 18), cid))
    c.count(kyiv(3, 12))
    assert days(c, cid)[1] == ("near", "2027-03-12", "low")
    c.count(kyiv(3, 26))  # «3 days before» of the new deadline
    assert len(days(c, cid)) == 2
    assert c.conn.execute("SELECT day::text FROM fill_range WHERE cycle_id = %s", (cid,)).fetchone()[0] == "2027-03-12"


@needs_db
@pytest.mark.parametrize("people, declined, words", [(12, 3, ["low", "low"]), (9, 0, ["few", "few"])])
def test_few_is_decided_at_the_first_count_only(c, people, declined, words):
    everybody = c.people(people)
    cid = c.running(everybody)
    c.count(kyiv(3, 8))
    c.conn.execute("UPDATE participant SET declined = true WHERE cycle_id = %s AND reviewer = ANY(%s)",
                   (cid, everybody[:declined]))
    c.count(kyiv(3, 12))
    assert [w for _, _, w in days(c, cid)] == words


@needs_db
def test_a_form_marked_as_done_leaves_the_base(c):
    people = c.people(20)
    cid = c.running(people)
    for who in people[:4]:
        c.conn.execute("INSERT INTO hr_marked_done (cycle_id, reviewee, reviewer, role) VALUES (%s, %s, %s, 'report')",
                       (cid, c.b, who))
    c.sent(cid, people[:4] + people[4:11])  # 7 of 16, not 7 of 20
    c.count(kyiv(3, 8))
    assert c.moments(cid) == [("middle", "enough")]


# ---- L4: the 1-2-1 is the direct manager's
@needs_db
def test_the_one_to_one_goes_to_the_second_manager_only_without_a_direct_one(env, dbname, monkeypatch):  # noqa: F811
    cid = built(env, new_rules=True)
    hr = browsers(app_of(env), "hr")["hr"]
    bulk(hr, cid, mail("ann"))
    release(hr, cid, mail("ann"))
    with quiet(env.db):
        env.db.execute("UPDATE report SET access_manager2_person = 'k-boss' WHERE cycle_id = %s AND reviewee = %s",
                       (cid, mail("ann")))

    def who():
        now = datetime.now(timezone.utc)
        with env.web() as conn:
            tasks = [w for w in ("mgr", "boss") if mail("ann") in
                     [r["reviewee"] for r in repo_one_to_one.for_manager(conn, mail(w))]]
            relations = [w for w in ("mgr", "boss") if repo_one_to_one.relation(conn, mail(w), cid, mail("ann")) == "manager"]
        env.db.execute("DELETE FROM notify_outbox")
        env.db.execute("DELETE FROM one_to_one_notice")
        with env.web() as conn:
            conn.execute("RESET ROLE")
            conn.execute("SET ROLE surveys_notify")
            notify_sender.queue_events(conn, now)
        letters = [r["recipient"] for r in env.db.execute(
            "SELECT recipient FROM notify_outbox WHERE kind = %s ORDER BY 1", (n.ONE_TO_ONE,)).fetchall()]
        return tasks, relations, letters

    assert who() == (["mgr"], ["mgr"], [mail("mgr")])
    with quiet(env.db):
        env.db.execute("UPDATE report SET access_manager_person = NULL WHERE cycle_id = %s AND reviewee = %s",
                       (cid, mail("ann")))
    assert who() == (["boss"], ["boss"], [mail("boss")])


# ---- L6: the administrators are told what a waiting list means, with no name and no number
@needs_db
def test_the_admin_reminder_says_these_people_will_not_be_rated(c, dbname):  # noqa: F811
    cid = c.running(c.people(2))
    with quiet(c.conn):
        c.conn.execute("INSERT INTO peer_list (cycle_id, reviewee, held, entered_by, entered_role, entered_at) "
                       "VALUES (%s, %s, true, %s, 'self', now()) ON CONFLICT (cycle_id, reviewee) DO UPDATE SET held = true", (cid, c.a, c.a))
        c.conn.execute("UPDATE cycle SET closes_at = now() + interval '5 days' WHERE id = %s", (cid,))
    c.conn.execute("INSERT INTO notify_outbox (cycle_id, kind, recipient, slot) VALUES (%s, %s, %s, '2027-03-08')",
                   (cid, n.REMINDER_ADMIN, c.hr))
    with web_conn(dbname, "surveys_notify") as conn:
        _, _, told, _, _ = notify_sender._letter_parts(conn, datetime.now(timezone.utc), c.hr)
    text = n.render_letter([], told, "https://s/", "https://s/p", "en")[1]
    assert "these people will not be rated" in text


# ---- L13: «the next day» after an extension
@pytest.mark.parametrize("made, slot", [(kyiv(3, 12), None), (kyiv(3, 15, 9), "2027-03-16"),
                                        (kyiv(3, 18), "2027-03-19"), (None, None)])
def test_the_day_after_reminder_follows_when_the_extension_was_made(made, slot):
    assert n.after_extension_slot(CLOSES, made) == slot


@needs_db
def test_the_database_notes_when_a_deadline_was_extended(c, dbname):  # noqa: F811
    cid = c.running(c.people(2))
    c.conn.execute("UPDATE cycle SET extended_from = %s, closes_at = %s WHERE id = %s", (CLOSES, kyiv(3, 31, 18), cid))
    made = c.conn.execute("SELECT extended_at FROM cycle WHERE id = %s", (cid,)).fetchone()[0]
    assert abs((made - datetime.now(timezone.utc)).total_seconds()) < 60
    with web_conn(dbname, "surveys_notify") as conn:
        assert conn.execute("SELECT extended_at FROM cycle WHERE id = %s", (cid,)).fetchone()["extended_at"] == made
