"""0203-0206, cycles with the new rules (0190): the two participation counts and the letter about few forms, the letters
about lists of colleagues, the 1-2-1 after publication, the reminder after an extension and the list of participation by
name. Needs VEILBACK_TEST_PG_ADMIN_URL."""
import re
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import psycopg
import pytest

from test_pulse_migrations import ADMIN_URL, admin, dbname  # noqa: F401  (fixtures)
from test_surveys_add_people import notifier  # noqa: F401  (the fake notifier)
from test_surveys_archive import app_of, browsers, post
from test_surveys_assistant import env, mail  # noqa: F401 (env is a fixture)
from test_surveys_guards import web_conn
from test_surveys_no_live_participation import approve_empty_list
from test_surveys_peer_lists import INSERT, World
from test_surveys_people import app_on, signed
from test_surveys_report_check import LINK, built, bulk, mailer, release
from veilback.core import notify as n
from veilback.core.report_tips import GENERAL
from veilback.core.one_to_one import clean_link, parse_hosts
from veilback.jobs import notify_sender

pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")


def kyiv(month, day, hour=9, minute=30):
    return datetime(2027, month, day, hour, minute, tzinfo=n.KYIV)


START, CLOSES = kyiv(3, 1), kyiv(3, 15, 18)  # middle: Monday the 8th; 3 days before: Friday the 12th


class Counted(World):
    def people(self, count):
        out = [f"r{i}-{self.tag}@x.test" for i in range(count)]
        for i, address in enumerate(out):
            self.conn.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, %s, %s)",
                              (address, f"R{i}", f"k-r{i}-{self.tag}"))
        return out

    def running(self, reviewers):
        """One form each about b, launched with the new rules; the manager rows are not given out, so only these count."""
        cid = self.cycle(people=())
        for who in (self.a, self.b):
            self.conn.execute(INSERT, (cid, who, who, "self", False, None))
        self.conn.execute(INSERT, (cid, self.b, self.m, "manager", False, None))
        for address in reviewers:
            self.conn.execute(INSERT, (cid, self.b, address, "report", True, None))
        approve_empty_list(self.conn, cid, self.b, self.m)
        self.conn.execute("UPDATE cycle SET status = 'launched', launched_at = %s, closes_at = %s WHERE id = %s",
                          (START, CLOSES, cid))
        return cid

    def team(self, count, forms=1, size=None):
        """A launched cycle where the manager has `count` direct reports with `forms` forms each to fill in."""
        people = self.people(count)
        cid = self.running([])
        with self.conn.transaction():
            self.conn.execute("SET LOCAL session_replication_role = replica")
            for i, address in enumerate(people):
                self.conn.execute(INSERT, (cid, address, self.m, "manager", False, None))
                for k in range(size[i] if size else forms):
                    self.conn.execute(INSERT, (cid, f"about{k}-{self.tag}@x.test", address, "report", True, None))
        return cid, people

    def sent_forms(self, cid, count):
        self.conn.execute("UPDATE participant SET done = false WHERE cycle_id = %s", (cid,))
        self.conn.execute("UPDATE participant p SET done = true FROM (SELECT ctid FROM participant WHERE cycle_id = %s "
                          "AND role = 'report' AND approved AND NOT declined ORDER BY reviewer, reviewee LIMIT %s) x "
                          "WHERE p.ctid = x.ctid", (cid, count))

    def told(self, cid, day):
        return [r[0] for r in self.conn.execute("SELECT email FROM low_participation_managers(%s, %s)", (cid, day.date()))]

    def sent(self, cid, people):
        self.conn.execute("UPDATE participant SET done = (reviewer = ANY(%s)) WHERE cycle_id = %s", (list(people), cid))

    def count(self, when):
        self.conn.execute("SELECT refresh_fill_counts(%s)", (when,))

    def moments(self, cid):
        return self.conn.execute("SELECT moment, range FROM fill_moment WHERE cycle_id = %s AND range IS NOT NULL "
                                 "ORDER BY day, moment", (cid,)).fetchall()


