"""The reminder plan of a cycle and the one letter a day (0140), the self review without "cannot rate" (0141), the only
person of a group, the final screen. The database tests need VEILBACK_TEST_PG_ADMIN_URL; nothing is ever sent."""
import re
import threading
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import psycopg
import pytest

from veilback.core import notify
from veilback.jobs import notify_sender
from veilback.web import repo_copy, repo_cycles, repo_manage, repo_progress
from veilback.web.screens import answer_form, cycle_setup, system
from veilback.web.screens.shell import templates
from older_cycle import older_rules
from test_surveys_add_people import mails, notifier, pg, queue, seed  # noqa: F401  (seeds and the fake notifier)
from test_pulse_migrations import admin, dbname, wave  # noqa: F401  (fixtures)
from test_surveys_guards import web_conn
from older_cycle import older_rules

CFG = {"mode": "live", "webhook_url": "u", "link": "https://x.test/app", "allowlist": frozenset(), "secret": None,
       "dev_env": False}


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


def plan(admin, cid, start, closes, days="{3,0}", middle=True, after=True, admins=False):  # noqa: F811
    admin.execute("UPDATE cycle SET launched_at = %s, closes_at = %s, reminder_days = %s, reminder_middle = %s, "
                  "reminder_after = %s, reminder_admins = %s WHERE id = %s", (start, closes, days, middle, after, admins, cid))


def slots(admin, cid, kind="deadline_near"):  # noqa: F811
    return [r[0] for r in admin.execute("SELECT DISTINCT slot FROM notify_outbox WHERE cycle_id = %s AND kind = %s "
                                        "ORDER BY 1", (cid, kind)).fetchall()]


def days_of(dbname, first, count, hour=9):
    for i in range(count):
        queue(dbname, first + timedelta(days=i, hours=hour - first.hour))


@pytest.fixture(autouse=True)
def _older(request):
    """These tests hold the plan, the letters and the daily range of cycles launched before the new rules (0190)."""
    if "admin" not in request.fixturenames:
        yield
        return
    with older_rules(request.getfixturevalue("admin")):
        yield


@pytest.fixture(autouse=True)
def _alone(request):
    """Cycles of the earlier tests of this module do not take part in the next one."""
    yield
    if "admin" in request.fixturenames:
        conn = request.getfixturevalue("admin")
        conn.execute("UPDATE cycle SET status = 'closed' WHERE status = 'launched'")
        for table in ("notify_outbox", "reminder_letter", "notify_request", "directory_grant"):
            conn.execute(f"DELETE FROM {table}")


# --- pure
def test_the_middle_and_the_day_after():
    assert notify.middle_slot(utc(2027, 3, 1), utc(2027, 3, 11, 16)) == "2027-03-05"  # Sat 6th -> Friday
    assert notify.middle_slot(utc(2027, 3, 1), utc(2027, 3, 2, 16)) is None  # no day between
    assert notify.middle_slot(utc(2027, 3, 5), utc(2027, 3, 8, 16)) is None  # Sat -> the Friday of the start
    assert notify.after_slot(utc(2027, 3, 10, 16)) == "2027-03-11"
    assert notify.after_slot(utc(2027, 3, 12, 16)) == "2027-03-15"  # Friday -> Monday, not back to the deadline day
    assert notify.reminder_slots(utc(2027, 3, 10, 16), (3, 0), utc(2027, 3, 10, 6)) == []  # not on the day it started
    assert notify.reminder_slots(utc(2027, 3, 10, 16), (3, 0), utc(2027, 3, 1)) == ["2027-03-05", "2027-03-10"]


def test_the_plan_is_read_only_when_the_page_sent_the_box():
    class Form(dict):
        def getlist(self, key):
            return []

    assert cycle_setup.parse_form(Form(reminder_middle="1"))["reminder_plan"] is None
    assert cycle_setup.parse_form(Form(reminder_days="3", reminder_after="1"))["reminder_plan"] == {
        "reminder_middle": False, "reminder_after": True, "reminder_admins": False}


@pytest.mark.parametrize("lang", ["uk", "en"])
def test_one_letter_lists_the_cycles_and_the_admin_part_has_no_number(lang):
    own = [{"kind": "deadline_near", "name": "A\nx", "open_forms": 2, "deadline": utc(2027, 3, 10, 16), "passed": False},
           {"kind": "deadline_near", "name": "B", "open_forms": 1, "deadline": None, "passed": True}]
    admin_part = [{"name": "C", "range": r, "deadline": None} for r in ("few", "less", "half")]
    subject, text = notify.render_letter(own, admin_part, "LINK", "PROGRESS", lang)
    assert "\n" not in subject and "A x" in text and "10.03.2027 18:00" in text and "LINK" in text and "PROGRESS" in text
    assert "{" not in subject + text
    alone = notify.render_letter([], admin_part, "LINK", "PROGRESS", lang)[1]
    assert not re.search(r"\d", alone) and "LINK" not in alone
    single = notify.render_letter(own[:1], [], "LINK", "PROGRESS", lang)
    assert single == notify.render("deadline_near", "A x", "LINK", lang=lang, open_forms=2, deadline=utc(2027, 3, 10, 16))


