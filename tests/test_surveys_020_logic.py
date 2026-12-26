"""Business-logic fixes of 0.1.20: two people of HR at one report, the term of the 1-2-1, waiting lists of peers, people
added by hand. Real Postgres. Needs VEILBACK_TEST_PG_DSN."""
import re
from datetime import date, datetime

import pytest

from test_surveys_archive import app_of, browsers
from test_surveys_assistant import both_rules, rules, PG, env, mail  # noqa: F401 (env is a fixture)
from test_surveys_report_check import ANN, BOB, LINK, TEXT, built, check, mailer, post, state
from older_cycle import older_rules
from sealed import opened
from veilback.core import notify as n
from veilback.core.one_to_one import another_letter
from veilback.web import repo_one_to_one
from veilback.web.screens import one_to_one

pytestmark = pytest.mark.skipif(not PG, reason="VEILBACK_TEST_PG_DSN not set")


@pytest.fixture(autouse=True)
def _older(request):
    """What a cycle launched before 0190 does; test_surveys_access.py holds the new rules."""
    if "env" not in request.fixturenames or ("rules" in request.fixturenames and request.getfixturevalue("rules")):
        yield
        return
    with older_rules(request.getfixturevalue("env").db):
        yield


# ---- the general description: two people of HR
def test_a_description_of_another_hr_person_is_not_erased(env):
    env.db.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_hr', 'k-eve')", (mail("eve"),))
    cid = built(env)
    people = browsers(app_of(env), "hr", "eve")
    url = f"/app/reports/{cid}/{ANN}"

    def seen(page):
        return re.search(r'name="seen" value="(\w+)"', page).group(1)

    first = seen(people["hr"].get(url).text)
    assert post(people["eve"], url + "/check", action="save", summary=TEXT, seen=first).status_code == 303
    for action, typed in (("save", "zzMINE"), ("mark", "zzMINE"), ("mark", "")):  # both read the empty one
        got = post(people["hr"], url + "/check", action=action, summary=typed, seen=first)
        assert got.status_code == 409 and 'id="summary-changed"' in got.text and TEXT in got.text
        assert f'maxlength="4000">{typed}</textarea>' in got.text
    assert opened(env.db, cid, ANN, state(env, cid)["summary"], "summary") == TEXT and state(env, cid)["checked_at"] is None
    assert check(people["hr"], cid, summary="zzMINE").status_code == 409  # an old page without the field: refused too
    assert post(people["hr"], url + "/check", action="mark", summary="zzBOTH", seen=seen(got.text)).status_code == 303
    assert opened(env.db, cid, ANN, state(env, cid)["summary"], "summary") == "zzBOTH"


# ---- the 1-2-1
def at(day, hour=11):
    return datetime(2027, 3, day, hour, tzinfo=n.KYIV)  # 1 March 2027 is a Monday


def marked(env, cid, who, when):
    env.db.execute("SET session_replication_role = replica")
    env.db.execute("UPDATE report SET checked_at = %s WHERE cycle_id = %s AND reviewee = %s", (when, cid, who))
    env.db.execute("SET session_replication_role = origin")


def test_another_letter_comes_on_the_next_working_day_at_the_earliest():
    friday = date(2027, 3, 5)
    assert not another_letter(friday, at(5, 20), date(2027, 3, 8))  # marked on the day of the last letter
    assert not another_letter(friday, at(6), date(2027, 3, 6)) and another_letter(friday, at(6), date(2027, 3, 8))
    # new rules: opened later the day of the letter than the newest report it announced
    assert another_letter(friday, at(5, 20), date(2027, 3, 8), at(5, 10))
    assert not another_letter(friday, at(5, 20), date(2027, 3, 5), at(5, 10))
    assert not another_letter(friday, at(5, 10), date(2027, 3, 8), at(5, 10))


@pytest.fixture
def older(env):  # noqa: F811
    with older_rules(env.db):
        yield