@pytest.fixture
def c(admin):  # noqa: F811
    return Counted(admin)


def mail_run(dbname, now, kind, cid):  # noqa: F811
    """Who has a row of this kind about this cycle after one pass of the queue at `now`."""
    with web_conn(dbname, "surveys_notify") as conn:
        notify_sender.queue_events(conn, now)
        return [r["recipient"] for r in conn.execute(
            "SELECT recipient FROM notify_outbox WHERE kind = %s AND cycle_id = %s ORDER BY 1", (kind, cid)).fetchall()]


# ---- the two counts
def test_two_counts_at_two_moments_over_the_base_of_the_first(c):
    people = c.people(20)
    cid = c.running(people[:18])
    c.sent(cid, people[:7])
    c.count(kyiv(3, 5))
    c.count(kyiv(3, 8, 8, 59))  # before 09:00 of the day
    assert c.moments(cid) == []
    c.conn.execute("SELECT refresh_fill_counts(%s)", (kyiv(3, 8),))
    assert c.moments(cid) == [("middle", "low")]  # 7 of 18
    c.sent(cid, people[:18])
    c.conn.execute("UPDATE cycle SET closes_at = %s WHERE id = %s", (kyiv(3, 9, 18), cid))  # «3 days before» is past now
    c.count(kyiv(3, 8, 15))
    assert [m for m, _ in c.moments(cid)] == ["middle"]  # no second word on the same day
    c.conn.execute("UPDATE cycle SET closes_at = %s WHERE id = %s", (CLOSES, cid))
    for day in (9, 10, 11):
        c.count(kyiv(3, day))
    assert c.conn.execute("SELECT range FROM fill_range WHERE cycle_id = %s", (cid,)).fetchone()[0] == "low"
    c.sent(cid, people[:8])
    c.conn.execute("UPDATE cycle SET closes_at = %s WHERE id = %s", (kyiv(3, 30, 18), cid))  # a moved deadline
    c.count(kyiv(3, 16))  # past the day the first count fixed for the second
    assert c.moments(cid) == [("middle", "low"), ("near", "enough")]  # 8 of 18
    c.count(kyiv(3, 26))  # «3 days before» the new deadline: no third count
    c.count(kyiv(3, 29))
    assert len(c.moments(cid)) == 2


@pytest.mark.parametrize("sent, word", [(8, "low"), (9, "enough")])
def test_the_border_is_40_percent_included(c, sent, word):
    people = c.people(20)
    cid = c.running(people)
    c.sent(cid, people[:sent])
    c.count(kyiv(3, 8))
    assert c.moments(cid) == [("middle", word)]


def test_declined_forms_are_left_out_and_few_people_give_no_word(c):
    people = c.people(16)
    cid = c.running(people)
    c.conn.execute("UPDATE participant SET declined = true WHERE cycle_id = %s AND reviewer = ANY(%s)", (cid, people[:4]))
    c.sent(cid, people[4:10])  # 6 of 12, not 6 of 16
    c.count(kyiv(3, 8))
    assert c.moments(cid) == [("middle", "enough")]
    nine = c.running(people[:9])
    c.count(kyiv(3, 8))
    assert c.moments(nine) == [("middle", "few")]


def test_nothing_given_out_fixes_no_base(c):
    cid = c.running([])
    c.count(kyiv(3, 8))
    assert c.moments(cid) == [("middle", "few")]
    assert c.conn.execute("SELECT count(*) FROM fill_base WHERE cycle_id = %s", (cid,)).fetchone()[0] == 0


@pytest.mark.parametrize("sent, told", [(40, True), (41, False)])
def test_a_team_is_told_at_40_percent_and_not_at_41(c, sent, told):
    cid, _ = c.team(5, forms=20)
    c.sent_forms(cid, sent)
    c.count(kyiv(3, 8))
    assert (c.told(cid, kyiv(3, 8)) == [c.m]) is told


