"""The two settings of 0295: recommendations in an opened report under the rules of 0190, and the repeated reminder after a
low score (0296, 0320). Real Postgres as `surveys_web` / `surveys_notify`."""
from datetime import date, datetime, timedelta

import psycopg
import pytest

from sealed import sealed
from test_surveys_archive import app_of, browsers, post
from test_surveys_assistant import PG, env, mail, payload  # noqa: F401 (env is a fixture)
from test_surveys_report_check import built, bulk, mailer, release
from test_surveys_report_tips import TEAM, as_owner, library, stored
from veilback.core import notify as n
from veilback.core import report_followup as rules

needs_db = pytest.mark.skipif(not PG, reason="VEILBACK_TEST_PG_DSN not set")
ANN = mail("ann")


def view_of(*averages):
    return {"sections": [{"name": f"C{i}", "rows": [], "head": {"average": {"shown": a is not None, "text": a}}}
                         for i, a in enumerate(averages)]}


@pytest.mark.parametrize("average, low", [("2.99", True), ("3.00", True), ("3.01", False), (None, False)])
def test_three_or_lower_as_shown_starts_the_reminder_and_a_hidden_average_never(average, low):
    assert rules.has_low(view_of("3.5", average)) is low


def test_every_three_working_days_or_weekly_at_most_four_times():
    friday = date(2027, 3, 5)  # Monday the 8th is a day off in law; the engine has no calendar and counts Mon-Fri only
    assert [rules.due(friday, 0, None, date(2027, 3, d)) for d in (8, 9, 10)] == [False, False, True]
    assert not rules.due(friday, 1, date(2027, 3, 10), date(2027, 3, 10))  # no second letter the same day
    assert [rules.due(friday, 1, date(2027, 3, 10), date(2027, 3, d)) for d in (12, 15)] == [False, True]
    assert [rules.due(friday, 0, None, date(2027, 3, d), rules.WEEK) for d in (11, 12)] == [False, True]
    assert not rules.due(friday, rules.MOST, friday, date(2027, 5, 3))


def cycle_with(env, tips=False, remind=False):
    """A closed cycle with the new rules; Ann's report has one low competency, «Команда» 2.0."""
    cid = built(env, new_rules=True)
    with as_owner(env) as db:
        db.execute("UPDATE cycle SET tips_in_report = %s, low_reminder = %s WHERE id = %s", (tips, remind, cid))
        db.execute("UPDATE cycle_question SET competency = 'Команда' WHERE cycle_id = %s AND question_id = 'q1'", (cid,))
    low = payload(0)
    low["questions"][0]["average"]["mean"] = 2.0
    env.db.execute("UPDATE report SET payload = %s WHERE cycle_id = %s AND reviewee = %s", (sealed(env.db, cid, ANN, low), cid, ANN))
    return cid


def opened_with(env, **settings):
    cid = cycle_with(env, **settings)
    people = browsers(app_of(env), "hr", "mgr", "ann", "boss")
    bulk(people["hr"], cid, ANN, mail("boss"))
    bulk(people["hr"], cid, mail("mgr"))
    assert release(people["hr"], cid).status_code == 303
    return cid, people


def save(env, browser, cid, text, version=None):
    row = env.db.execute("SELECT version FROM report_recommendation WHERE cycle_id = %s AND reviewee = %s", (cid, ANN)).fetchone()
    return post(browser, f"/app/reports/{cid}/{ANN}/followup-tips", tip_key=[TEAM], tip_text=[text], tip_known=[TEAM],
                tip_version=str(version if version is not None else row["version"] if row else 0))


def rows(env, table):
    return env.db.execute(f"SELECT * FROM {table}").fetchall()


def monday(weeks):
    """A Monday at 11:00 Kyiv, `weeks` whole weeks after the opening of today."""
    day = datetime.now(n.KYIV).date() + timedelta(days=7)
    day += timedelta(days=-day.weekday() % 7 + 7 * (weeks - 1))
    return datetime(day.year, day.month, day.day, 11, tzinfo=n.KYIV)


@needs_db
def test_with_both_settings_off_nothing_is_added(env, monkeypatch):
    library(env)
    cid, people = opened_with(env)
    url = f"/app/reports/{cid}/{ANN}"
    for who in ("mgr", "ann"):
        page = people[who].get(url)
        assert page.status_code == 200 and "tips-edit" not in page.text and 'id="tips"' not in page.text
    assert save(env, people["mgr"], cid, "x").status_code == 403
    sent = mailer(env, monkeypatch)(monday(1))[1]
    assert not [p for p in sent if p["kind"] == n.FOLLOW_UP]
    assert rows(env, "report_followup") == rows(env, "report_followup_notice") == rows(env, "report_recommendation") == []


