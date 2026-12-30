"""Findings of the 0.1.23 review: screen texts that follow the rule switches, the problem button, the line for a person
whose report HR closed, the deadline of a pilot that keeps originals, and the start check of the database."""
from types import SimpleNamespace

import psycopg
import pytest

from test_surveys_024_hr import ANN, ROUTE, change, published
from test_surveys_access import post, url
from test_surveys_archive import app_of, browsers
from test_surveys_assistant import PG, env, mail  # noqa: F401 (env is a fixture)
from test_surveys_comment_summaries import _built
from veilback.core import schema_check
from veilback.jobs import notify_sender
from veilback.web import holders, repo_web
from veilback.web.screens.shell import templates

db = pytest.mark.skipif(not PG, reason="VEILBACK_TEST_PG_DSN not set")


def render(name, **ctx):
    return templates.env.get_template(name).render(**ctx)


@pytest.mark.parametrize("size, warned", [(1, True), (2, True), (3, False)])
def test_without_small_groups_a_group_under_three_is_warned(size, warned):
    page = render("answer_form/_small_group.html", closed=False, k_min=3,
                  review={"role": "peer", "small_groups": False, "group_size": size})
    assert ("af-small-group" in page) == warned


def test_two_colleagues_without_small_groups_never_get_a_score():
    built_ = _built([("manager", {}), ("peer", {}), ("peer", {})], given=(2, 0))
    groups = built_.reports["r@x"]["questions"][0]["groups"]
    assert groups["peer"]["shown"] is False


def test_the_manager_is_told_that_an_hr_reader_of_an_opened_report_reads_the_comment():
    review = {"hr_full_report": True, "summaries_for_hr": False}
    page = render("answer_form/_manager_note.html", review=review, questions=[{"has_comment": True}])
    assert "фахівцю HR, той теж прочитає ваш коментар дослівно" in page
    page = render("answer_form/_manager_note.html", review={**review, "hr_full_report": False},
                  questions=[{"has_comment": True}])
    assert "фахівцю HR" not in page


def test_a_failed_problem_letter_logs_the_error_type_only(capsys):
    class Down(Exception):
        pass

    row = {"id": 1, "sender": "a@x.test", "recipient": "h@x.test", "body": "b", "attempts": 0, "name": "c"}
    conn = SimpleNamespace(execute=lambda sql, *a: SimpleNamespace(fetchall=lambda: [row]))

    def send(*a, **k):
        raise Down("zzSECRET")

    cfg = {"webhook_url": "", "mode": "live", "allowlist": [], "secret": "", "dev_env": False, "link": "l"}
    notify_sender.send_problems(conn, cfg, send, SimpleNamespace(blocked_errors=(), send_errors=(Down,)), {"retry": 0})
    out = capsys.readouterr().out
    assert "Down" in out and "zzSECRET" not in out


def switch(env, code, on=True):  # noqa: F811
    env.db.execute("UPDATE rule_switch SET is_on = %s WHERE code = %s", (on, code))


@db
def test_the_pages_follow_the_small_groups_switch(env):  # noqa: F811
    cid = env.cycle("draft")
    people = browsers(app_of(env), "ann", "adm")
    edit = f"/app/admin/cycles/{cid}?step=s"
    assert "trust-k-small" not in people["ann"].get("/app/trust").text
    assert "Замалі групи у звіті приховані" in people["adm"].get(edit).text
    switch(env, "small_groups")
    page = people["ann"].get("/app/trust").text
    assert "trust-k-small" in page and "лише в групах від порога;" not in page
    assert "Замалі групи у звіті приховані" not in people["adm"].get(edit).text