def test_a_small_team_or_one_who_holds_most_of_the_forms_gets_no_letter(c):
    small, _ = c.team(4, forms=3)
    c.count(kyiv(3, 8))
    assert c.told(small, kyiv(3, 8)) == []
    c.tag += "b"
    heavy, _ = c.team(5, size=(5, 1, 1, 1, 1))  # 5 of 9: «40 % or less» would say this person has not finished
    c.count(kyiv(3, 8))
    assert c.told(heavy, kyiv(3, 8)) == []


def test_declined_and_not_given_out_forms_do_not_count(c):
    cid, people = c.team(6, forms=1)
    c.conn.execute("UPDATE participant SET declined = true WHERE cycle_id = %s AND reviewer = %s", (cid, people[0]))
    c.sent_forms(cid, 2)  # 2 of 5, not 2 of 6
    c.count(kyiv(3, 8))
    assert c.told(cid, kyiv(3, 8)) == [c.m]
    c.conn.execute("UPDATE fill_moment SET range = NULL WHERE cycle_id = %s", (cid,))
    with c.conn.transaction():
        c.conn.execute("SET LOCAL session_replication_role = replica")
        c.conn.execute("UPDATE participant SET approved = false WHERE cycle_id = %s AND reviewer = %s", (cid, people[1]))
    c.count(kyiv(3, 9))  # four people with a form are a small team
    assert c.told(cid, kyiv(3, 9)) == []


def test_the_letter_about_few_forms_goes_at_both_moments_to_that_manager_without_a_figure(c, dbname):  # noqa: F811
    cid, _ = c.team(5)
    c.conn.execute("UPDATE cycle SET name = 'Review' WHERE id = %s", (cid,))
    assert mail_run(dbname, kyiv(3, 8, 11), n.LOW_PARTICIPATION, cid) == []  # not counted: nothing to say
    c.count(kyiv(3, 8))
    assert mail_run(dbname, kyiv(3, 8, 9, 40), n.LOW_PARTICIPATION, cid) == []  # letters from 10:00
    for hour in (11, 12):
        assert mail_run(dbname, kyiv(3, 8, hour), n.LOW_PARTICIPATION, cid) == [c.m]  # one row
    assert mail_run(dbname, kyiv(3, 9, 11), n.LOW_PARTICIPATION, cid) == [c.m]  # no new one between the counts
    c.count(kyiv(3, 12))  # 3 days before the deadline
    mail_run(dbname, kyiv(3, 12, 11), n.LOW_PARTICIPATION, cid)
    assert c.conn.execute("SELECT slot FROM notify_outbox WHERE cycle_id = %s AND kind = %s ORDER BY 1",
                          (cid, n.LOW_PARTICIPATION)).fetchall() == [("2027-03-08",), ("2027-03-12",)]
    for lang in ("uk", "en"):
        subject, text = n.render(n.LOW_PARTICIPATION, "Review", "https://s/app/", lang=lang)
        assert not re.search(r"\d|%|@", subject + text.replace("https://s/app/", ""))

