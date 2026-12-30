"""0.1.24, five wishes of HR: one published report is closed and opened again (0310), «Повідомити про проблему» (0311),
the low reports and the written recommendations in HR's list of a cycle with the new rules, the link to the 1-2-1
summary. Real Postgres as `surveys_web` / `surveys_notify` (VEILBACK_TEST_PG_DSN)."""
import re
from pathlib import Path

import psycopg
import pytest

from test_surveys_access import (app_of, browsers, built, check, choose, draft, hr_right, launch_and_build, post, release,
                                 send_all, url)
from test_surveys_archive import close as close_cycle
from test_surveys_assistant import PG, env, mail  # noqa: F401 (env is a fixture)
from test_surveys_report_followup import opened_with, save
from test_surveys_report_tips import library
from veilback.web import repo_heatmap, repo_one_to_one, repo_report, repo_team_report
from veilback.web.screens import cycle_export

pytestmark = pytest.mark.skipif(not PG, reason="VEILBACK_TEST_PG_DSN not set")

ANN = mail("ann")
ROUTE = "/app/results/report-access"


def forced(env, query, *args):  # noqa: F811
    """A row the screens could not write by now, past the database guards."""
    env.db.execute("SET session_replication_role = replica")
    env.db.execute(query, args)
    env.db.execute("SET session_replication_role = origin")


def published(env, extra_hr=(), viewers=("hr",)):  # noqa: F811
    """A cycle with the new rules in which Ann's report is open to her -> (cid, browsers, app)."""
    cid = draft(env)
    for who in extra_hr:
        hr_right(env, who)
    choose(env, cid, viewers=viewers)
    launch_and_build(env, cid)
    app = app_of(env)
    people = browsers(app, "ann", "mgr", "hr", "eve", "exec", "bob", *extra_hr)
    assert check(people["hr"], cid).status_code == 303
    assert release(people["hr"], cid).status_code == 303
    return cid, people, app


def change(browser, cid, action="close", reason="zzREASON помилка", who=ANN):
    return post(browser, ROUTE, cycle=str(cid), reviewee=who, action=action, reason=reason)


def results(browser, cid) -> str:
    return browser.get(f"/app/results?tab=rel&cycle={cid}").text


def state(env, cid):  # noqa: F811
    return env.db.execute("SELECT access_closed_at FROM report WHERE cycle_id = %s AND reviewee = %s",
                          (cid, ANN)).fetchone()["access_closed_at"]


def test_only_hr_of_the_cycle_closes_never_their_own_report_and_every_step_is_logged(env):  # noqa: F811
    cid, people, _ = published(env, extra_hr=("box",))  # box: the HR right, not on the list of this cycle
    for who in ("eve", "ann", "mgr", "exec", "box"):
        assert change(people[who], cid).status_code == 403, who
    assert people["box"].get(url(cid)).status_code != 200 and state(env, cid) is None
    assert change(people["hr"], cid, reason="  ").status_code == 400
    assert change(people["hr"], cid, who=mail("bob")).status_code == 409  # not published yet
    assert change(people["hr"], cid, action="open").status_code == 409  # not closed
    env.db.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_hr', 'k-ann')", (ANN,))
    forced(env, "INSERT INTO cycle_hr_viewer (cycle_id, person_key, added_by) VALUES (%s, 'k-ann', %s)", cid, mail("adm"))
    assert change(people["ann"], cid).status_code == 403 and state(env, cid) is None  # her own, although she is HR now
    assert "Звіт про вас: це робить інша людина з HR" in results(people["ann"], cid)
    env.db.execute("DELETE FROM directory_grant WHERE email = %s", (ANN,))

    assert change(people["hr"], cid).status_code == 303 and state(env, cid)
    assert change(people["hr"], cid).status_code == 409
    page = results(people["hr"], cid)
    assert "Доступ закрито" in page and "zzREASON помилка" in page and "Відкрити знову" in page
    assert change(people["hr"], cid, action="open", reason="виправлено").status_code == 303 and state(env, cid) is None
    log = env.db.execute("SELECT closed, actor, reason, at FROM report_access_log ORDER BY id").fetchall()
    assert [(r["closed"], r["actor"], r["reason"]) for r in log] == [(True, mail("hr"), "zzREASON помилка"),
                                                                     (False, mail("hr"), "виправлено")]
    assert all(r["at"] for r in log)
    audit = env.db.execute("SELECT action, detail FROM cycle_audit WHERE action LIKE 'report\\_%%' AND action IN "
                           "('report_close', 'report_reopen') ORDER BY id").fetchall()
    assert [r["action"] for r in audit] == ["report_close", "report_reopen"] and ANN not in str(audit)
    with env.web() as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):  # only the function writes
        conn.execute("UPDATE report SET access_closed_at = now() WHERE cycle_id = %s", (cid,))


