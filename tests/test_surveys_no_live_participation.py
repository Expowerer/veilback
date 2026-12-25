"""0180: while answers are collected nobody, HR and administrators included, learns whether one chosen person has
answered: not from any page, and not by comparing two looks before and after something they do themselves. The attack is
played on the real tables and the real web app. Needs VEILBACK_TEST_PG_ADMIN_URL."""
import re
from datetime import datetime, timezone

import psycopg
import pytest

from test_pulse_migrations import ADMIN_URL, admin, dbname  # noqa: F401  (fixtures)
from test_surveys_guards import web_conn
from test_surveys_peer_lists import INSERT, World
from test_surveys_people import app_on, post, signed
from veilback.core import notify as n
from veilback.jobs import notify_sender
from veilback.web import repo_late, repo_nominate, repo_progress
from older_cycle import older_rules

pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")


class Watched(World):
    """hr holds every wide right. 12 people have one form each from the launch; p1 is the person hr wants to know about."""

    def __init__(self, conn):
        super().__init__(conn)
        for scope in ("surveys_hr", "surveys_exec"):
            conn.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, %s, %s)",
                         (self.hr, scope, f"k-hr-{self.tag}"))
        conn.execute("INSERT INTO sync_status (sync_type, last_success_at) VALUES ('directory', now()), ('grants', now()) "
                     "ON CONFLICT (sync_type) DO UPDATE SET last_success_at = now()")
        self.others = [f"r{i}-{self.tag}@x.test" for i in range(12)]
        for i, mail in enumerate(self.others):
            conn.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, %s, %s)",
                         (mail, f"R{i}", f"k-r{i}-{self.tag}"))

    def running(self, people, waits=None):
        """`people` get one form each about b; `waits` is the only name on the undecided list of a."""
        cid = self.cycle(people=())
        # the other 0.1.20 rules apply; forms that wait for a list would leave b with none to count
        self.conn.execute("UPDATE cycle SET forms_together = false WHERE id = %s", (cid,))
        for who in (self.a, self.b):  # under review, without a self form: the counted forms are those of `people`
            self.conn.execute(INSERT, (cid, who, who, "self", False, None))
        for mail in people:
            self.conn.execute(INSERT, (cid, self.b, mail, "report", True, None))
        if waits:
            self.conn.execute(INSERT, (cid, self.a, waits, "peer", False, self.a))
        self.start(cid)
        return cid

    def start(self, cid):
        """A cycle of before the new rules (0190): these tests hold its daily count."""
        with older_rules(self.conn):
            self.conn.execute("UPDATE cycle SET status = 'launched', launched_at = now() - interval '2 days' WHERE id = %s",
                              (cid,))
        with self.conn.transaction():
            self.conn.execute("SET LOCAL session_replication_role = replica")
            self.conn.execute("UPDATE cycle SET real_run = true WHERE id = %s", (cid,))

    def answered(self, cid, people, x=None):
        """Exactly these have answered. `x` = (person, yes or no) with every trace a person leaves by coming."""
        run = self.conn.execute
        run("UPDATE participant SET done = (reviewer = ANY(%s)) WHERE cycle_id = %s", (list(people), cid))
        if x:
            who, yes = x
            run("UPDATE participant SET done = %s WHERE cycle_id = %s AND reviewer = %s AND approved", (yes, cid, who))
            run("DELETE FROM issuance WHERE cycle_id = %s AND reviewer = %s", (cid, who))
            run("DELETE FROM directory_signin WHERE work_email = %s", (who,))
            run("DELETE FROM directory_mismatch")
            if yes:
                run("INSERT INTO issuance (cycle_id, reviewer, reviewee, role) SELECT cycle_id, reviewer, reviewee, role "
                    "FROM participant WHERE cycle_id = %s AND reviewer = %s AND approved", (cid, who))
                run("INSERT INTO directory_signin (work_email) VALUES (%s)", (who,))
            else:
                run("INSERT INTO directory_mismatch (work_email, display_name, reason) VALUES (%s, 'P1', 'never_signed_in')", (who,))

    def next_day(self):
        for table, refresh in (("fill_range", "refresh_fill_ranges"), ("answers_warning", "refresh_answers_warnings")):
            self.conn.execute(f"UPDATE {table} SET day = day - 1")
            self.conn.execute(f"SELECT {refresh}()")

    def range(self, cid):
        return self.conn.execute("SELECT range FROM fill_range WHERE cycle_id = %s", (cid,)).fetchone()[0]