@pytest.mark.parametrize("open_form", [True, False])
def test_a_manager_gets_one_letter_a_day_with_the_word_about_few_forms_in_it(c, dbname, notifier, open_form):  # noqa: F811
    cid, _ = c.team(5)
    c.conn.execute("UPDATE cycle SET name = 'Review', reminder_middle = true WHERE id = %s", (cid,))
    with c.conn.transaction():  # the manager's own form about b, given out
        c.conn.execute("SET LOCAL session_replication_role = replica")
        c.conn.execute("UPDATE participant SET approved = true, done = %s WHERE cycle_id = %s AND reviewer = %s",
                       (not open_form, cid, c.m))
    c.count(kyiv(3, 8))  # the middle day: the reminder and the word about few forms are both due
    cfg = {"mode": "live", "webhook_url": "u", "link": "https://x.test/app", "allowlist": frozenset(), "secret": None,
           "dev_env": False}
    mail_to_manager = []

    def send(url, payload, **kw):
        if payload["recipient_email"] == c.m:
            mail_to_manager.append(payload)
        return SimpleNamespace(status="sent")

    with web_conn(dbname, "surveys_notify") as conn:
        for hour in (11, 12):
            notify_sender.queue_events(conn, kyiv(3, 8, hour))
            notify_sender.send_pending(conn, kyiv(3, 8, hour), cfg, send)
    [letter] = mail_to_manager
    few = n.render(n.LOW_PARTICIPATION, "Review", "https://x.test/app")[1]
    assert few in letter["text"]
    assert letter["kind"] == (n.DEADLINE_NEAR if open_form else n.LOW_PARTICIPATION)
    assert ("Незаповнених форм у вас залишилося" in letter["text"]) is open_form
    if not open_form:
        assert letter["text"] == few and letter["subject"] == n.render(n.LOW_PARTICIPATION, "Review", "")[0]
    assert c.conn.execute("SELECT DISTINCT status FROM notify_outbox WHERE cycle_id = %s AND recipient = %s",
                          (cid, c.m)).fetchall() == [("sent",)]


def test_no_letter_where_the_setting_is_off(c, dbname):  # noqa: F811
    cid, _ = c.team(5)
    with c.conn.transaction():
        c.conn.execute("SET LOCAL session_replication_role = replica")
        c.conn.execute("UPDATE cycle SET low_letter = false WHERE id = %s", (cid,))
    c.count(kyiv(3, 8))
    assert mail_run(dbname, kyiv(3, 8, 11), n.LOW_PARTICIPATION, cid) == []


def test_the_reminder_after_the_deadline_needs_an_extension(c, dbname):  # noqa: F811
    cid = c.running(c.people(2))
    c.conn.execute("UPDATE cycle SET reminder_after = true WHERE id = %s", (cid,))
    assert mail_run(dbname, kyiv(3, 16, 11), n.DEADLINE_NEAR, cid) == []  # past the deadline: nothing can be sent any more
    c.conn.execute("UPDATE cycle SET extended_from = %s, closes_at = %s WHERE id = %s", (CLOSES, kyiv(3, 31, 18), cid))
    assert mail_run(dbname, kyiv(3, 16, 11), n.DEADLINE_NEAR, cid) == []  # extended long before: only the plan moves
    with c.conn.transaction():  # made on the day of the old deadline
        c.conn.execute("SET LOCAL session_replication_role = replica")
        c.conn.execute("UPDATE cycle SET extended_at = %s WHERE id = %s", (CLOSES, cid))
    assert mail_run(dbname, kyiv(3, 16, 11), n.DEADLINE_NEAR, cid) != []
    assert c.conn.execute("SELECT DISTINCT slot FROM notify_outbox WHERE cycle_id = %s AND kind = 'deadline_near'",
                          (cid,)).fetchall() == [("2027-03-16",)]


def test_only_the_owner_of_the_database_chooses_the_moment(dbname):  # noqa: F811
    for role in ("surveys_web", "surveys_notify"):
        with web_conn(dbname, role) as conn:
            for sql in ("SELECT refresh_fill_counts(now())", "SELECT * FROM fill_base", "UPDATE fill_moment SET range = 'low'"):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    conn.execute(sql)


