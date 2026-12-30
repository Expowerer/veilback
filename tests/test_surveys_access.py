"""Who sees a report in a cycle launched with the rules of 0190 (migrations 0191-0194): the HR list, the chosen recipients,
protected reports, and every refused way in. Real Postgres, the web as `surveys_web`."""
import re
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import psycopg
import pytest

import report_addresses
from sealed import sealed
from test_surveys_archive import answer, app_of, browsers, post
from test_surveys_assistant import PG, REVIEWED, call, env, mail  # noqa: F401 (env is a fixture)
from test_surveys_scoring import payload
from veilback.core import notify, scoring
from veilback.jobs import notify_sender
from veilback.web import access, repo_access, repo_one_to_one, repo_report, repo_team_report

pytestmark = pytest.mark.skipif(not PG, reason="VEILBACK_TEST_PG_DSN not set")
ANN, BOB, CAT = mail("ann"), mail("bob"), mail("cat")
MANAGER = {"ann": "mgr", "bob": "mgr", "cat": "boss", "dan": "boss"}
DIRECT = {who: (True, ()) for who in REVIEWED}  # who -> (the direct manager, other named people)


def draft(env):  # noqa: F811
    cid = env.cycle("draft")
    env.db.execute("UPDATE cycle_question SET competency = 'Work' WHERE cycle_id = %s AND question_id = 'q1'", (cid,))
    env.db.execute("INSERT INTO cycle_question (cycle_id, question_id, position, text) VALUES (%s, 'q3', 3, 'zzLOOSE')", (cid,))
    for who in REVIEWED:
        for reviewer, role in ((who, "self"), (MANAGER[who], "manager")):
            env.db.execute("INSERT INTO participant (cycle_id, reviewer, reviewee, role, approved) VALUES (%s, %s, %s, %s, true)",
                           (cid, mail(reviewer), mail(who), role))
    return cid


def hr_right(env, who):  # noqa: F811
    env.db.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_hr', %s)", (mail(who), "k-" + who))


def choose(env, cid, viewers=("hr",), chosen=DIRECT, protected=()):  # noqa: F811
    with env.web() as conn:
        for who in protected:
            assert repo_access.set_protected(conn, cid, "k-" + who, True, mail("adm")) == "ok"
        for who, (first, named) in chosen.items():
            assert repo_access.decide(conn, cid, mail(who), first, False, ["k-" + n for n in named],
                                      not (first or named), mail("adm")) == "ok", who
        # last: a change of the lists clears the approval (0217)
        assert repo_access.save_hr_list(conn, cid, ["k-" + v for v in viewers], "k-exec", mail("adm")) == "ok"


def launch_and_build(env, cid):  # noqa: F811
    env.db.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
    env.db.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
    for who in REVIEWED:
        body = payload({"q1": {"manager": [4]}, "q3": {"manager": [2]}}, {"q1": "Work"}, scoring.Rules(1, 1, 1))
        env.db.execute("INSERT INTO report (cycle_id, reviewee, payload, department) VALUES (%s, %s, %s, 'Dev')",
                       (cid, mail(who), sealed(env.db, cid, mail(who), body)))
    return cid


def built(env, **kw):  # noqa: F811
    cid = draft(env)
    choose(env, cid, **kw)
    return launch_and_build(env, cid)


def check(browser, cid, who=ANN, action="mark", **data):
    return post(browser, f"/app/reports/{cid}/{who}/check", action=action, **data)


def release(browser, cid, who=ANN):
    return post(browser, "/app/results/release", cycle=str(cid), reviewee=who)


def everything(browser, cid, step):
    return post(browser, f"/app/results/{step}", cycle=str(cid), all="1", confirm="1")


def url(cid, who=ANN):
    return f"/app/reports/{cid}/{who}"