@needs_db
def test_the_direct_manager_saves_the_draft_before_anybody_else_sees_it(env):
    library(env, "zzLIBRARY")
    cid = cycle_with(env, tips=True)
    people = browsers(app_of(env), "hr", "mgr", "ann")
    hr, mgr, ann = people["hr"], people["mgr"], people["ann"]
    url = f"/app/reports/{cid}/{ANN}"
    bulk(hr, cid, ANN)
    assert save(env, mgr, cid, "early").status_code == 403  # not opened: the manager reads nothing yet
    release(hr, cid, ANN)
    page = mgr.get(url).text
    assert "zzLIBRARY" in page and "tips-edit" in page and stored(env, cid) is None  # looking writes nothing
    assert "zzLIBRARY" not in ann.get(url).text and "tips-edit" not in ann.get(url).text
    assert "zzLIBRARY" not in hr.get(url).text + hr.get(f"/app/results?tab=rel&cycle={cid}").text
    assert save(env, ann, cid, "mine").status_code == 403 and save(env, hr, cid, "hr").status_code == 403
    assert save(env, mgr, cid, "").status_code == 303  # no text: nothing is shown
    assert 'id="tips"' not in ann.get(url).text
    assert save(env, mgr, cid, "zzCHECKED").status_code == 303
    seen = ann.get(url).text
    assert "zzCHECKED" in seen and 'id="tips"' in seen and "tips-edit" not in seen
    assert "zzCHECKED" not in str(rows(env, "report_recommendation")[0]["recommendations"])
    assert save(env, mgr, cid, "stale", version=0).status_code == 409
    assert "zzCHECKED" not in hr.get(url).text + hr.get(f"/app/results?tab=rel&cycle={cid}").text


def follow_ups(run, when):
    return [p for p in run(when)[1] if p["kind"] == n.FOLLOW_UP]


@needs_db
def test_the_reminder_repeats_four_times_and_says_nothing(env, monkeypatch):
    cid, people = opened_with(env, remind=True)
    assert [r["reviewee"] for r in rows(env, "report_followup")] == [ANN]  # the reports without a low average are not noted
    run = mailer(env, monkeypatch)
    assert follow_ups(run, datetime.now(n.KYIV)) == []  # not on the day of the opening
    first = follow_ups(run, monday(1))
    assert [p["recipient_email"] for p in first] == [mail("mgr")] and "channels" not in first[0]
    words = first[0]["subject"] + first[0]["text"]
    assert ANN not in words and "Ann" not in words and "бал" not in words and "Рекомендац" not in words
    assert follow_ups(run, monday(1)) == []  # no second letter the same day
    assert follow_ups(run, monday(1) + timedelta(days=2)) == []  # two working days
    assert [len(follow_ups(run, monday(w))) for w in (2, 3, 4, 5, 6)] == [1, 1, 1, 0, 0]
    with env.web() as web, pytest.raises(psycopg.errors.InsufficientPrivilege):
        web.execute("SELECT * FROM report_followup")  # no page can list the low reports


@needs_db
@pytest.mark.parametrize("tips", [False, True])
def test_the_reminder_stops_when_what_it_covers_is_done(env, monkeypatch, tips):
    cid, people = opened_with(env, tips=tips, remind=True)
    run = mailer(env, monkeypatch)
    assert len(follow_ups(run, monday(1))) == 1
    with as_owner(env) as db:
        db.execute("INSERT INTO one_to_one (cycle_id, reviewee, confirmed_at) VALUES (%s, %s, now())", (cid, ANN))
    assert len(follow_ups(run, monday(2))) == int(tips)  # with recommendations on they are still waited for
    if tips:
        assert save(env, people["mgr"], cid, "Own words").status_code == 303
        assert follow_ups(run, monday(3)) == []


@needs_db
def test_closed_access_stops_the_reminder(env, monkeypatch):
    cid, _ = opened_with(env, remind=True)
    with as_owner(env) as db:
        db.execute("UPDATE cycle SET status = 'released', access_closed_at = now(), access_closed_by = 'x', access_closed_reason = 'x' WHERE id = %s", (cid,))
    assert follow_ups(mailer(env, monkeypatch), monday(1)) == []


@needs_db
def test_the_settings_are_saved_in_a_draft_and_fixed_at_launch(env):
    env.new_rules = True
    cid = env.cycle("draft")
    admin = browsers(app_of(env), "adm")["adm"]
    url = f"/app/admin/cycles/{cid}/report-blocks"
    rules_of = "SELECT owner_rules, tips_in_report, low_reminder FROM cycle WHERE id = %s"
    before = env.db.execute(rules_of, (cid,)).fetchone()
    assert (before["tips_in_report"], before["low_reminder"]) == (False, False)
    assert 'name="tips_in_report"' in admin.get(url).text
    assert post(admin, url, tips_in_report="1", low_reminder="1").status_code == 303
    got = env.db.execute(rules_of, (cid,)).fetchone()
    assert (got["tips_in_report"], got["low_reminder"]) == (True, True)
    every = "SELECT low_reminder_days AS d FROM cycle WHERE id = %s"
    assert env.db.execute(every, (cid,)).fetchone()["d"] == 3
    assert post(admin, url, low_reminder="1", low_reminder_days="7").status_code == 303
    assert env.db.execute(every, (cid,)).fetchone()["d"] == 7
    assert post(admin, url, tips_in_report="1", low_reminder="1").status_code == 303
    env.db.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
    with pytest.raises(psycopg.errors.RaiseException):
        env.db.execute("UPDATE cycle SET low_reminder = false WHERE id = %s", (cid,))