# ---- the letters about lists
def test_choose_your_colleagues_and_approve_the_list(c, dbname):  # noqa: F811
    cid = c.cycle()  # a draft with the choice open
    now = datetime.now(timezone.utc)
    assert mail_run(dbname, now, n.CHOOSE_PEERS, cid) == [c.a, c.b]
    assert mail_run(dbname, now, n.APPROVE_LIST, cid) == []
    c.peers(cid, c.a, ["p1"])
    c.conn.execute("INSERT INTO peer_list (cycle_id, reviewee, entered_by, entered_role, entered_at) "
                   "VALUES (%s, %s, %s, 'self', now())", (cid, c.a, c.a))
    assert mail_run(dbname, now, n.APPROVE_LIST, cid) == []  # the person may still be choosing
    c.conn.execute("UPDATE peer_list SET entered_at = now() - interval '2 hours' WHERE cycle_id = %s", (cid,))
    assert mail_run(dbname, now, n.APPROVE_LIST, cid) == [c.m]
    assert mail_run(dbname, now + timedelta(days=1), n.APPROVE_LIST, cid) == [c.m]  # nothing new: the same one letter


def test_no_list_letters_while_the_choice_is_closed(c, dbname):  # noqa: F811
    off = c.cycle(peers_open=False)
    old = c.cycle()
    c.conn.execute("DELETE FROM peer_choice_open WHERE cycle_id = %s", (old,))  # opened before the upgrade
    now = datetime.now(timezone.utc)
    assert mail_run(dbname, now, n.CHOOSE_PEERS, off) == mail_run(dbname, now, n.CHOOSE_PEERS, old) == []


# ---- participation by name
def listed(c, cid, who):
    """`who` holds the HR right and is on the HR list of the cycle."""
    key = c.conn.execute("SELECT person_key FROM directory WHERE lower(work_email) = lower(%s)", (who,)).fetchone()[0]
    with c.conn.transaction():
        c.conn.execute("SET LOCAL session_replication_role = replica")
        c.conn.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_hr', %s) "
                       "ON CONFLICT DO NOTHING", (who, key))
        c.conn.execute("INSERT INTO cycle_hr_viewer (cycle_id, person_key, added_by) VALUES (%s, %s, '')", (cid, key))


def closed(c, people):
    cid = c.running(people)
    with c.conn.transaction():
        c.conn.execute("SET LOCAL session_replication_role = replica")
        c.conn.execute(INSERT, (cid, c.a, people[0], "report", True, None))
        c.conn.execute(INSERT, (cid, c.z, people[0], "report", True, None))
        c.conn.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
        c.conn.execute("INSERT INTO report (cycle_id, reviewee, payload) VALUES (%s, %s, %s::jsonb)",
                       (cid, c.b, '{"v": 1, "n": "' + 'A' * 16 + '", "ct": "' + 'A' * 22 + '"}'))
    return cid


def test_participation_by_name_for_the_hr_list_only_after_the_answers_are_gone(c, dbname):  # noqa: F811
    for scope in ("surveys_hr",):
        c.conn.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, %s, %s)",
                       (c.z, scope, f"k-z-{c.tag}"))
    c.conn.execute("INSERT INTO sync_status (sync_type, last_success_at) VALUES ('directory', now()), ('grants', now()) "
                   "ON CONFLICT (sync_type) DO UPDATE SET last_success_at = now()")
    people = c.people(11)
    cid = closed(c, people)
    c.sent(cid, people[:6])
    listed(c, cid, c.z)
    hr, adm = signed(app_on(dbname), c.z), signed(app_on(dbname), c.hr)
    url = f"/app/admin/progress/{cid}/participation"
    c.conn.execute("INSERT INTO submission (cycle_id, id, target_commit, ciphertext) VALUES (%s, gen_random_uuid(), %s, %s)",
                   (cid, b"t" * 32, b"c" * 60))
    assert hr.get(url).status_code == 404  # the answers are still there; a refusal looks like an unknown cycle
    c.conn.execute("DELETE FROM submission WHERE cycle_id = %s", (cid,))
    assert hr.get(url).status_code == 404  # no submission row, but nothing says the answers were destroyed
    c.conn.execute("INSERT INTO published_counts (cycle_id, destroyed) VALUES (%s, 1) "
                   "ON CONFLICT (cycle_id) DO UPDATE SET destroyed = 1", (cid,))  # the record of the aggregation
    assert adm.get(url).status_code == 404  # the admin is not on the list
    assert "participation" not in adm.get(f"/app/admin/progress/{cid}").text
    assert "participation" in hr.get(f"/app/admin/progress/{cid}").text
    page = hr.get(url)
    assert page.status_code == 200, page.text[:300]
    with web_conn(dbname) as web:
        rows = web.execute("SELECT name, state FROM participation_list(%s, %s)", (c.z, cid)).fetchall()
        states = {r["name"]: r["state"] for r in rows}
        assert web.execute("SELECT * FROM participation_list(%s, %s)", (c.hr, cid)).fetchall() == []
    assert states["R0"] == "not_all" or states["R0"] == "all"  # three forms about others: shown
    assert {states[f"R{i}"] for i in range(1, 11)} == {"hidden"}  # one form about somebody else
    assert c.conn.execute("SELECT count(*) FROM cycle_audit WHERE cycle_id = %s AND action = 'participation_list'",
                          (cid,)).fetchone()[0] == 2  # the page and the direct call, not the refused ones