def reads(people, cid, who=ANN) -> dict:
    """reader -> 'full' | 'totals' | None, the same through the page, the file, the print view and a link."""
    out = {}
    for name, browser in people.items():
        page = browser.get(url(cid, who))
        if page.status_code != 200:
            unknown = browser.get(url(cid, "nobody@x.test"))
            assert answer(page, page.url.path.split("/")[-1]) == answer(unknown, unknown.url.path.split("/")[-1]), name
            out[name] = None
        else:
            out[name] = "totals" if 'id="hr-scores"' in page.text else "full"
        assert browser.get(url(cid, who) + "/export.csv").status_code in (403, 404), name  # no file for anybody
        assert post(browser, url(cid, who) + "/share", recipient=mail("eve")).status_code == 403, name
        if out[name] != "full":
            assert browser.get(url(cid, who) + "/print").status_code in (403, 404), name
    return out


def test_who_reads_from_the_built_report_to_the_opened_one(env):  # noqa: F811
    hr_right(env, "boss")  # a second person of HR, not on the list
    cid = built(env, viewers=("hr",))
    app = app_of(env)
    people = browsers(app, "ann", "mgr", "hr", "boss", "adm", "exec", "key", "eve")
    nothing = {who: None for who in people}

    assert reads(people, cid) == {**nothing, "hr": "totals"}
    page = people["hr"].get(url(cid)).text.split('id="hr-scores"')[1].split("</table>")[0]
    assert "Work" in page and "4.00" in page and "3.00" in page and "високий" in page
    for absent in ("zzLOOSE", "Question", "Колеги", "Самооцінка", "Керівник", "n=", "radar"):
        assert absent not in page, absent
    listed = report_addresses.path(env.db, cid, ANN)
    assert listed in people["hr"].get("/app/reports").text
    for who in ("mgr", "boss", "adm", "exec"):
        assert listed not in people[who].get("/app/reports").text, who

    assert check(people["boss"], cid).status_code == 403  # off the list: all reports together, none by name
    assert everything(people["boss"], cid, "check").status_code == 303  # technical readiness: anybody with the right
    assert reads(people, cid) == {**nothing, "hr": "totals"}  # the mark opens nothing
    state = env.db.execute("SELECT * FROM report WHERE cycle_id = %s AND reviewee = %s", (cid, ANN)).fetchone()
    assert state["checked_at"] and state["access_manager_person"] is None
    with env.web() as conn:
        assert not repo_report.is_manager_of(conn, mail("mgr"), cid, ANN)

    assert release(people["boss"], cid).status_code == 403
    env.db.execute("INSERT INTO published_counts (cycle_id, destroyed) VALUES (%s, 8) ON CONFLICT (cycle_id) DO UPDATE "
                   "SET destroyed = 8", (cid,))
    assert everything(people["boss"], cid, "release").status_code == 303  # one change: the person and the recipients
    state = env.db.execute("SELECT * FROM report WHERE cycle_id = %s AND reviewee = %s", (cid, ANN)).fetchone()
    assert state["released_at"] and state["access_manager_person"] == "k-mgr"
    assert reads(people, cid) == {**nothing, "ann": "full", "mgr": "full", "hr": "totals"}
    # «Мій звіт» never shows another person's report, though the full list does
    assert listed in people["mgr"].get("/app/reports").text
    mine = people["mgr"].get("/app/reports?mine=1").text
    assert listed not in mine and 'id="other-reports"' in mine and 'href="/app/reports?mine=1"' in mine
    assert listed not in people["hr"].get("/app/reports?mine=1").text
    assert listed in people["ann"].get("/app/reports?mine=1").text
    for who in ("ann", "mgr"):
        assert people[who].get(url(cid) + "/print").status_code == 200, who
        shown = people[who].get(url(cid)).text
        assert 'id="share"' not in shown and 'id="export-csv"' not in shown and 'id="export-print"' in shown
    # HR of the list: no file, nothing through the assistant
    assert people["hr"].get(url(cid) + "/print").status_code == 403
    key = env.connect_assistant("hr")
    assert call(app, key, "report", cycle=str(cid), person=ANN)[0] is None