@pytest.fixture
def w(admin):  # noqa: F811
    return Watched(admin)


def text(page):
    assert page.status_code == 200, page.text[:300]
    return re.sub(r'name="csrf" value="[^"]+"|\d+ мс|nonce="[^"]+"|bw-[0-9a-f]{6}', "", page.text)  # the last: a random tab group


def tiles(page):
    """The part of the progress page above the list of people, without the number of people asked."""
    return re.sub(r"<b>\d+</b>", "", text(page).split('id="fill-range"')[1].split("<table>")[0])


def look(hr, cid, x):
    """Everything HR, an admin or an executive can open about a running cycle and this person."""
    search = text(post(hr, "/app/admin/support/search", cycle=str(cid), q=x))  # the address goes in the body
    return [search] + [text(hr.get(url)) for url in (
        "/app/", f"/app/admin/progress/{cid}", "/app/admin/employees", "/app/system", "/app/admin/cycles",
        f"/app/admin/cycles/{cid}", f"/app/admin/manage/{cid}", f"/app/admin/cycles/{cid}/add-people",
        f"/app/admin/cycles/{cid}/access",
        f"/app/admin/cycles/{cid}/administrators",
        f"/app/nominate?cycle={cid}", "/app/team", "/app/heatmap", "/app/results", f"/app/admin/support?cycle={cid}",
        f"/app/admin/cycles/{cid}/people", f"/app/admin/cycles/{cid}/reports")]


def approve(w, web, cid):
    assert repo_nominate.approve_list(web, cid, w.a, w.hr, [w.p1]) == "ok"


def add(w, web, cid):
    assert repo_late.add(web, cid, w.b, [(w.p1, "report")], False, w.hr, 50) == 1


@pytest.mark.parametrize("act", [approve, add])
def test_one_person_let_in_at_a_chosen_moment_is_never_told_apart(w, dbname, act):  # noqa: F811
    """After every number of answers of the others (each has one form, so which of them does not matter), before and after
    the next daily count: the pages are the same whether the person let in has answered or not."""
    cid = w.running(w.others, waits=w.p1 if act is approve else None)
    hr = signed(app_on(dbname), w.hr)
    progress = f"/app/admin/progress/{cid}"
    w.next_day()
    before = tiles(hr.get(progress))
    with web_conn(dbname) as web:
        act(w, web, cid)
    w.answered(cid, [], (w.p1, True))
    assert tiles(hr.get(progress)) == before
    seen = []
    for n in range(len(w.others) + 1):
        def views():
            return look(hr, cid, w.p1) if n in (5, 12) else [text(hr.get(progress))]
        w.answered(cid, w.others[:n], (w.p1, False))
        w.next_day()
        without = views(), w.conn.execute("SELECT reminder_fill_range(%s)", (cid,)).fetchone()[0]
        w.answered(cid, w.others[:n], (w.p1, True))  # the person comes and answers between two looks of one day
        assert views() == without[0], n
        w.next_day()
        assert (views(), w.conn.execute("SELECT reminder_fill_range(%s)", (cid,)).fetchone()[0]) == without, n
        seen.append(without[1])
    assert seen == ["less"] * 6 + ["half"] * 7  # none and all have no word of their own


def test_what_hr_does_to_a_person_answers_nothing(w, dbname):  # noqa: F811
    """«Mark as done» and «give access again», for somebody who has answered, has begun, or has not come."""
    hr, seen = signed(app_on(dbname), w.hr), set()
    cid = w.running([*w.others, w.p1])
    for action in ("done", "reissue"):
        for state in ("answered", "begun", "nothing"):
            w.conn.execute("DELETE FROM hr_marked_done")
            w.conn.execute("DELETE FROM ballot_reissue")
            w.answered(cid, w.others[:6], (w.p1, state != "nothing"))
            w.conn.execute("UPDATE participant SET done = %s WHERE cycle_id = %s AND reviewer = %s", (state == "answered", cid, w.p1))
            w.next_day()
            before = text(hr.get(f"/app/admin/progress/{cid}"))
            got = post(hr, f"/app/admin/support/{action}", cycle=str(cid), reviewer=w.p1, reviewee=w.b, role="report", q=w.p1)
            seen.add((action, text(hr.get(got.headers["location"]))))
            w.next_day()
            assert text(hr.get(f"/app/admin/progress/{cid}")) == before, (action, state)
    assert len(seen) == 2  # one answer per action, whatever the state was