# --- the plan in the database
@pg
def test_a_new_draft_has_the_new_plan_and_an_old_one_keeps_its_own(admin, dbname):  # noqa: F811
    old, _ = seed(admin, launch=False)
    names = ("reminder_days", "reminder_middle", "reminder_after", "reminder_admins")
    with web_conn(dbname) as web:
        of = lambda cid: tuple(repo_cycles.get_cycle(web, cid)[k] for k in names)
        new = repo_cycles.create_draft(web, "TEST new")
        assert of(new) == ([3, 0], True, True, True)
        assert of(old) == ([2, 1], False, False, False)
        assert repo_cycles.save_draft(web, new, "TEST new", "summary", False, None, [("A?", False)], reminder_days=(5,), reminder_plan={
            "reminder_middle": False, "reminder_after": True, "reminder_admins": False})
        assert repo_cycles.save_draft(web, new, "TEST new", "summary", False, None, [("A?", False)])  # no box: kept
        assert of(new) == ([5], False, True, False)
        assert of(repo_copy.copy_cycle(web, new, "TEST copy", "none", "hr@x.test", 6, False)["id"]) == ([5], False, True, False)


@pg
def test_the_default_plan_day_by_day_and_an_old_cycle_beside_it(admin, dbname):  # noqa: F811
    cid, _ = seed(admin)
    old, _ = seed(admin)
    start, closes = utc(2027, 3, 1, 8), utc(2027, 3, 17, 16)  # Monday .. Wednesday
    plan(admin, cid, start, closes)
    plan(admin, old, start, closes, "{2,1}", False, False)
    days_of(dbname, start, 25)
    assert slots(admin, cid) == ["2027-03-09", "2027-03-12", "2027-03-17", "2027-03-18"]  # T-3 is a Sunday
    assert slots(admin, old) == ["2027-03-15", "2027-03-16"]
    assert slots(admin, cid, "reminder_admin") == []


@pg
def test_the_day_after_goes_only_while_the_cycle_is_open_and_says_the_deadline_has_passed(admin, dbname, notifier):  # noqa: F811
    with older_rules(admin):  # no colleagues and no approved list: a new cycle would hold both forms
        cid, who = seed(admin, peers=0)
    admin.execute("UPDATE participant SET done = true WHERE cycle_id = %s AND reviewer = %s", (cid, who["m"]))
    plan(admin, cid, utc(2027, 3, 1), utc(2027, 3, 12, 16))
    queue(dbname, utc(2027, 3, 13, 9))
    assert slots(admin, cid) == []  # Saturday
    queue(dbname, utc(2027, 3, 15, 9))
    [(to, _, text)] = mails(dbname, admin, cid, utc(2027, 3, 15, 9))
    assert to == who["a"] and "Дедлайн минув" in text and "12.03.2027" not in text
    closed, _ = seed(admin)
    plan(admin, closed, utc(2027, 3, 1), utc(2027, 3, 12, 16))
    admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (closed,))
    queue(dbname, utc(2027, 3, 15, 9, 30))
    assert slots(admin, closed) == []


@pg
def test_a_moved_deadline_moves_what_is_still_ahead_and_the_middle_comes_once(admin, dbname):  # noqa: F811
    cid, _ = seed(admin)
    plan(admin, cid, utc(2027, 3, 1), utc(2027, 3, 11, 16))
    days_of(dbname, utc(2027, 3, 2), 5)
    assert slots(admin, cid) == ["2027-03-05"]
    admin.execute("UPDATE cycle SET closes_at = %s WHERE id = %s", (utc(2027, 3, 24, 16), cid))  # new middle: the 12th
    days_of(dbname, utc(2027, 3, 8), 20)
    assert slots(admin, cid) == ["2027-03-05", "2027-03-19", "2027-03-24", "2027-03-25"]