def test_the_free_text_off_leaves_no_word_about_comments(env):  # noqa: F811
    cid = draft(env)
    env.db.execute("DELETE FROM cycle_question WHERE cycle_id = %s AND question_id = 'q2'", (cid,))  # the open question
    env.db.execute("UPDATE cycle SET free_text = false WHERE id = %s", (cid,))
    choose(env, cid)
    launch_and_build(env, cid)
    people = browsers(app_of(env), "hr", "ann")
    check(people["hr"], cid)
    release(people["hr"], cid)
    page = people["ann"].get(url(cid)).text
    for absent in ('id="feedback"', "Без коментарів", "без коментарів", 'id="report-summary"', 'id="tips'):
        assert absent not in page, absent


def test_every_opening_is_a_row_and_the_list_of_hr_needs_the_right_today(env):  # noqa: F811
    cid = built(env)
    hr = browsers(app_of(env), "hr")["hr"]
    assert hr.get(url(cid)).status_code == 200 and hr.get(url(cid)).status_code == 200
    rows = env.views()
    assert len(rows) == 2 and all(actor == mail("hr") and detail.startswith("report 360 page; report ") for actor, detail in rows)
    env.db.execute("DELETE FROM directory_grant WHERE person_key = 'k-hr'")
    assert hr.get(url(cid)).status_code == 403
    with env.web() as conn:
        ask = "SELECT hr_sees_scores(%s, %s, %s) AS yes"
        assert not conn.execute(ask, (mail("hr"), cid, ANN)).fetchone()["yes"]


def test_a_protected_report_is_for_the_person_and_their_direct_manager(env):  # noqa: F811
    hr_right(env, "ann")  # a person of HR is reviewed; `hr` is on the list and also the manager of nobody
    hr_right(env, "mgr")  # the direct manager is of HR too, and on the list
    cid = draft(env)
    with env.web() as conn:
        assert repo_access.decide(conn, cid, ANN, True, False, ["k-eve"], False, mail("adm")) == "protected"
        assert repo_access.decide(conn, cid, ANN, False, False, ["k-eve"], False, mail("adm")) == "protected"
    choose(env, cid, viewers=("hr", "mgr"))
    launch_and_build(env, cid)
    people = browsers(app_of(env), "ann", "mgr", "hr", "adm", "exec", "key", "eve")
    nothing = {who: None for who in people}
    assert reads(people, cid) == nothing
    assert check(people["hr"], cid).status_code == 303
    assert reads(people, cid) == nothing
    assert release(people["hr"], cid).status_code == 303
    assert reads(people, cid) == {**nothing, "ann": "full", "mgr": "full"}
    with env.web() as conn:  # not on the list's page either, and no other recipient can be written
        assert not conn.execute("SELECT hr_sees_scores(%s, %s, %s) AS y", (mail("hr"), cid, ANN)).fetchone()["y"]
    with pytest.raises(psycopg.errors.RaiseException):
        env.db.execute("INSERT INTO report_recipient (cycle_id, reviewee, role, person_key) VALUES (%s, %s, 'named', 'k-eve')",
                       (cid, ANN))


def test_a_named_recipient_reads_one_report_and_a_new_manager_reads_none(env):  # noqa: F811
    cid = built(env, chosen={**DIRECT, "ann": (False, ("eve",)), "bob": (False, ())})
    env.db.execute("UPDATE directory SET manager_email = %s WHERE work_email IN (%s, %s)", (mail("exec"), ANN, BOB))
    people = browsers(app_of(env), "hr", "mgr", "eve", "exec")
    for who in (ANN, BOB):
        check(people["hr"], cid, who)
        release(people["hr"], cid, who)
    assert reads(people, cid, ANN) == {"hr": "totals", "mgr": None, "eve": "full", "exec": None}
    assert reads(people, cid, BOB) == {"hr": "totals", "mgr": None, "eve": None, "exec": None}
    with env.web() as conn:
        assert [c["id"] for c in repo_team_report.cycles(conn, mail("eve"))] == [cid]
        assert repo_team_report.cycles(conn, mail("exec")) == []