def test_what_remains_a_range_never_says_it_about_one_person_of_the_launch(w):
    """The answer of a person who was there at the launch may be the one that moves the range. Whoever reads it and knows
    their own form cannot tell: for each range and each state of their own form both are possible."""
    cid = w.running(w.others)
    me, x, rest = w.others[0], w.others[1], w.others[2:]
    possible = {}
    for mine in (False, True):
        for yes in (False, True):
            for n in range(len(rest) + 1):
                w.answered(cid, [*rest[:n], *([me] if mine else []), *([x] if yes else [])])
                w.next_day()
                possible.setdefault((w.range(cid), mine), set()).add(yes)
    assert possible == {(r, mine): {False, True} for r in ("less", "half") for mine in (False, True)}


def test_no_range_where_a_few_people_decide_it(w, admin):  # noqa: F811
    def ranges(cid):
        out = set()
        for n in (0, 6, 12):
            w.answered(cid, w.others[:n])
            w.next_day()
            out.add(w.range(cid))
        return out
    assert ranges(w.running(w.others[:9])) == {"few"}
    # ten names, but one was added by hand and cannot sign in: the admin knows that this one does not answer
    hand = w.others[9]
    admin.execute("UPDATE directory SET person_key = 'hand:9' WHERE work_email = %s", (hand,))
    admin.execute("INSERT INTO manual_person (person_key, work_email, display_name, added_by) VALUES ('hand:9', %s, 'H', %s)", (hand, w.hr))
    assert ranges(w.running(w.others[:10])) == {"few"}
    # one person with more than a quarter of the forms
    cid = w.cycle(people=())
    for mail in w.others[:8] + w.others[10:]:
        admin.execute(INSERT, (cid, w.b, mail, "report", True, None))
    for about in (w.a, w.m, w.z, w.p2):
        admin.execute(INSERT, (cid, about, w.others[0], "report", True, None))
    w.start(cid)
    assert ranges(cid) == {"few"}


def test_the_last_count_is_made_after_the_close_and_then_stays(w):
    cid = w.running(w.others)
    w.next_day()
    w.answered(cid, w.others)
    w.finish(cid)
    w.next_day()
    w.answered(cid, [])
    w.next_day()
    assert w.conn.execute("SELECT range, final FROM fill_range WHERE cycle_id = %s", (cid,)).fetchone() == ("half", True)