# --- one letter a day
def two_cycles(admin):  # noqa: F811
    """The person `a` of one cycle has forms in both; both are due on the same day."""
    one, who = seed(admin, peers=0)
    two, _ = seed(admin, peers=0)
    admin.execute("DELETE FROM participant WHERE cycle_id = %s", (one,))
    admin.execute("DELETE FROM participant WHERE cycle_id = %s", (two,))
    for cid in (one, two):
        with admin.transaction():  # the list of a launched cycle is frozen
            admin.execute("SET LOCAL session_replication_role = replica")
            admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, 'self', true)",
                          (cid, who["a"], who["a"]))
        plan(admin, cid, utc(2027, 3, 1), utc(2027, 3, 10, 16))
    admin.execute("UPDATE cycle SET name = 'TEST two' WHERE id = %s", (two,))
    return one, two, who["a"]


@pg
def test_two_cycles_make_one_letter_that_names_both(admin, dbname, notifier):  # noqa: F811
    one, two, person = two_cycles(admin)
    now = utc(2027, 3, 10, 9)
    queue(dbname, now)
    [(to, _, text)] = mails(dbname, admin, one, now)
    assert to == person and text.count("ваших незаповнених форм: 1") == 2 and "«TEST two»" in text and "«TEST c»" in text
    assert admin.execute("SELECT count(*) FROM notify_outbox WHERE status = 'sent'").fetchone()[0] == 2
    # something more on the same day: no second letter
    admin.execute("UPDATE notify_outbox SET status = 'pending' WHERE cycle_id = %s", (two,))
    assert mails(dbname, admin, one, now + timedelta(hours=3)) == []
    with web_conn(dbname, "surveys_notify") as conn:
        notify_sender.tidy(conn, now + timedelta(days=1))
    assert admin.execute("SELECT count(*) FROM reminder_letter").fetchone()[0] == 0
    assert admin.execute("SELECT status FROM notify_outbox WHERE cycle_id = %s", (two,)).fetchone()[0] == "expired"


@pg
def test_a_finished_cycle_is_left_out_and_nobody_with_nothing_open_is_written_to(admin, dbname, notifier):  # noqa: F811
    one, two, person = two_cycles(admin)
    now = utc(2027, 3, 10, 9)
    queue(dbname, now)
    admin.execute("UPDATE participant SET done = true WHERE cycle_id = %s", (two,))
    [(_, _, text)] = mails(dbname, admin, one, now)
    assert "TEST two" not in text
    admin.execute("DELETE FROM reminder_letter")
    admin.execute("UPDATE notify_outbox SET status = 'pending'")
    admin.execute("UPDATE participant SET done = true WHERE cycle_id = %s", (one,))
    assert mails(dbname, admin, one, now) == []
    assert admin.execute("SELECT (SELECT count(*) FROM notify_outbox) + (SELECT count(*) FROM reminder_letter)").fetchone()[0] == 0


@pg
def test_two_jobs_at_the_same_moment_send_one_letter(admin, dbname, notifier):  # noqa: F811
    two_cycles(admin)
    now = utc(2027, 3, 10, 9)
    sent, inside, leave = [], threading.Event(), threading.Event()

    def slow(url, payload, **kw):
        sent.append(payload)
        inside.set()
        assert leave.wait(20)
        return SimpleNamespace(status="sent")

    def run(send):
        with web_conn(dbname, "surveys_notify") as conn:
            notify_sender.queue_events(conn, now)
            notify_sender.send_pending(conn, now, CFG, send)

    first = threading.Thread(target=run, args=(slow,))
    first.start()
    try:
        assert inside.wait(20)
        run(lambda url, payload, **kw: sent.append(payload) or SimpleNamespace(status="sent"))  # while the first is sending
    finally:
        leave.set()
        first.join(20)
    assert len(sent) == 1
    # the rule is the table's own, not only the job's
    with web_conn(dbname, "surveys_notify") as conn, pytest.raises(psycopg.errors.UniqueViolation):
        conn.execute("INSERT INTO reminder_letter SELECT * FROM reminder_letter")


@pg
def test_a_failed_letter_is_tried_again_the_same_day(admin, dbname, notifier):  # noqa: F811
    one, _, person = two_cycles(admin)
    now = utc(2027, 3, 10, 9)
    queue(dbname, now)

    def down(url, payload, **kw):
        raise OSError("down")

    with web_conn(dbname, "surveys_notify") as conn:
        notify_sender.send_pending(conn, now, CFG, down)
    assert [to for to, _, _ in mails(dbname, admin, one, now)] == [person]