def test_the_check_page_has_names_and_states_only_and_no_table_of_scores(env):  # noqa: F811
    hr_right(env, "boss")
    cid = built(env)
    people = browsers(app_of(env), "boss", "adm", "hr")
    link = 'href="' + report_addresses.path(env.db, cid, ANN) + '"'
    for who in ("boss", "adm"):
        page = people[who].get(f"/app/results?tab=rel&cycle={cid}").text
        assert 'id="report-unsaid"' in page and "4.00" not in page and "3.00" not in page and "tab=cal" not in page, who
        assert link not in page, who
    assert link in people["hr"].get(f"/app/results?tab=rel&cycle={cid}").text
    assert "4.00" not in people["boss"].get(f"/app/results?tab=cal&cycle={cid}").text
    assert post(people["boss"], "/app/results/calibrate", cycle=str(cid)).status_code == 403
    for data in ({"action": "save"}, {"action": "mark", "summary": "zzTEXT"}):
        assert check(people["hr"], cid, **data).status_code == 400
    assert check(people["adm"], cid).status_code == 403
    r = post(people["hr"], "/app/results/check", cycle=str(cid), reviewee=[mail(w) for w in REVIEWED])
    assert r.headers["location"].endswith("marked=4&left=0")
    assert "✓ Перевірено" in people["hr"].get(f"/app/results?tab=rel&cycle={cid}").text
    assert post(people["boss"], url(cid) + "/recommendations").status_code == 403
    with env.web() as conn:  # the database: no description, no changed score
        for sql in ("UPDATE report SET calibrated = NULL, calibration_reason = 'x' WHERE cycle_id = %s",):
            with pytest.raises(psycopg.errors.Error):
                conn.execute(sql, (cid,))


def test_the_launch_needs_every_decision_and_fixes_it(env):  # noqa: F811
    cid = draft(env)
    adm = browsers(app_of(env), "adm", "hr")
    path = f"/app/admin/cycles/{cid}/access"
    assert adm["hr"].get(path).status_code == 403
    assert post(adm["hr"], path, action="managers").status_code == 403

    def refusal():
        with env.web() as conn:
            return access.launch_refusal(conn, cid)

    assert "хто з HR" in refusal()
    assert post(adm["adm"], path, action="hr", nobody="1", approver="").headers["location"].endswith("m=name")
    assert post(adm["adm"], path, action="hr", viewer="k-eve", approver="k-exec").headers["location"].endswith("m=noright")
    assert "з правом HR" in adm["adm"].get(path + "?m=noright").text
    assert post(adm["adm"], path, action="hr", approver="k-exec").headers["location"].endswith("m=hr")
    # nothing else may be open: with four reports undecided nothing is saved, the list included
    assert post(adm["adm"], path, action="hr", nobody="1", approver="k-exec").headers["location"].endswith("m=unsettled")
    assert "хто з HR" in refusal()
    with env.web() as conn:  # an approval given before a later change: the launch still asks for the recipients
        assert repo_access.save_hr_list(conn, cid, [], "k-exec", mail("adm")) == "ok"
    assert "у 4:" in refusal()
    page = adm["adm"].get(path).text
    assert 'value="1" checked> Прямий керівник' not in page and "zzLOOSE" in page  # nothing ticked beforehand
    assert post(adm["adm"], path, action="managers").headers["location"].endswith("m=ok")
    assert "Оберіть цю людину ще раз" in refusal()  # the recipients changed after the approver was chosen
    assert 'id="access-cleared"' in adm["adm"].get(path).text
    assert post(adm["adm"], path, action="hr", nobody="1", approver="k-exec").headers["location"].endswith("m=ok")
    assert refusal() is None
    assert post(adm["adm"], path, action="decide", reviewee=ANN, first="1", nobody="1").headers["location"].endswith("m=bad")
    launch_page = adm["adm"].get(f"/app/admin/cycles/{cid}/launch").text
    assert 'id="access-confirm"' in launch_page and "zzLOOSE" in launch_page
    launch_and_build(env, cid)
    assert post(adm["adm"], path, action="managers").status_code == 409
    with env.web() as conn:
        for sql in ("INSERT INTO cycle_hr_viewer VALUES (%s, 'k-hr')", "DELETE FROM cycle_protected_person WHERE cycle_id = %s",
                    "INSERT INTO cycle_protected_person VALUES (%s, 'k-eve')",
                    "UPDATE cycle SET access_confirmed_by = 'x' WHERE id = %s"):
            with pytest.raises(psycopg.errors.RaiseException):
                conn.execute(sql, (cid,))
    # nobody of HR: no score for anybody of HR, the person still gets their report
    assert adm["hr"].get(url(cid)).status_code == 403