def test_a_closed_report_is_not_shown_to_anybody_and_comes_back(env):  # noqa: F811
    cid, people, _ = published(env)
    reading = [("ann", url(cid)), ("ann", url(cid) + "/print"), ("mgr", url(cid)), ("hr", url(cid))]
    before = {(w, p): people[w].get(p).status_code for w, p in reading}
    assert before[("ann", url(cid))] == 200 and before[("mgr", url(cid))] == 200 and before[("hr", url(cid))] == 200
    assert post(people["ann"], url(cid) + "/own-share", recipient=mail("hr"), until=_in_a_month()).status_code == 303
    share = env.db.execute("SELECT max(id) AS n FROM report_self_share").fetchone()["n"]
    assert people["hr"].get(f"/app/own-shared/{share}").status_code == 200

    assert change(people["hr"], cid).status_code == 303
    for who, path in reading:
        assert people[who].get(path).status_code in (403, 404), (who, path)
    assert people["hr"].get(f"/app/own-shared/{share}").status_code != 200
    for who in ("ann", "mgr", "hr"):
        assert url(cid) not in people[who].get("/app/reports").text, who
    with env.web() as conn:
        assert not repo_report.own_published(conn, ANN) and not repo_report.is_manager_of(conn, mail("mgr"), cid, ANN)
        assert repo_report.hr_scores_report(conn, cid, ANN, mail("hr")) is None
        assert ANN not in {r.get("reviewee") for r in repo_team_report.team(conn, mail("mgr"), cid).values()}
        assert repo_one_to_one.relation(conn, mail("mgr"), cid, ANN) is None
        assert repo_one_to_one.relation(conn, ANN, cid, ANN) is None
    assert not env.db.execute("SELECT 1 FROM report_self_share_live WHERE cycle_id = %s", (cid,)).fetchall()
    assert not env.db.execute("SELECT hr_sees_scores(%s, %s, %s) AS s", (mail("hr"), cid, ANN)).fetchone()["s"]
    states = people["hr"].get(f"/app/admin/cycles/{cid}/reports").text
    key = env.db.execute("SELECT link_key FROM report WHERE cycle_id = %s AND reviewee = %s", (cid, ANN)).fetchone()
    assert "Доступ закрито" in states and str(key["link_key"]) not in states

    assert change(people["hr"], cid, action="open", reason="назад").status_code == 303
    assert {(w, p): people[w].get(p).status_code for w, p in reading} == before
    assert people["hr"].get(f"/app/own-shared/{share}").status_code == 200


def _in_a_month():
    from datetime import timedelta
    from veilback.web.screens import own_share
    return (own_share.today() + timedelta(30)).isoformat()


def test_a_closed_report_brings_no_letter_and_a_closed_cycle_keeps_its_reports(env, monkeypatch):  # noqa: F811
    cid, people, _ = published(env)
    env.db.execute("DELETE FROM notify_outbox")
    assert change(people["hr"], cid).status_code == 303
    sent = send_all(env, monkeypatch, cid)
    assert not [k for k, _ in sent.get(ANN, []) if k == "report_released"], sent
    assert not [k for k, _ in sent.get(mail("mgr"), []) if "one_to_one" in k or "manager" in k], sent
    assert change(people["hr"], cid, action="open", reason="назад").status_code == 303
    later = send_all(env, monkeypatch, cid)
    assert "report_released" in [k for k, _ in later.get(ANN, [])]  # held, not lost
    forced(env, "UPDATE cycle SET status = 'released' WHERE id = %s", cid)
    close_cycle(env, cid)
    assert change(people["hr"], cid).status_code == 404 and state(env, cid) is None


def test_only_names_states_and_the_median_may_skip_the_rule_of_one_closed_report():
    """`CYCLE_OPEN` leaves one closed report in: a new use of it is decided here."""
    used = {}
    for path in (Path(repo_report.__file__).parent).rglob("*.py"):
        if n := len(re.findall(r'\+ (?:repo_report\.)?CYCLE_OPEN', path.read_text(encoding="utf-8"))):
            used[path.name] = n
    # the rule itself and the team median; HR's list; the states of a cycle; the count of reports; HR's access card;
    # the two sums by department (without the closed report they would tell its scores by subtraction)
    assert used == {"repo_report.py": 3, "repo_report_check.py": 1, "cycle_reports.py": 1, "cycle_frame.py": 1,
                    "report_access.py": 1, "repo_heatmap.py": 1, "cycle_export.py": 1}  # sums by department