def test_no_participation_list_under_ten_people_or_before_the_close(c, dbname):  # noqa: F811
    small = closed(c, c.people(9))
    running = c.running([])
    for cid in (small, running):
        listed(c, cid, c.z)
    c.conn.execute("INSERT INTO published_counts (cycle_id, destroyed) VALUES (%s, 1) "
                   "ON CONFLICT (cycle_id) DO UPDATE SET destroyed = 1", (small,))  # refused for its size alone
    with web_conn(dbname) as web:
        for cid in (small, running):
            assert web.execute("SELECT * FROM participation_list(%s, %s)", (c.z, cid)).fetchall() == []
        assert web.execute("SELECT participation_access(%s, %s) AS a", (c.z, running)).fetchone()["a"] == "no"


# ---- the 1-2-1 after publication
def test_the_one_to_one_starts_with_the_publication_and_hr_sees_two_statuses(env, monkeypatch):  # noqa: F811
    cid = built(env, new_rules=True)
    assert env.db.execute("SELECT owner_rules FROM cycle WHERE id = %s", (cid,)).fetchone()["owner_rules"]
    people = browsers(app_of(env), "hr", "mgr", "ann")
    hr, mgr = people["hr"], people["mgr"]
    run, now = mailer(env, monkeypatch), datetime.now(timezone.utc)
    path, url = f"/app/reports/{cid}/{mail('ann')}/meeting-link", f"/app/reports/{cid}/{mail('ann')}"
    bulk(hr, cid, mail("ann"))
    assert run(now)[0] == [] and post(mgr, path, link=LINK).status_code == 403  # checked is not published
    assert 'id="one-to-one"' not in hr.get(url).text + mgr.get("/app/team").text
    release(hr, cid, mail("ann"))
    got, sent = run(now)
    assert (n.ONE_TO_ONE, mail("mgr")) in got
    assert "HR бачить посилання" in next(p for p in sent if p["kind"] == n.ONE_TO_ONE)["text"]
    assert post(mgr, path, link="http://notes.example.test/a").status_code == 400
    assert post(mgr, path, link=LINK).status_code == 303
    assert LINK not in hr.get(url).text
    assert f'href="{LINK}"' in hr.get(f"/app/results?tab=rel&cycle={cid}").text  # 0.1.24 (FUP-2): the list has the link
    assert 'id="one-to-one"' not in hr.get(url).text  # the statuses are on the list, not the report page
    assert LINK in mgr.get(url).text


@pytest.mark.parametrize("new_rules", [False, True])
def test_the_manager_writes_recommendations_at_the_mark_in_older_cycles_only(env, new_rules):  # noqa: F811
    """With the rules of 0190 a manager reads nothing before the report is opened, so there is no step for them."""
    cid = built(env, new_rules=new_rules)
    people = browsers(app_of(env), "hr", "mgr")
    hr, mgr = people["hr"], people["mgr"]
    typed = {"tip_key": [GENERAL], "tip_text": ["Own words"], "tip_version": "0"}
    path = f"/app/reports/{cid}/{mail('ann')}/recommendations"
    assert post(mgr, path, **typed).status_code == 403  # HR has not checked yet
    bulk(hr, cid, mail("ann"))
    assert post(mgr, path, **typed).status_code == (403 if new_rules else 303)
    release(hr, cid, mail("ann"))
    assert post(mgr, path, **{**typed, "tip_version": "1"}).status_code == 403