def test_without_a_decision_nobody_receives_and_a_late_person_of_hr_is_protected(env):  # noqa: F811
    cid = draft(env)
    env.db.execute("UPDATE cycle SET access_confirmed_by = 'x', access_confirmed_at = now() WHERE id = %s", (cid,))
    env.db.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
    assert env.db.execute("SELECT count(*) AS n FROM report_recipient WHERE cycle_id = %s", (cid,)).fetchone()["n"] == 0
    env.db.execute("ALTER TABLE participant DISABLE TRIGGER participant_list_frozen")  # as the add-people function does
    env.db.execute("INSERT INTO participant (cycle_id, reviewer, reviewee, role, approved) VALUES (%s, %s, %s, 'self', true)",
                   (cid, mail("hr"), mail("hr")))
    assert env.db.execute("SELECT report_is_protected(%s, 'k-hr') AS y", (cid,)).fetchone()["y"]


def test_the_answer_form_says_who_reads(env):  # noqa: F811
    cid = built(env, viewers=(), chosen={**DIRECT, "ann": (True, ("eve", "exec"))})
    with env.web() as conn:
        assert repo_access.readers(conn, cid, ANN) == {"manager": True, "manager2": False, "named": 2, "hr": False}
    listed = draft(env)
    choose(env, listed, protected=("ann",))
    launch_and_build(env, listed)
    with env.web() as conn:  # the same about HR for everybody: a form never tells who is protected
        assert [repo_access.readers(conn, listed, mail(who))["hr"] for who in REVIEWED] == [True] * len(REVIEWED)


def test_a_new_draft_has_the_level_view_and_no_tips_and_a_copy_no_choices(env):  # noqa: F811
    from veilback.web import repo_copy, repo_cycles
    source = draft(env)
    choose(env, source, protected=("eve",))
    env.db.execute("UPDATE cycle SET hr_sees_comments = true WHERE id = %s", (source,))
    with env.web() as conn:
        new = repo_cycles.get_cycle(conn, repo_cycles.create_draft(conn, "TEST new " + uuid.uuid4().hex, mail("adm")))
        assert new["report_access_level"] == "view" and "tips" not in new["report_blocks"]
        copied = repo_copy.copy_cycle(conn, source, "TEST copy " + uuid.uuid4().hex, "reviewed", mail("adm"), 6, False)["id"]
        got = repo_cycles.get_cycle(conn, copied)
    assert got["hr_sees_comments"] is False
    assert env.db.execute("SELECT access_confirmed_by FROM cycle WHERE id = %s", (copied,)).fetchone()["access_confirmed_by"] is None
    for table in ("cycle_hr_viewer", "cycle_protected_person", "manager_recipient_choice", "report_recipient_named"):
        assert env.db.execute(f"SELECT count(*) AS n FROM {table} WHERE cycle_id = %s", (copied,)).fetchone()["n"] == 0, table


