"""Reminder schedule of a cycle (0092) and the «your report is available» mail, publication to outbox to payload. The
database rows need VEILBACK_TEST_PG_ADMIN_URL (skipped without it). Nothing is ever sent: `send` is a list."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from veilback.core import notify
from veilback.jobs import notify_sender
from veilback.web import repo_calibrate, repo_copy, repo_cycles
from veilback.web.screens import cycle_setup
from sealed import sealed
from test_surveys_add_people import mails, notifier, pg, queue, seed  # noqa: F401  (seeds and the fake notifier)
from test_pulse_migrations import admin, dbname  # noqa: F401  (fixtures)
from test_surveys_guards import web_conn


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


def test_the_schedule_text_is_parsed_and_junk_is_refused():
    assert notify.parse_reminder_days("") == (3, 0)  # the default of a new cycle (0140)
    assert notify.parse_reminder_days(" 0, 3;1 3 ") == (3, 1, 0)
    for bad in ("a", "-1", "31", "1.5", "1,2,3,4,5,6,7", "²", "9" * 5000):
        assert notify.parse_reminder_days(bad) is None, bad[:10]


def test_slots_follow_the_cycle_schedule_and_include_the_deadline_day():
    wed = utc(2026, 12, 23, 15, 0)
    assert notify.reminder_slots(wed, (3, 1, 0)) == ["2026-12-18", "2026-12-22", "2026-12-23"]  # T-3 is a Sunday
    assert notify.reminder_slots(wed) == ["2026-12-21", "2026-12-22"]


def test_the_draft_form_refuses_a_bad_schedule():
    class Form(dict):
        def getlist(self, key):
            return []

    assert cycle_setup.parse_form(Form())["reminder_days"] is None  # no box: the stored days stay
    assert cycle_setup.parse_form(Form(reminder_days="3, 1, 0"))["reminder_days"] == (3, 1, 0)
    values = cycle_setup.parse_form(Form(name="x", reminder_days="soon"))
    assert any(step == "s" and "30" in message for _, step, message in cycle_setup.problems(values))


def test_the_reminder_names_the_deadline_in_kyiv_time_and_other_mails_do_not():
    closes = utc(2026, 12, 23, 21, 59)
    assert "Дедлайн: 23.12.2026 23:59 (за Києвом)." in notify.render(notify.DEADLINE_NEAR, "c", "l", deadline=closes)[1]
    assert "Deadline: 23.12.2026 23:59 (Kyiv time)." in notify.render(
        notify.REMINDER_MANUAL, "c", "l", lang="en", deadline=closes)[1]
    assert "2026" not in notify.render(notify.REPORT_RELEASED, "c", "l", deadline=closes)[1]


@pg
def test_the_schedule_is_saved_and_copied(admin, dbname):  # noqa: F811
    cid, _ = seed(admin, launch=False)
    with web_conn(dbname) as web:
        assert repo_cycles.get_cycle(web, cid)["reminder_days"] == [2, 1]
        assert repo_cycles.save_draft(web, cid, "TEST r", "summary", False, None, [("A?", False)], reminder_days=(3, 1, 0))
        assert repo_cycles.save_draft(web, cid, "TEST r", "summary", False, None, [("A?", False)])  # no box: kept
        assert repo_cycles.get_cycle(web, cid)["reminder_days"] == [3, 1, 0]
        copy = repo_copy.copy_cycle(web, cid, "TEST r2", "none", "hr@x.test", 6, False)
        assert repo_cycles.get_cycle(web, copy["id"])["reminder_days"] == [3, 1, 0]


@pg
def test_reminders_go_on_the_cycles_days_with_the_deadline_read_at_send_time(admin, dbname, notifier):  # noqa: F811
    cid, who = seed(admin)
    admin.execute("UPDATE participant SET done = true WHERE cycle_id = %s AND reviewer <> %s", (cid, who["p0"]))
    closes = utc(2027, 3, 10, 16, 0)  # Wednesday 18:00 Kyiv
    admin.execute("UPDATE cycle SET closes_at = %s, launched_at = %s, reminder_days = '{5,0}' WHERE id = %s",
                  (closes, utc(2027, 2, 1), cid))
    rows = lambda: admin.execute("SELECT count(*) FROM notify_outbox WHERE cycle_id = %s", (cid,)).fetchone()[0]
    queue(dbname, utc(2027, 3, 9, 9, 0))  # T-1 is not in this schedule
    assert rows() == 0
    queue(dbname, utc(2027, 3, 5, 9, 0))  # Friday, T-5
    assert rows() == 1
    admin.execute("UPDATE cycle SET closes_at = %s WHERE id = %s", (utc(2027, 3, 12, 16, 0), cid))  # moved after queuing
    [(to, kind, text)] = mails(dbname, admin, cid, utc(2027, 3, 5, 9, 5))
    assert (to, kind) == (who["p0"], "deadline_near")
    assert "12.03.2027 18:00" in text and "https://x.test/app/#my-forms" in text and who["a"] not in text
    queue(dbname, utc(2027, 3, 12, 9, 0))  # the new deadline day itself
    [(_, _, text)] = mails(dbname, admin, cid, utc(2027, 3, 12, 9, 5))
    assert "12.03.2027 18:00" in text


@pg
def test_a_deadline_reminder_still_waiting_after_the_deadline_is_dropped(admin, dbname, notifier):  # noqa: F811
    cid, _ = seed(admin)
    admin.execute("UPDATE cycle SET closes_at = %s, launched_at = %s, reminder_days = '{0}' WHERE id = %s",
                  (utc(2027, 3, 10, 10, 0), utc(2027, 2, 1), cid))
    queue(dbname, utc(2027, 3, 10, 9, 0))
    assert mails(dbname, admin, cid, utc(2027, 3, 10, 10, 30)) == []
    assert admin.execute("SELECT count(*) FROM notify_outbox WHERE cycle_id = %s", (cid,)).fetchone()[0] == 0


def publish(admin, web, cid, people):  # noqa: F811
    """A closed, aggregated cycle with one report per person (the launch and aggregate steps skipped)."""
    with admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("UPDATE cycle SET status = 'closed', launched_at = now() - interval '10 days' WHERE id = %s", (cid,))
        for email in people:
            admin.execute("INSERT INTO report (cycle_id, reviewee, payload) VALUES (%s, %s, %s)",
                          (cid, email, sealed(admin, cid, email, {})))


def report_mails(dbname, admin, cid):  # noqa: F811
    now = datetime.now(timezone.utc)
    queue(dbname, now)
    return [(to, text) for to, kind, text in mails(dbname, admin, cid, now) if kind == "report_released"]


@pg
def test_the_report_mail_goes_once_to_the_person_when_published_and_never_to_a_leaver(admin, dbname, notifier):  # noqa: F811
    cid, who = seed(admin, launch=False)
    with web_conn(dbname) as web:
        publish(admin, web, cid, [who["a"], who["b"], who["c"], who["d"]])
        admin.execute("DELETE FROM directory WHERE work_email = %s", (who["b"],))  # left before publication: HR only
        assert report_mails(dbname, admin, cid) == []  # not published yet
        for name in ("a", "b", "c"):
            assert repo_calibrate.release(web, cid, "hr@x.test", who[name]) == 1
        admin.execute("DELETE FROM directory WHERE work_email = %s", (who["c"],))  # left after publication
        out = report_mails(dbname, admin, cid)
    assert [to for to, _ in out] == [who["a"]]  # d is not published
    assert "https://x.test/app" in out[0][1] and who["m"] not in out[0][1]
    assert report_mails(dbname, admin, cid) == []  # once


@pg
def test_the_report_mail_follows_the_person_not_the_address_and_is_checked_again_at_send(admin, dbname, notifier):  # noqa: F811
    cid, who = seed(admin, launch=False)
    with web_conn(dbname) as web:
        publish(admin, web, cid, [who["a"], who["b"]])
        for name in ("a", "b"):
            repo_calibrate.release(web, cid, "hr@x.test", who[name])
    moved = "new-" + who["a"]
    admin.execute("UPDATE directory SET work_email = %s WHERE work_email = %s", (moved, who["a"]))
    admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, 'Newcomer', %s)",
                  (who["a"], "k-new-" + str(cid)))  # somebody else now has the old address
    now = datetime.now(timezone.utc)
    queue(dbname, now)
    admin.execute("DELETE FROM directory WHERE work_email = %s", (who["b"],))  # left between queue and send
    assert [to for to, kind, _ in mails(dbname, admin, cid, now) if kind == "report_released"] == [moved]
    left = admin.execute("SELECT count(*) FROM notify_outbox WHERE cycle_id = %s AND recipient = %s", (cid, who["b"]))
    assert left.fetchone()[0] == 0


@pytest.mark.parametrize("raw,on", [(None, False), ("", False), ("0", False), (" 1 ", True)])
def test_teams_reminders_are_off_unless_set_to_1(monkeypatch, raw, on):
    monkeypatch.setattr(notify_sender.wiring, "notifier",
                        lambda: SimpleNamespace(modes=("off",), dev_env=lambda: None))
    assert notify_sender.config_from_env({} if raw is None else {"SURVEYS_NOTIFY_TEAMS": raw})["teams"] is on


@pg
def test_teams_marks_only_reminders_and_changes_nothing_else_in_the_payload(admin, dbname, notifier):  # noqa: F811
    cid, who = seed(admin)
    now = utc(2027, 3, 3, 10, 0)
    admin.execute("UPDATE cycle SET closes_at = %s WHERE id = %s", (utc(2027, 4, 3, 10, 0), cid))
    cfg = {"mode": "live", "webhook_url": "u", "link": "https://x.test/app", "allowlist": frozenset(), "secret": None,
           "dev_env": False, "share_links": True}

    def payloads(kind, teams):
        sent = []
        admin.execute("DELETE FROM notify_outbox WHERE cycle_id = %s", (cid,))
        admin.execute("DELETE FROM reminder_letter")  # else the day's letter has gone
        admin.execute("INSERT INTO notify_outbox (kind, cycle_id, recipient, slot) VALUES (%s, %s, %s, '2027-03-03')",
                      (kind, cid, who["p0"]))
        with web_conn(dbname, "surveys_notify") as conn:
            notify_sender.send_pending(conn, now, {**cfg, "teams": teams},
                                       lambda url, p, **kw: sent.append(p) or SimpleNamespace(status="sent"))
        return [p for p in sent if p["recipient_email"] == who["p0"]]

    for kind in notify.KINDS:
        if kind in (notify.REPORT_RELEASED, notify.REMINDER_ADMIN, notify.LISTS_WAIT, notify.CHOOSE_PEERS, notify.APPROVE_LIST, notify.LATE_WAIT, notify.FORM_CHANGE_WAIT, notify.FORM_REOPENED, notify.CYCLE_STOP_WAIT,
                    notify.REPORT_RECEIVED, notify.REPORT_SELF_SHARED, notify.FOLLOW_UP, *notify.MANAGER_KINDS):  # FOLLOW_UP: only while a step waits (0296)
            continue  # only for a published / checked report, a list that waits, or to an admin; none is a reminder kind
        [plain], [marked] = payloads(kind, False), payloads(kind, True)
        assert "channels" not in plain
        extra = {"channels": ["mail", "teams"]} if kind in notify.REMINDER_KINDS else {}
        assert marked == {**plain, **extra}, kind