def test_the_web_role_reads_neither_the_excluded_forms_nor_starts_a_count(w, dbname):  # noqa: F811
    with web_conn(dbname) as web:
        assert repo_progress.fill_range(web, w.running(w.others)) is None
        for sql in ("SELECT * FROM uncounted_form", "SELECT refresh_fill_ranges()", "UPDATE fill_range SET range = 'half'",
                    "SELECT * FROM counted_forms(gen_random_uuid())"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                web.execute(sql)


def test_view_as_shows_no_form_as_sent_and_keeps_up_with_the_tables(w, dbname):  # noqa: F811
    cid = w.running([*w.others, w.p1])
    w.answered(cid, [], (w.p1, True))
    with web_conn(dbname) as web:
        web.execute("SET search_path TO view_as, public")
        assert web.execute("SELECT done, declined FROM participant WHERE cycle_id = %s AND reviewer = %s", (cid, w.p1)).fetchone() == \
            {"done": False, "declined": False}
        assert web.execute("SELECT count(*) AS n FROM issuance").fetchone()["n"] == 0
    for table in ("participant", "issuance", "pulse_issuance"):
        columns = {s: {r[0] for r in w.conn.execute("SELECT column_name FROM information_schema.columns WHERE table_schema = %s "
                                                    "AND table_name = %s", (s, table))} for s in ("public", "view_as")}
        assert columns["public"] == columns["view_as"], table


# ---- the rules of cycles launched from now on (0203-0206): two counts, their letter and the list by name
def approve_empty_list(conn, cid, who, by):
    """0195: forms about a person go out only once their list is approved, so it is, in the draft."""
    conn.execute("INSERT INTO peer_list (cycle_id, reviewee, approved_by, approved_role, approved_at) "
                 "VALUES (%s, %s, %s, 'manager', now())", (cid, who, by))


def new_running(w, people):
    """`people` get one form each about b, launched with the new rules; the middle is 8 March 2027, 3 days before the
    deadline is the 12th."""
    cid = w.cycle(people=())
    for who in (w.a, w.b):
        w.conn.execute(INSERT, (cid, who, who, "self", False, None))
    w.conn.execute(INSERT, (cid, w.b, w.m, "manager", False, None))  # a manager to write to; this form is not given out
    for mail in people:
        w.conn.execute(INSERT, (cid, w.b, mail, "report", True, None))
    approve_empty_list(w.conn, cid, w.b, w.m)
    w.conn.execute("UPDATE cycle SET status = 'launched', launched_at = '2027-03-01 09:00+02', "
                   "closes_at = '2027-03-15 18:00+02' WHERE id = %s", (cid,))
    with w.conn.transaction():  # a real cycle whose code was announced on the day of the launch
        w.conn.execute("SET LOCAL session_replication_role = replica")
        w.conn.execute("UPDATE cycle SET real_run = true WHERE id = %s", (cid,))
        w.conn.execute("INSERT INTO cycle_code_announced (cycle_id, idx, holder_email, announced_at) "
                       "VALUES (%s, 1, 'h@x.test', '2027-03-01 09:00+02')", (cid,))
    return cid


def test_new_rules_no_page_and_no_letter_moves_with_one_answer_between_the_counts(w, dbname):  # noqa: F811
    cid = new_running(w, [*w.others, w.p1])
    hr = signed(app_on(dbname), w.hr)

    def views():
        with web_conn(dbname, "surveys_notify") as conn:
            notify_sender.queue_events(conn, datetime(2027, 3, 9, 9, 0, tzinfo=timezone.utc))
        sent = w.conn.execute("SELECT kind, recipient, slot FROM notify_outbox WHERE cycle_id = %s AND NOT kind = ANY(%s) "
                              "ORDER BY 1, 2, 3", (cid, list(n.REMINDER_KINDS + (n.REMINDER_ADMIN,)))).fetchall()
        assert hr.get(f"/app/admin/progress/{cid}/participation").status_code == 404
        return look(hr, cid, w.p1), sent, w.conn.execute("SELECT reminder_fill_range(%s)", (cid,)).fetchone()[0]

    # (the count made before the two looks, a later pass between them with no moment of its own, others who sent)
    for counted_at, between, others in ((None, "2027-03-05 09:30+02", 3), ("2027-03-08 09:30+02", "2027-03-10 09:30+02", 3),
                                        (None, "2027-03-11 09:30+02", 12)):
        w.answered(cid, w.others[:others], (w.p1, False))
        if counted_at:
            w.conn.execute("SELECT refresh_fill_counts(%s)", (counted_at,))
        without = views()
        w.answered(cid, w.others[:others], (w.p1, True))
        w.conn.execute("SELECT refresh_fill_counts(%s)", (between,))
        assert views() == without, (counted_at, others)
    assert without[2] == "low" and (n.LOW_PARTICIPATION, w.m, "2027-03-08") not in without[1]  # the letter is of its day


def test_new_rules_a_range_never_says_it_about_one_person(w):
    cid = new_running(w, w.others)
    me, x, rest = w.others[0], w.others[1], w.others[2:]
    w.conn.execute("SELECT refresh_fill_counts('2027-03-08 09:30+02')")  # fixes the base
    possible = {}
    for mine in (False, True):
        for yes in (False, True):
            for count in range(len(rest) + 1):
                w.answered(cid, [*rest[:count], *([me] if mine else []), *([x] if yes else [])])
                word = w.conn.execute("SELECT fill_of_base(%s)", (cid,)).fetchone()[0]
                possible.setdefault((word, mine), set()).add(yes)
    assert possible == {(r, mine): {False, True} for r in ("low", "enough") for mine in (False, True)}


def test_the_pages_of_summaries_do_not_move_while_answers_are_collected(w, dbname):  # noqa: F811
    """0200: the heat map's line about reports not opened yet counts reports of closed cycles only; no tab and no file
    of a running cycle exists."""
    cid = w.running(w.others)
    hr = signed(app_on(dbname), w.hr)
    urls = ("/app/heatmap", "/app/heatmap?tab=nb", "/app/heatmap?tab=sum", f"/app/results?cycle={cid}")

    def views():
        return [text(hr.get(url)) for url in urls] + [hr.get(f"/app/results/export.csv?cycle={cid}").status_code]

    before = views()
    for n in (1, 5, len(w.others)):
        w.answered(cid, w.others[:n])
        assert views() == before, n
    assert 'id="not-opened"' not in before[0] and before[-1] == 403


# ---- forms held until the list is approved (0195, `forms_together`)
def test_held_forms_tell_nothing_about_one_answer_or_whose_list_holds_them(w, dbname):  # noqa: F811
    """b's forms are out, a's wait for the list: p1 has one of each, p2 only a waiting one."""
    cid = w.cycle(people=())
    w.conn.execute(INSERT, (cid, w.a, w.a, "self", True, None))
    w.conn.execute(INSERT, (cid, w.a, w.m, "manager", True, None))
    for name in (w.p1, w.p2):
        w.conn.execute(INSERT, (cid, w.a, name, "peer", False, w.a))
    w.conn.execute(INSERT, (cid, w.b, w.b, "self", True, None))
    for mail in (*w.others, w.p1):
        w.conn.execute(INSERT, (cid, w.b, mail, "report", True, None))
    approve_empty_list(w.conn, cid, w.b, w.m)
    w.conn.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
    with w.conn.transaction():  # a real cycle (the web app of these tests runs in real mode), its code announced
        w.conn.execute("SET LOCAL session_replication_role = replica")
        w.conn.execute("UPDATE cycle SET real_run = true WHERE id = %s", (cid,))
        w.conn.execute("INSERT INTO cycle_code_announced (cycle_id, idx, holder_email, announced_at) "
                       "VALUES (%s, 1, 'h@x.test', now())", (cid,))
    assert w.conn.execute("SELECT DISTINCT reviewee FROM held_form WHERE cycle_id = %s", (cid,)).fetchall() == [(w.a,)]
    app = app_on(dbname)
    hr = signed(app, w.hr)
    people = {who: signed(app, who) for who in (w.p1, w.p2, w.b, w.others[0])}

    def queued():
        with web_conn(dbname, "surveys_notify") as conn:
            notify_sender.queue_events(conn, datetime.now(timezone.utc))
        return w.conn.execute("SELECT kind, recipient FROM notify_outbox WHERE cycle_id = %s ORDER BY 1, 2", (cid,)).fetchall()

    def views():
        # without the date a browser keeps a draft until: «now» plus half a year, a new value at every look
        theirs = {who: [re.sub('data-kept-open="[^"]*"', "", text(c.get(url))) for url in ("/app/", "/app/team")]
                  for who, c in people.items() if who != w.p1}
        return (look(hr, cid, w.p1), theirs, queued(),
                w.conn.execute("SELECT reminder_fill_range(%s)", (cid,)).fetchone()[0])

    queued()  # the launch letters first, so that the system page shows the same queue at both looks
    for others in (0, 5, len(w.others)):
        w.answered(cid, w.others[:others], (w.p1, False))
        without = views()
        w.answered(cid, w.others[:others], (w.p1, True))
        assert views() == without, others
    # whose list holds a form back is not said to a colleague, also not to one who will answer about that person
    name = f"A {w.tag}"
    for who, client in people.items():
        for url in ("/app/", "/app/team"):
            page = client.get(url).text
            assert name not in page and w.a not in page, (who, url)
    assert "TEST " + w.tag not in people[w.p2].get("/app/").text  # nothing given out: the cycle is not there at all
    assert people[w.p2].get(f"/app/nominate?cycle={cid}").status_code == 404
    assert not [kind for kind, to in queued() if to == w.p2]


def test_new_rules_mark_done_answers_nothing(w, dbname):  # noqa: F811
    """There is no «mark done» in these cycles: page, redirect and journal are the same whether the form had been sent."""
    cid = new_running(w, [*w.others, w.p1])
    hr = signed(app_on(dbname), w.hr)

    def attempt(sent):
        w.answered(cid, w.others[:3], (w.p1, sent))
        r = post(hr, "/app/admin/support/done", cycle=str(cid), reviewer=w.p1, reviewee=w.b, role="report", q=w.p1)
        lines = w.conn.execute("SELECT count(*) FROM cycle_audit WHERE cycle_id = %s AND action = 'mark_done'",
                               (cid,)).fetchone()[0]
        return r.status_code, r.headers["location"], text(hr.get(r.headers["location"])), lines

    without = attempt(False)
    assert attempt(True) == without
    assert without[0] == 303 and "msg=no-done" in without[1] and without[3] == 0
    assert 'action="/app/admin/support/done"' not in without[2]