def send_all(env, monkeypatch, cid, now=None):  # noqa: F811
    """One pass of the sender -> {recipient: [(kind, text)]} of this cycle."""
    monkeypatch.setattr(notify_sender.wiring, "notifier", lambda: SimpleNamespace(blocked_errors=(), send_errors=()))
    cfg = {"webhook_url": "u", "mode": "live", "allowlist": [], "link": "https://s.test/app/", "secret": None, "dev_env": False}
    out: dict = {}

    def send(url, body, **kw):
        out.setdefault(body["recipient_email"], []).append((body["kind"], body["text"]))
        return SimpleNamespace(status="sent")

    with env.web() as conn:
        conn.execute("RESET ROLE")
        conn.execute("SET ROLE surveys_notify")
        now = now or datetime.now(timezone.utc)
        notify_sender.queue_events(conn, now)
        notify_sender.send_pending(conn, now, cfg, send)
    return out


def refused(conn, sql, *args):
    with pytest.raises(psycopg.errors.RaiseException):
        conn.execute(sql, args)


def test_nobody_names_themself_or_approves_their_own_choice(env):  # noqa: F811
    cid = draft(env)
    adm = browsers(app_of(env), "adm")["adm"]
    path = f"/app/admin/cycles/{cid}/access"
    assert post(adm, path, action="decide", reviewee=ANN, named="k-adm").headers["location"].endswith("m=self")
    assert post(adm, path, action="hr", nobody="1", approver="k-adm").headers["location"].endswith("m=name")
    page = adm.get(path).text
    approval = adm.get(f"/app/admin/cycles/{cid}/launch").text  # the approver is chosen on the launch checklist
    assert page.count('name="named_') == 4
    for lists in page.split('name="named_')[1:] + [approval.split('name="approver"')[1]]:  # not offered
        assert 'value="k-adm"' not in lists.split("</select>")[0]
    with env.web() as conn:
        refused(conn, "INSERT INTO report_recipient_named (cycle_id, reviewee, person_key, added_by) "
                      "VALUES (%s, %s, 'k-adm', %s)", cid, ANN, mail("adm"))
        refused(conn, "INSERT INTO report_recipient_named (cycle_id, reviewee, person_key) VALUES (%s, %s, 'k-adm')", cid, ANN)
        refused(conn, "INSERT INTO cycle_hr_viewer (cycle_id, person_key) VALUES (%s, 'k-hr')", cid)
        confirm = ("UPDATE cycle SET access_confirmed_by = %s, access_confirmed_person = %s, access_confirmed_actor = %s, "
                   "access_confirmed_at = now() WHERE id = %s")
        refused(conn, confirm, "Adm", "k-adm", mail("adm"), cid)
        refused(conn, confirm, "Owner Person", "k-exec", mail("adm"), cid)  # not the name of the directory
        refused(conn, confirm, "Exec", None, mail("adm"), cid)
    assert env.db.execute("SELECT count(*) AS n FROM report_recipient_named WHERE cycle_id = %s", (cid,)).fetchone()["n"] == 0
    # named by somebody else, the row stays when the person saves the rest of that line
    env.db.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_admin', 'k-boss')", (mail("boss"),))
    with env.web() as conn:
        assert repo_access.decide(conn, cid, ANN, False, False, ["k-adm"], False, mail("boss")) == "ok"
    assert post(adm, path, action="decide", reviewee=ANN, first="1", named="k-adm").headers["location"].endswith("m=ok")