# --- the admins' letter
def big_cycle(admin, people=12):  # noqa: F811
    cid, who = seed(admin, peers=0)
    with admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("DELETE FROM participant WHERE cycle_id = %s", (cid,))
        for i in range(people):
            admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, 'peer', true)",
                          (cid, who["a"], f"r{i}-{cid}@x.test"))
    plan(admin, cid, utc(2027, 3, 1), utc(2027, 3, 10, 16), admins=True)
    admin.execute("INSERT INTO directory_grant (email, scope, person_key) SELECT work_email, 'surveys_admin', person_key "
                  "FROM directory WHERE work_email = %s", (who["d"],))
    admin.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_admin', 'k-somebody-else')", (who["c"],))
    return cid, who


def count_now(admin):  # noqa: F811
    """The daily count of 0180, as if a new day had come; the cycles of these tests start in the future."""
    admin.execute("UPDATE fill_range SET day = day - 1")
    admin.execute("UPDATE cycle SET launched_at = launched_at - interval '10 years' WHERE status = 'launched'")
    admin.execute("SELECT refresh_fill_ranges()")
    admin.execute("UPDATE cycle SET launched_at = launched_at + interval '10 years' WHERE status = 'launched'")


def finish(admin, cid, n):  # noqa: F811
    admin.execute("UPDATE participant SET done = false WHERE cycle_id = %s", (cid,))
    admin.execute("UPDATE participant SET done = true WHERE cycle_id = %s AND reviewer IN "
                  "(SELECT reviewer FROM participant WHERE cycle_id = %s ORDER BY reviewer LIMIT %s)", (cid, cid, n))
    count_now(admin)


@pg
def test_the_admin_letter_says_only_a_range_whatever_the_state(admin, dbname, notifier):  # noqa: F811
    cid, who = big_cycle(admin)
    now = utc(2027, 3, 10, 9)
    texts = {}
    for done in range(13):
        finish(admin, cid, done)
        admin.execute("DELETE FROM notify_outbox")
        admin.execute("DELETE FROM reminder_letter")
        queue(dbname, now)
        got = [(to, kind, text) for to, kind, text in mails(dbname, admin, cid, now) if to == who["d"]]
        assert [(to, kind) for to, kind, _ in got] == [(who["d"], "reminder_admin")], done  # a letter when all are done too
        texts[done] = got[0][2]
        assert "@" not in texts[done] and "admin/progress" in texts[done]
    # none and one read the same, eleven and all twelve read the same: no letter names everybody
    assert len(set(texts.values())) == 2
    assert {texts[i] for i in range(6)} == {texts[0]} and {texts[i] for i in range(6, 13)} == {texts[12]}
    assert admin.execute("SELECT count(*) FROM cycle_audit WHERE cycle_id = %s AND action = 'notify'", (cid,)).fetchone()[0] == 0
    with web_conn(dbname) as web:
        assert system.outbox_counts(web) == {"pending": 0, "failed": 0}


@pg
@pytest.mark.parametrize("total", [10, 101, 200])
def test_the_border_of_the_range_is_the_one_of_the_progress_page(admin, dbname, total):  # noqa: F811
    cid, _ = big_cycle(admin, total)
    for done in (total // 2 - 1, total // 2, total // 2 + 1):
        finish(admin, cid, done)
        with web_conn(dbname) as web:
            page = repo_progress.fill_range(web, cid)["range"]
        got = admin.execute("SELECT reminder_fill_range(%s)", (cid,)).fetchone()[0]
        assert page == got == ("half" if 200 * done >= 99 * total else "less"), (done, total)


@pg
def test_a_small_cycle_has_no_range_and_an_admin_with_own_forms_gets_one_letter(admin, dbname, notifier):  # noqa: F811
    cid, who = big_cycle(admin, 9)
    now = utc(2027, 3, 10, 9)
    with admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("UPDATE participant SET reviewer = %s WHERE cycle_id = %s AND reviewer LIKE 'r0-%%'", (who["d"], cid))
    seen = set()
    for done in (0, 4, 8):
        finish(admin, cid, 0)
        admin.execute("UPDATE participant SET done = true WHERE cycle_id = %s AND reviewer IN (SELECT reviewer FROM participant "
                      "WHERE cycle_id = %s AND reviewer <> %s LIMIT %s)", (cid, cid, who["d"], done))
        count_now(admin)
        admin.execute("DELETE FROM notify_outbox")
        admin.execute("DELETE FROM reminder_letter")
        queue(dbname, now)
        [text] = [t for to, _, t in mails(dbname, admin, cid, now) if to == who["d"]]
        assert "замало" in text and "Незаповнених форм у вас залишилося: 1." in text
        seen.add(text)
    assert len(seen) == 1


@pg
def test_no_admin_letter_without_the_right_or_for_an_older_cycle_or_a_wave(admin, dbname, notifier):  # noqa: F811
    cid, who = big_cycle(admin)
    now = utc(2027, 3, 10, 9)
    queue(dbname, now)
    assert [r[0] for r in admin.execute("SELECT recipient FROM notify_outbox WHERE kind = 'reminder_admin'")] == [who["d"]]
    admin.execute("DELETE FROM directory_grant")  # taken away between queue and send
    assert who["d"] not in [to for to, _, _ in mails(dbname, admin, cid, now)]
    old, _ = big_cycle(admin)
    admin.execute("UPDATE cycle SET reminder_admins = false WHERE id = %s", (old,))
    pulse = wave(admin, status="launched")
    plan(admin, pulse, utc(2027, 3, 1), utc(2027, 3, 10, 16), admins=True)
    queue(dbname, now)
    assert slots(admin, old, "reminder_admin") == slots(admin, pulse, "reminder_admin") == []


@pg
def test_other_roles_read_neither_the_letters_nor_the_range(admin, dbname):  # noqa: F811
    for role in ("surveys_web", "surveys_aggregate", "surveys_retention"):
        with web_conn(dbname, role) as conn:
            for sql in ("SELECT * FROM reminder_letter", f"SELECT reminder_fill_range('{uuid.uuid4()}')",
                        "SELECT * FROM cycle_admin_recipients()", "SELECT * FROM reminder_middle_done"):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    conn.execute(sql)


# --- the form
@pg
def test_cannot_rate_leaves_the_self_review_of_cycles_launched_from_now_on(admin, dbname):  # noqa: F811
    draft, _ = seed(admin, launch=False)
    flag = lambda cid: admin.execute("SELECT self_cannot_rate FROM cycle WHERE id = %s", (cid,)).fetchone()[0]
    assert flag(draft) is True
    admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (draft,))
    assert flag(draft) is False
    admin.execute("UPDATE cycle SET self_cannot_rate = true WHERE id = %s", (draft,))
    assert flag(draft) is False  # fixed after the launch
    assert flag(wave(admin, status="launched")) is True