def test_a_closed_report_stays_in_the_sums_and_nobody_can_open_it(env):  # noqa: F811
    cid, people, _ = published(env)
    forced(env, "UPDATE cycle SET status = 'released' WHERE id = %s", cid)
    forced(env, "UPDATE report SET released_at = now() WHERE cycle_id = %s", cid)
    with env.web() as conn:
        before = {r["reviewee"]: r for r in repo_heatmap.load(conn, cid, mail("hr"), True)[1]}
        rows = {r["reviewee"] for r in cycle_export.load_reports(conn, cid)}
    assert before[ANN]["known"] and ANN in rows
    assert change(people["hr"], cid).status_code == 303
    with env.web() as conn:
        after = {r["reviewee"]: r for r in repo_heatmap.load(conn, cid, mail("hr"), True)[1]}
        assert {r["reviewee"] for r in cycle_export.load_reports(conn, cid)} == rows
    assert after.keys() == before.keys() and after[ANN]["payload"] == before[ANN]["payload"]
    assert not after[ANN]["known"]


def test_the_problem_button_sends_the_words_and_nothing_of_the_report(env, monkeypatch):  # noqa: F811
    cid, people, app = published(env)
    env.db.execute("DELETE FROM notify_outbox")
    send = lambda who, text="zzTEXT не відкривається": post(people[who], url(cid) + "/problem", text=text)  # noqa: E731
    for support in ("", "напишіть у загальний чат"):  # no address: no button and no letter
        app.state.support = (support, "")
        assert "Повідомити про проблему" not in people["ann"].get(url(cid)).text
        assert send("ann").status_code == 403
    app.state.support = ("Служба підтримки: help@x.test", "")
    for who in ("ann", "mgr", "hr"):
        assert "Повідомити про проблему" in people[who].get(url(cid)).text, who
    assert send("eve").status_code in (403, 404)  # no page, no letter
    assert send("ann", "  ").status_code == 400 and send("ann", "x" * 501).status_code == 400
    for _ in range(3):
        assert send("ann").headers["location"].endswith("problem=sent#problem")
    assert send("ann").headers["location"].endswith("problem=limit#problem")
    assert send("mgr").headers["location"].endswith("problem=sent#problem")
    assert env.db.execute("SELECT count(*) AS n FROM report_problem").fetchone()["n"] == 4

    letters = [t for k, t in send_all(env, monkeypatch, cid).get("help@x.test", []) if k == "problem_report"]
    assert len(letters) == 4
    name = env.db.execute("SELECT name FROM cycle WHERE id = %s", (cid,)).fetchone()["name"]
    body = letters[-1]  # the manager's about Ann's report
    assert name in body and mail("mgr") in body and "zzTEXT" in body and ANN not in body
    assert not any(word in body for word in ("zzMANAGER", "zzPEER", "zzSELF", "4.0"))
    assert not env.db.execute("SELECT 1 FROM report_problem WHERE body IS NOT NULL OR status <> 'sent'").fetchall()
    assert people["ann"].get(url(cid)).status_code == 200


def test_hr_of_the_list_sees_low_reports_written_recommendations_and_the_summary_link(env):  # noqa: F811
    library(env)
    cid, people = opened_with(env, tips=True)
    env.db.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_hr', 'k-box')", (mail("box"),))
    page = results(people["hr"], cid)
    row = page.split('<table class="checks">')[1]
    assert "Є оцінки 3,0 або нижче" in page and "Команда" in row
    assert "Рекомендації внесено" not in page
    assert save(env, people["mgr"], cid, "zzADVICE поговорити").status_code in (200, 303)
    link = "https://docs.x.test/summary"
    assert post(people["mgr"], url(cid) + "/meeting-link", link=link).status_code == 303
    page = results(people["hr"], cid)
    assert "Рекомендації внесено " in page and "zzADVICE" not in page and f'href="{link}"' in page

    said = "HR бачить лише, що воно є"
    assert said not in people["mgr"].get(url(cid)).text
    forced(env, "UPDATE cycle SET hr_meeting_link = false WHERE id = %s", cid)  # launched before 0312: the old promise
    old = results(people["hr"], cid)
    assert link not in old and "Посилання додано" in old and said in people["mgr"].get(url(cid)).text

    box = browsers(app_of(env), "box")["box"]  # the HR right, not on the list of this cycle
    other = results(box, cid)
    assert "Є оцінки 3,0 або нижче" not in other and "Рекомендації внесено" not in other and link not in other


def test_hr_still_marks_all_together_in_a_new_cycle(env):  # noqa: F811
    cid = built(env)  # every report has a loose question at 2.0
    people = browsers(app_of(env), "hr")
    page = results(people["hr"], cid)
    assert "Є оцінки 3,0 або нижче" in page and page.count('name="reviewee" value=') >= 4
    names = [page.index(f'name="reviewee" value="{mail(n)}"') for n in ("ann", "bob", "cat", "dan")]
    assert names == sorted(names)  # in the order of names, not of scores