def test_the_actor_on_the_hr_list_is_marked_and_the_journal_keeps_the_keys(env):  # noqa: F811
    hr_right(env, "adm")
    cid = draft(env)
    people = browsers(app_of(env), "adm", "boss")
    path = f"/app/admin/cycles/{cid}/access"
    assert "це ви" in people["adm"].get(path).text
    for data in ({"action": "managers"},  # every report has a recipient: the one-request approval asks for that
                 {"action": "hr", "viewer": ["k-adm", "k-hr"], "approver": "k-exec"},
                 {"action": "hr", "viewer": "k-adm", "approver": "k-eve"},
                 {"action": "decide", "reviewee": ANN, "named": ["k-eve", "k-exec"]},
                 {"action": "decide", "reviewee": ANN, "named": "k-eve"},
                 {"action": "protect", "person": "k-eve"}):
        assert post(people["adm"], path, **data).headers["location"].endswith("m=ok"), data
    assert "ви самі в цьому списку" in people["adm"].get(path).text
    launch = people["adm"].get(f"/app/admin/cycles/{cid}/launch").text
    assert "ви самі в цьому списку" in launch and "Eve" in launch.split('id="access-facts-named"')[1].split("</ul>")[0]
    rows = [r["detail"] for r in env.db.execute(
        "SELECT detail FROM cycle_audit WHERE cycle_id = %s ORDER BY id", (cid,)).fetchall()]
    for line in ("HR list of the reports: - -> k-adm, k-hr", "HR list of the reports: k-adm, k-hr -> k-adm",
                 "approver of the access choice: k-exec -> k-eve", "named recipients about k-ann: - -> k-eve, k-exec",
                 "named recipients about k-ann: k-eve, k-exec -> k-eve", "protected people added by hand: - -> k-eve"):
        assert line in rows, (line, rows)
    with env.web() as conn:
        assert repo_access.facts(conn, cid)["hr"] == [{"key": "k-adm", "name": "Adm", "self": True}]


def test_the_approver_gets_one_letter_with_the_choice_at_the_launch(env, monkeypatch):  # noqa: F811
    cid = draft(env)
    env.db.execute("UPDATE directory SET manager_email = %s WHERE work_email = %s", (mail("boss"), ANN))  # not the cycle's
    choose(env, cid, chosen={**DIRECT, "ann": (True, ()), "bob": (False, ("eve", "box")), "cat": (False, ("eve",))},
           protected=("ann",))
    exceptions = [{"person": "Ann", "manager": "Mgr"}]
    with env.web() as conn:
        assert repo_access.facts(conn, cid)["exceptions"] == exceptions  # the card, before the launch
    page = browsers(app_of(env), "adm")["adm"].get(f"/app/admin/cycles/{cid}/launch").text
    assert 'id="access-exceptions"' in page and "Ann: Mgr" in page
    assert mail("exec") not in send_all(env, monkeypatch, cid)  # nothing before the launch
    env.db.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
    env.db.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, 'launch', %s, 'x')", (cid, mail("adm")))
    sent = send_all(env, monkeypatch, cid)
    [(_, text)] = [m for m in sent[mail("exec")] if m[0] == notify.ACCESS_APPROVAL]
    for present in ("Запустив(ла): Adm", "- Hr", "- Eve: 2", "- Box: 1, звіт про: Bob", "Ann: Mgr"):
        assert present in text, (present, text)
    for absent in ("Cat", "Dan", "4.00"):
        assert absent not in text, absent
    assert mail("exec") not in send_all(env, monkeypatch, cid)  # one letter


def test_the_term_of_the_1_2_1_counts_from_the_opening_on_the_pages_as_in_the_letter(env, monkeypatch):  # noqa: F811
    cid = built(env)
    people = browsers(app_of(env), "hr")
    check(people["hr"], cid)
    assert mail("mgr") not in send_all(env, monkeypatch, cid)  # the mark alone tells and opens nothing
    with env.web() as conn:
        assert repo_one_to_one.for_manager(conn, mail("mgr")) == []
    release(people["hr"], cid)
    opened = env.db.execute("SELECT released_at FROM report WHERE cycle_id = %s AND reviewee = %s", (cid, ANN)).fetchone()
    with env.web() as conn:
        assert {r["reviewee"]: r["checked_at"] for r in repo_one_to_one.for_manager(conn, mail("mgr"))}[ANN] == opened["released_at"]
    assert notify.ONE_TO_ONE in {k for k, _ in send_all(env, monkeypatch, cid)[mail("mgr")]}