@db
def test_a_real_cycle_with_summaries_on_is_told_to_turn_the_ai_on(env):  # noqa: F811
    cid = env.cycle("draft")
    cycle = {"id": cid, "free_text": True, "ai_paraphrase": False}
    with env.web() as conn:
        with pytest.raises(holders.Refused) as said:
            holders.check_real_cycle(conn, cycle)
        assert said.value.message == holders.REAL_NO_TEXT
        switch(env, "comments_summary")
        with pytest.raises(holders.Refused) as said:
            holders.check_real_cycle(conn, cycle)
        assert said.value.message == holders.REAL_NO_AI


@db
def test_the_problem_button_and_the_line_of_a_closed_report(env):  # noqa: F811
    cid, people, app = published(env)
    app.state.support = ("", "")
    assert "problem-unset" in people["hr"].get(url(cid)).text
    assert "problem-unset" not in people["ann"].get(url(cid)).text
    app.state.support = ("help@x.test", "")
    sent = post(people["ann"], url(cid) + "/problem", text="не відкривається")
    assert "Повідомлення прийнято." in people["ann"].get(sent.headers["location"]).text

    assert "own-paused" not in people["ann"].get("/app/reports").text
    assert change(people["hr"], cid).status_code == 303
    page = people["ann"].get("/app/reports?mine=1").text
    assert "own-paused" in page and "zzREASON" not in page
    assert "own-paused" not in people["mgr"].get("/app/reports").text
    again = people["hr"].post(ROUTE, headers={"accept": "text/html"}, data={  # a double press: a worded page, as before
        "cycle": str(cid), "reviewee": ANN, "action": "close", "reason": "x", "csrf": people["hr"].csrf})
    assert again.status_code == 409 and "Дію зараз виконати не можна" in again.text


@db
def test_a_deadline_past_the_day_the_originals_are_kept_to_is_refused(env):  # noqa: F811
    cid = env.cycle("draft")
    env.db.execute("UPDATE cycle SET status = 'launched', launched_at = now(), closes_at = now() + interval '1 day' "
                   "WHERE id = %s", (cid,))
    env.db.execute("CREATE OR REPLACE FUNCTION comment_notice(p_cycle uuid) RETURNS TABLE (summary boolean, "
                   "kept_until date) LANGUAGE sql STABLE SECURITY DEFINER AS "
                   "$$ SELECT true, (current_date + 30) $$")
    admin = browsers(app_of(env), "adm")["adm"]
    before = env.db.execute("SELECT closes_at FROM cycle WHERE id = %s", (cid,)).fetchone()["closes_at"]
    refused = post(admin, f"/app/admin/manage/{cid}/deadline", closes_at="2099-05-06T12:00")
    assert refused.status_code == 409 and "Оригінали коментарів" in refused.text
    assert env.db.execute("SELECT closes_at FROM cycle WHERE id = %s", (cid,)).fetchone()["closes_at"] == before


@db
def test_a_right_issued_to_another_person_gives_neither_the_page_nor_the_database_right(env):  # noqa: F811
    """L11: the pages and the database read a right the same way, by the person it was issued to."""
    env.db.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_security', 'k-other')",
                   (mail("ann"),))
    with env.web() as conn:
        assert "surveys_security" not in repo_web.get_scopes(conn, mail("ann"))
    assert env.db.execute("SELECT rule_person(%s, 'surveys_security') AS p", (mail("ann"),)).fetchone()["p"] is None
    assert browsers(app_of(env), "ann")["ann"].get("/app/system").status_code == 403


@db
def test_the_start_check_refuses_an_older_database_and_lets_a_newer_one_through(env):  # noqa: F811
    with env.web() as conn:
        schema_check.check(conn)
        env.db.execute("INSERT INTO schema_migrations (filename) VALUES ('9999_later.sql')")
        schema_check.check(conn)
        env.db.execute("DELETE FROM schema_migrations WHERE filename = '0340_schema_missing.sql'")
        with pytest.raises(schema_check.SchemaOutdated, match="0340"):
            schema_check.check(conn)
        env.db.execute("DROP FUNCTION schema_missing(text[])")  # a database from before the check
        with pytest.raises(schema_check.SchemaOutdated):
            schema_check.check(conn)