def test_a_named_recipient_is_told_and_gets_no_meeting(env, monkeypatch):  # noqa: F811
    cid = built(env, new_rules=True)
    env.db.execute("ALTER TABLE report_recipient DROP CONSTRAINT IF EXISTS report_recipient_role_check")  # 'named' is new
    hr = browsers(app_of(env), "hr")["hr"]
    bulk(hr, cid, mail("ann"))
    release(hr, cid, mail("ann"))
    # written after the publication: the trigger of 0120 would read the row as a second manager until the access rules replace it
    env.db.execute("INSERT INTO report_recipient (cycle_id, reviewee, role, person_key) VALUES (%s, %s, 'named', 'k-boss')",
                   (cid, mail("ann")))
    sent = mailer(env, monkeypatch)(datetime.now(timezone.utc))[1]
    assert [p["recipient_email"] for p in sent if p["kind"] == n.REPORT_RECEIVED] == [mail("boss")]
    assert mail("boss") not in [p["recipient_email"] for p in sent if p["kind"] == n.ONE_TO_ONE]


def test_a_new_link_is_https_and_on_an_allowed_host():
    hosts = parse_hosts(" HR.example.test, docs.example.test ")
    assert clean_link("https://hr.example.test/1", True, hosts) and clean_link("https://docs.example.test", True, ())
    for bad in ("http://hr.example.test/1", "https://x.hr.example.test/1", "https://hr.example.test.evil.test/"):
        assert clean_link(bad, True, hosts) is None, bad


def test_a_second_manager_who_receives_the_report_is_told_and_has_no_meeting(env, monkeypatch):  # noqa: F811
    cid = built(env, new_rules=True)
    hr = browsers(app_of(env), "hr")["hr"]
    env.db.execute("INSERT INTO report_recipient (cycle_id, reviewee, role, person_key) VALUES (%s, %s, 'manager2', 'k-boss')",
                   (cid, mail("ann")))
    bulk(hr, cid, mail("ann"))
    release(hr, cid, mail("ann"))
    sent = mailer(env, monkeypatch)(datetime.now(timezone.utc))[1]
    assert [p["recipient_email"] for p in sent if p["kind"] == n.REPORT_RECEIVED] == [mail("boss")]
    assert mail("boss") not in [p["recipient_email"] for p in sent if p["kind"] == n.ONE_TO_ONE]
    assert 'id="one-to-one"' not in browsers(app_of(env), "boss")["boss"].get("/app/team").text


def test_two_openings_on_one_day_are_both_told_to_a_named_recipient(env, monkeypatch):  # noqa: F811
    cid = built(env, new_rules=True)
    env.db.execute("ALTER TABLE report_recipient DROP CONSTRAINT IF EXISTS report_recipient_role_check")
    hr = browsers(app_of(env), "hr")["hr"]
    run, got = mailer(env, monkeypatch), []
    for who in ("ann", "bob"):
        time.sleep(1.1)  # two openings by hand are never within one second, which is what the letter's slot keeps
        bulk(hr, cid, mail(who))
        release(hr, cid, mail(who))
        env.db.execute("INSERT INTO report_recipient (cycle_id, reviewee, role, person_key) VALUES (%s, %s, 'named', 'k-eve')",
                       (cid, mail(who)))
        got += [p["recipient_email"] for p in run(datetime.now(timezone.utc))[1] if p["kind"] == n.REPORT_RECEIVED]
    assert got == [mail("eve"), mail("eve")]