def test_one_letter_asks_to_confirm_and_archiving_says_how_many_reports_wait(env):  # noqa: F811
    link = "https://x.test/r"
    for lang, words in (("uk", "Підтвердьте, будь ласка, на сторінці звіту"), ("en", "Please confirm on the report page")):
        assert words in notify.render(notify.REPORT_RELEASED, "C", link, lang=lang, confirm=True)[1]
        assert words not in notify.render(notify.REPORT_RELEASED, "C", link, lang=lang)[1]
    cid = built(env)
    r = post(browsers(app_of(env), "adm")["adm"], f"/app/admin/cycles/{cid}/archive")
    assert r.status_code == 409 and "спершу відкрийте всі звіти" in r.text and "ще не відкрито" not in r.text  # off the HR list
    hr_right(env, "adm")
    with env.db.transaction():
        env.db.execute("SET LOCAL session_replication_role = replica")
        env.db.execute("INSERT INTO cycle_hr_viewer (cycle_id, person_key) VALUES (%s, 'k-adm')", (cid,))
    r = post(browsers(app_of(env), "adm")["adm"], f"/app/admin/cycles/{cid}/archive")
    assert r.status_code == 409 and f"ще не відкрито: {len(REVIEWED)}" in r.text


def test_a_system_person_is_not_offered_for_the_hr_list(env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("SURVEYS_SYSTEM_PEOPLE", mail("hr").upper())
    cid = draft(env)
    adm = browsers(app_of(env), "adm")["adm"]
    assert not re.search(r'value="k-hr"[^>]*>Бачить', adm.get(f"/app/admin/cycles/{cid}/access").text)
    with env.web() as conn:
        assert repo_access.save_hr_list(conn, cid, ["k-hr"], "k-exec", mail("adm")) == "noright"


def test_the_choices_of_a_cycle_are_closed_to_another_administrator_in_page_and_database(env):  # noqa: F811
    cid = draft(env)
    env.db.execute("INSERT INTO cycle_admin (cycle_id, person_key, owner, added_by) VALUES (%s, 'k-adm', true, '')", (cid,))
    env.db.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_admin', 'k-box')", (mail("box"),))
    other = browsers(app_of(env), "box")["box"]
    path, unknown = f"/app/admin/cycles/{cid}/access", f"/app/admin/cycles/{uuid.uuid4()}/access"
    for r, u in ((other.get(path), other.get(unknown)),
                 (post(other, path, action="hr", nobody="1", approver="k-exec"),
                  post(other, unknown, action="hr", nobody="1", approver="k-exec"))):
        assert (r.status_code, r.text) == (404, u.text)
    with env.web() as conn:
        for write in (lambda: repo_access.save_hr_list(conn, cid, [], "k-exec", mail("box")),
                      lambda: repo_access.save_hr_list(conn, cid, ["k-hr"], "k-exec", mail("box")),
                      lambda: repo_access.decide(conn, cid, ANN, False, False, ["k-eve"], False, mail("box"))):
            with pytest.raises(psycopg.errors.RaiseException, match="only an administrator of the cycle"):
                write()
    for table in ("cycle_hr_viewer", "report_recipient_named", "manager_recipient_choice"):
        assert env.db.execute(f"SELECT count(*) AS n FROM {table} WHERE cycle_id = %s", (cid,)).fetchone()["n"] == 0, table


def test_a_refused_launch_still_shows_who_sees_the_reports(env):  # noqa: F811
    cid = draft(env)
    page = post(browsers(app_of(env), "adm")["adm"], f"/app/admin/cycles/{cid}/launch", test_keys="1")
    assert page.status_code >= 400 and 'id="access-facts-hr"' in page.text and 'id="access-open"' in page.text


def test_a_named_recipient_gets_the_report_letter_and_no_1_2_1(env, monkeypatch):  # noqa: F811
    cid = built(env, chosen={**DIRECT, "ann": (True, ("eve",))})
    people = browsers(app_of(env), "hr")
    check(people["hr"], cid)
    release(people["hr"], cid)
    got = {who: {k for k, _ in letters} for who, letters in send_all(env, monkeypatch, cid).items()}
    assert notify.REPORT_RECEIVED in got[mail("eve")] and not got[mail("eve")] & set(notify.MANAGER_KINDS)
    assert notify.ONE_TO_ONE in got[mail("mgr")] and notify.REPORT_RECEIVED not in got[mail("mgr")]