def questions(**ctx):
    return templates.get_template("answer_form/_questions.html").render(
        questions=[{"question_id": "q1", "text": "T", "has_comment": False}], scale=answer_form.SCALE, review={"free_text": False}, **ctx)


def test_only_a_form_that_says_so_hides_the_option():
    assert "Не можу оцінити" in questions() and "Не можу оцінити" in questions(must_choose=False)
    hidden = questions(must_choose=True)
    assert "Не можу оцінити" not in hidden and hidden.count('type="radio"') == 5


@pg
def test_the_group_size_and_who_reads_that_the_group_will_be_missing(admin, dbname):  # noqa: F811
    def note(cid, reviewee, reviewer, role):
        with web_conn(dbname) as web:
            review = answer_form.get_review(web, reviewer, cid, reviewee, role)
        return "af-small-group" in templates.get_template("answer_form/_small_group.html").render(
            review=review, k_min=3, closed=False)

    one, who = seed(admin, peers=1)
    assert note(one, who["a"], who["p0"], "peer")
    assert not note(one, who["a"], who["m"], "manager") and not note(one, who["a"], who["a"], "self")
    two, who2 = seed(admin, peers=2)
    assert note(two, who2["a"], who2["p0"], "peer")  # under three the score never appears, so two are told too
    lone, who3 = seed(admin, peers=0, launch=False)
    admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, 'report', true)",
                  (lone, who3["a"], who3["b"]))
    admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, 'peer', false)",
                  (lone, who3["a"], who3["c"]))
    with older_rules(admin):  # a new cycle would hold the report's form until the list is approved
        admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (lone,))
    assert note(lone, who3["a"], who3["b"], "report")


@pg
def test_the_final_screen_names_who_launched_to_a_participant_only(admin, dbname):  # noqa: F811
    cid, who = seed(admin)
    admin.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, 'launch', %s, 'x')", (cid, who["d"]))
    with web_conn(dbname) as web:
        name = admin.execute("SELECT display_name FROM directory WHERE work_email = %s", (who["d"],)).fetchone()[0]
        assert answer_form.launcher(web, who["p0"], cid) == name
        assert answer_form.launcher(web, who["c"], cid) is None  # not in the cycle
        assert answer_form.launcher(web, who["p0"], uuid.uuid4()) is None
        admin.execute("DELETE FROM directory WHERE work_email = %s", (who["d"],))
        assert answer_form.launcher(web, who["p0"], cid) is None  # never a bare address


@pg
def test_the_web_role_still_cannot_delete_a_cycle(admin, dbname):  # noqa: F811
    cid, _ = seed(admin)
    with web_conn(dbname) as web:
        assert repo_manage.delete_finished(web, cid, "adm", "TEST c") == "not_finished"