@pytest.mark.usefixtures("older")  # the 1-2-1 of cycles from before the new rules (0190): from the check mark
def test_every_report_has_its_own_term_and_a_later_one_brings_a_letter(env, monkeypatch):
    cid = built(env)
    hr = browsers(app_of(env), "hr")["hr"]
    run = mailer(env, monkeypatch)
    check(hr, cid)
    marked(env, cid, ANN, at(1))
    assert run(at(1))[0] == [(n.ONE_TO_ONE, mail("mgr"))]
    check(hr, cid, BOB)
    marked(env, cid, BOB, at(4))
    got, sent = run(at(4))
    assert got == [(n.ONE_TO_ONE, mail("mgr"))] and run(at(4, 15))[0] == run(at(5))[0] == []
    letter = next(p for p in sent if p["kind"] == n.ONE_TO_ONE)
    assert letter["subject"].startswith("Ще звіти") and "Bob" not in letter["text"]

    def terms(day):
        with env.web() as conn:
            return {r["reviewee"]: (r["due_on"].day, r["late"]) for r in one_to_one.team_rows(conn, mail("mgr"), at(day))}

    assert terms(16) == {ANN: (15, True), BOB: (18, False)}
    assert run(at(16))[0] == [(n.ONE_TO_ONE_LATE, mail("mgr"))] and run(at(17))[0] == []
    with env.web() as conn:
        assert repo_one_to_one.add_link(conn, mail("mgr"), cid, ANN, LINK)
    assert terms(19) == {ANN: (15, False), BOB: (18, True)}
    assert run(at(19))[0] == [(n.ONE_TO_ONE_LATE, mail("mgr"))] and run(at(22))[0] == []  # once about each meeting


@pytest.mark.usefixtures("older")  # the 1-2-1 of cycles from before the new rules (0190): from the check mark
def test_hr_sees_whose_step_the_meeting_waits_for(env):
    cid = built(env)
    people = browsers(app_of(env), "hr", "mgr", "ann")
    check(people["hr"], cid)
    env.db.execute("INSERT INTO one_to_one_notice (cycle_id, person_key, sent_on, last_on) VALUES (%s, 'k-mgr', '2020-01-06', '2020-01-06')", (cid,))
    env.db.execute("SET session_replication_role = replica")
    env.db.execute("UPDATE report SET checked_at = '2020-01-06' WHERE cycle_id = %s AND reviewee = %s", (cid, ANN))
    env.db.execute("SET session_replication_role = origin")

    def chip():
        row = people["hr"].get(f"/app/results?tab=rel&cycle={cid}").text.split("<td>Ann")[1].split("</tr>")[0]
        return re.search(r'<td class="meet"><span class="chip[^"]*">([^<]+)</span>\s*<div class="muted small">Mgr', row).group(1)

    url = f"/app/reports/{cid}/{ANN}"
    assert chip() == "Строк минув"
    assert post(people["mgr"], url + "/meeting-link", link=LINK).status_code == 303
    assert chip() == "Звіт ще не відкрито працівнику"  # the manager has done their part: nobody is late
    assert post(people["hr"], "/app/results/release", cycle=str(cid), reviewee=ANN).status_code == 303
    assert chip() == "Чекаємо на працівника"
    assert post(people["ann"], url + "/meeting-confirm").status_code == 303 and chip() == "Проведено"


@pytest.mark.usefixtures("older")  # the 1-2-1 of cycles from before the new rules (0190): from the check mark
def test_without_a_manager_nobody_is_asked_for_the_meeting(env):
    cid = built(env)
    people = browsers(app_of(env), "hr", "ann", "bob")
    for who in (ANN, BOB):
        check(people["hr"], cid, who)
        post(people["hr"], "/app/results/release", cycle=str(cid), reviewee=who)
    with env.web() as conn:
        assert repo_one_to_one.add_link(conn, mail("mgr"), cid, BOB, LINK)
    url = f"/app/reports/{cid}/{ANN}"
    assert 'id="one-to-one"' in people["ann"].get(url).text
    env.db.execute("DELETE FROM directory WHERE person_key = 'k-mgr'")
    assert 'id="one-to-one"' not in people["ann"].get(url).text
    assert post(people["ann"], url + "/meeting-confirm").status_code == 403
    page = people["hr"].get(f"/app/results?tab=rel&cycle={cid}").text
    assert "Нікому провести 1-2-1" in page.split("<td>Ann")[1].split("</tr>")[0]
    assert "1-2-1 ще не підтверджено: 1." in page  # Bob: the meeting took place, his confirmation still counts
    assert post(people["bob"], f"/app/reports/{cid}/{BOB}/meeting-confirm").status_code == 303


@both_rules
def test_the_only_person_of_hr_is_told_what_to_ask_for(env):
    cid = built(env)
    env.db.execute("DELETE FROM directory_grant WHERE scope = 'surveys_hr'")
    env.db.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_hr', 'k-ann')", (ANN,))
    ann = browsers(app_of(env), "ann")["ann"]
    url = f"/app/results?tab=rel&cycle={cid}"
    if env.new_rules:  # off the HR list
        assert "Звіт про себе перевіряє інша людина з HR" in ann.get(url).text
    assert 'id="ask-for-hr"' in ann.get(url).text
    env.db.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_hr', 'k-eve')", (mail("eve"),))
    assert 'id="ask-for-hr"' not in ann.get(url).text
