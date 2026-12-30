"""HR checks a finished report before anybody else gets it (migration 0120) and the 1-2-1 after it (0121): who reads what
in every state, and every refused step, by direct request and in the database. Real Postgres as `surveys_web`."""
import uuid
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import psycopg
import pytest

import report_addresses
from older_cycle import older_rules
from veilback.core import notify as n
from veilback.core import report_check as rc
from veilback.core.one_to_one import clean_link, due_date
from veilback.jobs import notify_sender
from veilback.web import repo_calibrate, repo_cycles, repo_heatmap, repo_manage, repo_one_to_one, repo_report
from sealed import opened, sealed
from test_surveys_archive import answer, app_of, browsers, post
from test_surveys_assistant import both_rules, rules, PG, REVIEWED, call, env, mail, payload  # noqa: F401 (env is a fixture)

needs_db = pytest.mark.skipif(not PG, reason="VEILBACK_TEST_PG_DSN not set")
ANN, BOB = mail("ann"), mail("bob")
TEXT = "zzGENERAL description"


@pytest.fixture(autouse=True)
def _older(request):
    """This file holds what a cycle launched before 0190 does; test_surveys_access.py holds the new rules."""
    if "env" not in request.fixturenames or ("rules" in request.fixturenames and request.getfixturevalue("rules")):
        yield
        return
    with older_rules(request.getfixturevalue("env").db):
        yield


# ---- pure

@pytest.fixture(autouse=True)
def _older(request):
    """These tests hold the check step, its letters and its 1-2-1 for cycles launched before the new rules (0190)."""
    if "env" not in request.fixturenames or ("rules" in request.fixturenames and request.getfixturevalue("rules")):
        yield
        return
    with older_rules(request.getfixturevalue("env").db):
        yield


def test_the_term_is_ten_working_days_and_a_link_is_http_only():
    assert due_date(date(2026, 1, 2)) == date(2026, 1, 16)  # a Friday
    assert due_date(date(2026, 1, 3)) == date(2026, 1, 16)  # a Saturday
    good = "https://notes.example.test/a?b=1#c"
    assert clean_link(f"  {good} ") == good and clean_link("HTTP://x.test/") == "HTTP://x.test/"
    for bad in ("", "javascript:alert(1)", "data:text/html,x", "//x.test", "https://", "https://a b", "https://u@x.test",
                "ftp://x.test", "https://x.test/" + "a" * 500, "https://x.test/\u202e", "http://[bad"):
        assert clean_link(bad) is None, bad


def test_a_topic_is_low_as_the_reader_sees_it():
    def figures(text):
        return {"average": {"shown": text is not None, **({"text": text} if text else {})}}

    view = {"sections": [{"name": "A", "head": figures("3.0"), "rows": [{"short": "a1", **figures("1.0")}]},
                         {"name": None, "head": None, "rows": [{"short": "b1", **figures("3.1")}, {"short": "b2", **figures("2.0")},
                                                               {"short": "b3", **figures(None)}]}]}
    assert rc.low_topics(view) == ["A", "b2"]
    assert rc.clean_summary(" \r\n ") is None and rc.clean_summary("a\r\nb") == "a\nb"
    with pytest.raises(ValueError):
        rc.clean_summary("x" * 4001)


# ---- the states

def built(env, **kw):
    cid = env.cycle("closed", steps=True, **kw)
    env.db.execute("INSERT INTO published_counts (cycle_id, destroyed) VALUES (%s, 8)", (cid,))
    return cid


def check(hr, cid, who=ANN, action="mark", summary=""):
    return post(hr, f"/app/reports/{cid}/{who}/check", action=action, summary=summary)


def bulk(hr, cid, *who):
    return post(hr, "/app/results/check", cycle=str(cid), reviewee=list(who))


def release(hr, cid, who=None):
    return post(hr, "/app/results/release", cycle=str(cid), **({"reviewee": who} if who else {"all": "1", "confirm": "1"}))


def state(env, cid, who=ANN):
    return env.db.execute("SELECT * FROM report WHERE cycle_id = %s AND reviewee = %s", (cid, who)).fetchone()


PAGES = ("ann", "mgr", "hr", "boss", "adm", "exec", "eve")
new_only = pytest.mark.parametrize("rules", [True], indirect=True, ids=["new"])


@both_rules
@needs_db
def test_who_reads_a_report_in_every_state(env):
    cid = built(env)
    app = app_of(env)
    people = browsers(app, *PAGES)
    keys = {who: env.connect_assistant(who) for who in ("ann", "mgr", "hr")}
    url, listed = f"/app/reports/{cid}/{ANN}", report_addresses.path(env.db, cid, ANN)
    nobody = f"/app/reports/{cid}/nobody@x.test"

    def seen():
        """who opens the page, finds the report in a list, downloads it, prints it, reads it through the assistant"""
        out = {}
        for who, browser in people.items():
            got = {"page": browser.get(url).status_code == 200}
            if not got["page"]:  # the same answer as for a report that does not exist
                assert answer(browser.get(url), listed.split("/")[-1]) == answer(
                    browser.get(nobody), report_addresses.key(env.db, cid, "nobody@x.test")), who
            got["list"] = listed in browser.get("/app/reports").text
            got["team"] = listed in browser.get("/app/team").text
            got["file"] = browser.get(url + "/export.csv").status_code == 200
            got["print"] = browser.get(url + "/print").status_code == 200
            got["share"] = post(browser, url + "/share", recipient=mail("eve")).status_code == 303
            out[who] = {k for k, v in got.items() if v}
        tools = {"ann": ("my_report", {}), "mgr": ("team_report", {"person": ANN}), "hr": ("report", {"person": ANN})}
        for who, (tool, args) in tools.items():
            if call(app, keys[who], tool, cycle=str(cid), **args)[0] is not None:
                out[who].add("assistant")
        for who, tool in (("ann", "my_reports"), ("mgr", "team_reports")):
            assert (str(cid) in call(app, keys[who], tool)[1]) == ("assistant" in out[who]), (who, tool)
        return out

    none = {who: set() for who in people}
    new = env.new_rules  # HR reads from the cycle's own list, the check opens nothing to managers, no file, no passing on
    hr_before = {"page", "list"} if new else {"page"}
    assert seen() == {**none, "hr": hr_before}
    for who in ("ann", "mgr", "eve", "adm"):  # nor does a page say that something is there
        assert str(cid) not in people[who].get("/app/team").text + people[who].get("/app/reports").text, who

    assert check(people["hr"], cid).status_code == 303
    assert seen() == {**none, "hr": hr_before, "mgr": set() if new else {"page", "list", "team"}}
    assert people["mgr"].get(f"/app/reports/{cid}/{BOB}").status_code == 403  # the others wait for their own mark

    assert check(people["hr"], cid, action="unmark").status_code == 303
    assert seen() == {**none, "hr": hr_before}
    assert state(env, cid)["access_manager_person"] is None

    assert check(people["hr"], cid).status_code == 303 and release(people["hr"], cid, ANN).status_code == 303
    everything = {"page", "list", "file", "print", "assistant"}
    released = {"hr": everything, "mgr": everything | {"team", "share"}, "ann": everything | {"share"}}
    if new:  # an assistant answers only about the own report
        released = {"hr": hr_before, "mgr": {"page", "list", "team", "print"}, "ann": {"page", "list", "print", "assistant"}}
    assert seen() == {**none, **released}
    assert check(people["hr"], cid, action="unmark").status_code == 404  # nothing is taken back
    assert state(env, cid)["checked_at"] is not None


@both_rules
@needs_db
def test_the_whole_cycle_screens_wait_for_the_last_report(env):
    cid = built(env)
    people = browsers(app_of(env), "hr", "exec")
    hr = people["hr"]
    pages = [("hr", f"/app/heatmap?cycle={cid}"), ("exec", f"/app/heatmap?tab=sum&cycle={cid}"),
             ("hr", f"/app/heatmap?tab=nb&cycle={cid}")]
    file = f"/app/results/export.csv?cycle={cid}"

    def shown():
        with env.web() as conn:
            found = (repo_heatmap.latest_cycle(conn, cid), repo_heatmap.load(conn, cid)[1], repo_heatmap.load_nine(conn, cid),
                     repo_report.team_reports(conn, cid, ANN, mail("hr"), True))
        assert len({bool(x) for x in found}) == 1
        return bool(found[0]), hr.get(file).status_code

    assert release(hr, cid).status_code == 303 and state(env, cid)["released_at"] is None  # nothing checked: nothing opens
    assert bulk(hr, cid, ANN, BOB, mail("cat")).status_code == 303
    page = hr.get(release(hr, cid).headers["location"]).text
    left = page.split('id="not-opened"')[1].split("</div>")[0]
    assert "Перевірено: 3 з 4" in page and "Dan" in left and "Ann" not in left
    assert env.db.execute("SELECT status FROM cycle WHERE id = %s", (cid,)).fetchone()["status"] == "closed"
    assert state(env, cid)["released_at"] and state(env, cid, mail("dan"))["released_at"] is None
    assert shown() == (False, 403)
    assert release(hr, cid, mail("dan")).status_code == 409
    assert check(hr, cid, mail("dan")).status_code == 303 and release(hr, cid).status_code == 303
    assert env.db.execute("SELECT status FROM cycle WHERE id = %s", (cid,)).fetchone()["status"] == "released"
    assert shown() == (True, 200)
    assert all(people[who].get(path).status_code == 200 for who, path in pages)


@both_rules
@needs_db
def test_only_hr_checks_and_nobody_their_own(env):
    cid = built(env)
    env.db.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_hr', 'k-ann')", (ANN,))
    people = browsers(app_of(env), "adm", "mgr", "exec", "ann", "hr")
    for who in ("adm", "mgr", "exec"):
        assert check(people[who], cid).status_code == bulk(people[who], cid, ANN).status_code == 403, who
        assert release(people[who], cid, ANN).status_code == 403
    ann, url = people["ann"], f"/app/reports/{cid}/{ANN}"
    new = env.new_rules
    closed = 403 if new else 404  # there the HR right is no relation to a report: the answer of a stranger
    assert ann.get(url).status_code == closed and check(ann, cid).status_code == closed
    if new:  # off the HR list: no report by name, whoever it is about; all together never marks one's own
        assert bulk(ann, cid, ANN).status_code == bulk(ann, cid, BOB).status_code == 403
        assert "left" not in post(ann, "/app/results/check", cycle=str(cid), all="1").headers["location"]
        assert state(env, cid, BOB)["checked_at"]
    else:
        assert "left=1" in bulk(ann, cid, ANN).headers["location"]
    assert state(env, cid)["checked_at"] is None
    # the right itself works; in a new cycle only for whom the cycle's HR list names, which ann is not on
    assert ann.get(f"/app/reports/{cid}/{BOB}").status_code == (403 if new else 200)
    page = ann.get(f"/app/results?tab=rel&cycle={cid}").text
    if new:
        assert 'id="report-unsaid"' in page and "<td>Ann" not in page
    else:
        row = page.split("<td>Ann")[1].split("</tr>")[0]
        assert "Звіт про вас" in row and f"/app/reports/{cid}/" not in row
    scores = ann.get(f"/app/results?tab=cal&cycle={cid}").text
    if new:  # no table of scores by person at all
        assert "<b>Ann</b>" not in scores and "<b>Bob</b>" not in scores
    else:
        assert "4.0" not in scores.split("<b>Ann</b>")[1].split("</tr>")[0]
        assert "4.1" in scores.split("<b>Bob</b>")[1].split("</tr>")[0]
    assert check(people["hr"], cid).status_code == 303
    assert ann.get(url).status_code == closed  # checked, still not open to her
    with pytest.raises(psycopg.errors.RaiseException):  # the database says the same
        env.db.execute("UPDATE report SET checked_at = now(), checked_by = %s WHERE cycle_id = %s AND reviewee = %s", (BOB, cid, BOB))
    # an administrator sees the states in an older cycle, no reading link and nothing made from an answer
    listed = people["adm"].get(f"/app/results?tab=rel&cycle={cid}").text
    assert ("Чекає перевірки" in listed) is not new and "bulk-check" not in listed
    assert "/app/reports/" not in listed.split('id="report-unsaid"' if new else 'id="report-check"')[1]


@both_rules
@needs_db
def test_a_low_report_is_highlighted_and_marked_only_one_by_one(env):
    cid = built(env)
    low = payload(0)
    low["questions"][0]["average"]["mean"] = 3.0
    env.db.execute("UPDATE report SET payload = %s WHERE cycle_id = %s AND reviewee = %s", (sealed(env.db, cid, ANN, low), cid, ANN))
    hr = browsers(app_of(env), "hr")["hr"]
    page = hr.get(f"/app/results?tab=rel&cycle={cid}").text
    row = page.split('class="low-score"')
    if env.new_rules:  # 0.1.24 (SHR-7): HR of the list sees which report is low and still marks all together
        assert len(row) == 2 and 'form="bulk-check"' in row[1].split("</tr>")[0] and page.count('form="bulk-check"') == 4
        assert bulk(hr, cid, ANN, BOB, "nobody@x.test").headers["location"].endswith("marked=2&left=1")
        return
    assert len(row) == 2 and "Ann" in row[1].split("</tr>")[0] and 'type="checkbox"' not in row[1].split("</tr>")[0]
    assert page.count('form="bulk-check"') == 3
    assert bulk(hr, cid, ANN, BOB, "nobody@x.test").headers["location"].endswith("marked=1&left=2")
    assert state(env, cid)["checked_at"] is None and state(env, cid, BOB)["checked_at"]
    assert bulk(hr, cid).status_code == 400
    assert check(hr, cid).status_code == 303 and state(env, cid)["checked_at"]


@new_only
@pytest.mark.usefixtures("rules")
@needs_db
def test_a_new_cycle_takes_no_general_description(env):
    cid = built(env)
    hr = browsers(app_of(env), "hr")["hr"]
    assert 'name="summary"' not in hr.get(f"/app/reports/{cid}/{ANN}").text
    assert check(hr, cid, action="save", summary=TEXT).status_code == 400
    assert state(env, cid)["summary"] is None and state(env, cid)["checked_at"] is None


@needs_db
def test_the_general_description_is_optional_encrypted_and_final_with_the_mark(env):
    cid = built(env, view="summary", hr=False)
    app = app_of(env)
    people = browsers(app, "hr", "mgr", "ann", "eve")
    hr, url = people["hr"], f"/app/reports/{cid}/{ANN}"
    page = hr.get(url).text
    assert not [w for w in ("zzSELF", "zzMANAGER", "zzPEER") if w in page]  # HR reads by the rules of after publication
    assert check(hr, cid, action="save", summary=TEXT).status_code == 303
    stored = state(env, cid)["summary"]
    assert TEXT not in str(stored) and opened(env.db, cid, ANN, stored, "summary") == TEXT
    assert people["mgr"].get(url).status_code == people["ann"].get(url).status_code == 403
    assert check(hr, cid, action="save", summary="x" * 4001).status_code == 400
    assert check(hr, cid, summary=TEXT).status_code == 303
    assert check(hr, cid, action="save", summary="other").status_code == check(hr, cid, summary="").status_code == 409
    assert release(hr, cid, ANN).status_code == 303
    for who in ("hr", "mgr", "ann"):
        assert TEXT in people[who].get(url).text and TEXT in people[who].get(url + "/print").text, who
    assert TEXT in people["ann"].get(url + "/export.csv").text
    assert post(people["ann"], url + "/share", recipient=mail("eve")).status_code == 303
    share = env.db.execute("SELECT id FROM report_share").fetchone()["id"]
    shared = people["eve"].get(f"/app/shared/{share}")
    assert shared.status_code == 200 and TEXT not in shared.text
    assert TEXT not in call(app, env.connect_assistant("ann"), "my_report", cycle=str(cid))[1]
    assert check(hr, cid, BOB).status_code == 303 and release(hr, cid, BOB).status_code == 303  # empty: no block
    assert "report-summary" not in hr.get(f"/app/reports/{cid}/{BOB}").text and "report-summary" in hr.get(url).text
    log = [r["detail"] for r in env.db.execute("SELECT detail FROM cycle_audit WHERE action IN "
                                               "('report_check', 'report_uncheck', 'report_text')").fetchall()]
    assert log and not [d for d in log if TEXT in d or "@" in d]


@both_rules
@needs_db
def test_the_database_keeps_the_order_of_the_steps(env):
    cid, old = built(env), env.cycle("closed", new_rules=False)

    def refused(sql, *args):
        with env.web() as conn, pytest.raises(psycopg.Error) as err:
            conn.execute(sql, args)
        return err.value.sqlstate

    where = " WHERE cycle_id = %s AND reviewee = %s"
    mark = "UPDATE report SET checked_at = now(), checked_by = 'hr@x.test'"
    assert refused("UPDATE report SET released_at = now()" + where, cid, ANN) == "P0001"
    assert refused(mark + ", released_at = now()" + where, cid, ANN) == "P0001"
    assert refused(mark + where, old, ANN) == "P0001"  # no such step
    # plain text is never stored; a new cycle takes no description at all
    assert refused("UPDATE report SET summary = '{\"a\": 1}'" + where, cid, ANN) == ("P0001" if env.new_rules else "23514")
    assert refused("UPDATE cycle SET report_check = false WHERE id = %s", cid) == "P0001"
    assert refused("UPDATE cycle SET ack_enabled = false WHERE id = %s", cid) == "P0001"
    assert refused("UPDATE cycle SET status = 'released' WHERE id = %s", cid) == "P0001"
    assert refused("UPDATE report SET access_manager_person = 'k-eve'" + where, cid, ANN) == "42501"
    assert refused("INSERT INTO one_to_one (cycle_id, reviewee) VALUES (%s, %s)", cid, ANN) == "42501"
    with env.web() as conn:
        assert repo_calibrate.get_cycle(conn, old)["report_check"] is False
        with pytest.raises(repo_calibrate.NotChecked):
            repo_calibrate.release(conn, cid, mail("hr"), ANN)
        conn.execute(mark + where, (cid, ANN))
        if env.new_rules:  # a new cycle: no score is changed by hand, not by the database either
            with pytest.raises(psycopg.errors.RaiseException):
                conn.execute("UPDATE report SET calibrated = %s" + where, (sealed(env.db, cid, ANN, 4.2, "calibrated"), cid, ANN))
            return
        conn.execute("UPDATE report SET calibrated = %s, calibration_reason = %s" + where,
                     (sealed(env.db, cid, ANN, 4.2, "calibrated"), sealed(env.db, cid, ANN, "r", "calibration_reason"), cid, ANN))
    assert state(env, cid)["checked_at"] is None  # a changed score is checked again


@needs_db
def test_a_cycle_launched_before_keeps_one_publication(env):
    cid = env.cycle("closed")
    people = browsers(app_of(env), "hr", "mgr", "ann")
    url = f"/app/reports/{cid}/{ANN}"
    assert people["hr"].get(url).status_code == 404 and check(people["hr"], cid).status_code == 409
    page = people["hr"].get(f"/app/results?tab=rel&cycle={cid}").text
    assert "report-check" not in page and "Опублікувати весь цикл" in page
    assert release(people["hr"], cid, ANN).status_code == 303
    for who in people:
        got = people[who].get(url)
        assert got.status_code == 200 and "one-to-one" not in got.text and "report-review" not in got.text, who
    assert post(people["mgr"], url + "/meeting-link", link="https://x.test/").status_code == 403


@both_rules
@needs_db
def test_confirming_the_reading_is_asked_only_where_the_draft_says_so(env):
    draft, cid = env.cycle("draft"), built(env)
    people = browsers(app_of(env), "adm", "hr", "ann")
    path = f"/app/admin/cycles/{draft}/report-blocks"
    assert 'name="ack" value="1" checked' in " ".join(people["adm"].get(path).text.split())
    assert post(people["adm"], path, ack="1").status_code == post(people["adm"], path).status_code == 303
    assert env.db.execute("SELECT ack_enabled AS a FROM cycle WHERE id = %s", (draft,)).fetchone()["a"] is False
    assert post(people["hr"], path, ack="1").status_code == 403
    assert post(people["adm"], f"/app/admin/cycles/{cid}/report-blocks").status_code == 409  # launched
    env.db.execute("ALTER TABLE cycle DISABLE TRIGGER cycle_report_check_at_launch")
    env.db.execute("UPDATE cycle SET ack_enabled = false WHERE id = %s", (cid,))
    env.db.execute("ALTER TABLE cycle ENABLE TRIGGER cycle_report_check_at_launch")
    check(people["hr"], cid)
    release(people["hr"], cid, ANN)
    url = f"/app/reports/{cid}/{ANN}"
    page = people["ann"].get(url).text
    assert "/ack" not in page and "ack-status" not in page
    post(people["ann"], url + "/ack")
    assert state(env, cid)["acknowledged_at"] is None


@both_rules
@needs_db
def test_the_comparison_takes_only_an_earlier_report_that_is_open(env):
    old, new = built(env), built(env)
    env.db.execute("UPDATE cycle SET launched_at = now() - interval '1 year' WHERE id = %s", (old,))
    people = browsers(app_of(env), "hr", "ann")
    hr = people["hr"]
    url = f"/app/reports/{new}/{ANN}"
    check(hr, old)
    if not env.new_rules:
        assert 'id="trend"' not in hr.get(url).text
        release(hr, old, ANN)
        assert 'id="trend"' in hr.get(url).text  # HR reads what the person will read
        return
    check(hr, new)
    release(hr, new, ANN)
    assert 'id="trend"' not in people["ann"].get(url).text  # the earlier one is not open yet
    release(hr, old, ANN)
    assert 'id="trend"' in people["ann"].get(url).text
    assert 'id="trend"' not in hr.get(url).text  # the HR right is no way to an earlier report of a new cycle


@both_rules
@needs_db
def test_a_person_who_left_before_the_mark_is_read_by_hr_only(env):
    cid = built(env)
    people = browsers(app_of(env), "hr", "mgr")
    env.db.execute("DELETE FROM directory WHERE person_key = 'k-ann'")
    url = f"/app/reports/{cid}/{ANN}"
    assert people["hr"].get(url).status_code == 200 and check(people["hr"], cid).status_code == 303
    assert people["mgr"].get(url).status_code == 403 and release(people["hr"], cid, ANN).status_code == 303
    assert people["mgr"].get(url).status_code == 403 and state(env, cid)["reviewee_left"]


# ---- the 1-2-1

LINK = "https://notes.example.test/summary"


@new_only
@pytest.mark.usefixtures("rules")
@needs_db
def test_in_a_new_cycle_the_link_is_the_direct_managers_and_from_the_opening(env):
    cid = built(env)
    env.db.execute("INSERT INTO report_recipient (cycle_id, reviewee, role, person_key) VALUES (%s, %s, 'manager2', 'k-boss')",
                   (cid, ANN))
    people = browsers(app_of(env), "hr", "mgr", "ann", "boss", "adm", "eve")
    url = f"/app/reports/{cid}/{ANN}"

    def link(who):
        return post(people[who], url + "/meeting-link", link=LINK).status_code

    def confirm(who):
        return post(people[who], url + "/meeting-confirm").status_code

    check(people["hr"], cid)
    assert {link(w) for w in people} == {confirm(w) for w in people} == {403}  # checked is not opened
    release(people["hr"], cid, ANN)
    assert [link(w) for w in ("hr", "ann", "boss", "adm", "eve")] == [403] * 5  # not the second manager either
    assert link("mgr") == 303
    assert f'href="{LINK}"' in people["hr"].get(f"/app/results?tab=rel&cycle={cid}").text  # 0.1.24 (FUP-2)
    assert [confirm(w) for w in ("mgr", "hr", "boss")] == [403] * 3 and confirm("ann") == 303


@new_only
@pytest.mark.usefixtures("rules")
@needs_db
def test_in_a_new_cycle_the_1_2_1_letter_waits_for_the_opening(env, monkeypatch):
    cid = built(env)
    hr = browsers(app_of(env), "hr")["hr"]
    run, now = mailer(env, monkeypatch), datetime.now(timezone.utc)
    bulk(hr, cid, ANN, BOB)
    assert run(now)[0] == []  # checked: nobody can read yet, so no meeting and no letter
    release(hr, cid, ANN)
    got, sent = run(now)
    assert got == [(n.ONE_TO_ONE, mail("mgr")), (n.REPORT_RELEASED, ANN)] and run(now)[0] == []
    letter = next(p for p in sent if p["kind"] == n.ONE_TO_ONE)
    assert "Ann" not in letter["text"] and LINK not in letter["text"]
    release(hr, cid, BOB)  # opened the same day, after the letter: not today's, and not lost
    assert run(now)[0] == [(n.REPORT_RELEASED, BOB)]
    later = now + timedelta(days=1)
    while not n.is_workday(later.astimezone(n.KYIV).date()):
        later += timedelta(days=1)
    assert run(later)[0] == [(n.ONE_TO_ONE, mail("mgr"))]  # after a weekend too: counted from the opening
    assert run(later)[0] == [] and run(later + timedelta(days=4))[0] == []  # one letter, not one a day


@needs_db
def test_the_link_is_the_managers_and_the_confirmation_the_persons(env):
    cid = built(env)
    people = browsers(app_of(env), "hr", "mgr", "ann", "boss", "adm", "eve")
    hr, mgr, ann = people["hr"], people["mgr"], people["ann"]
    url = f"/app/reports/{cid}/{ANN}"

    def link(who, address=LINK, **kw):
        return post(people[who], url + "/meeting-link", link=address, **kw).status_code

    def confirm(who):
        return post(people[who], url + "/meeting-confirm").status_code

    assert {link(w) for w in people} == {confirm(w) for w in people} == {403}  # not checked yet: like no report at all
    check(hr, cid)
    assert [link(w) for w in ("hr", "ann", "boss", "adm", "eve")] == [403] * 5
    assert link("mgr", "javascript:alert(1)") == link("mgr", "") == 400
    saved = post(mgr, url + "/meeting-link", link=LINK, back="team")
    assert saved.status_code == 303 and LINK in mgr.get("/app/team").text
    team = mgr.get(saved.headers["location"]).text
    assert "Посилання збережено" in team and "Проведіть зустріч протягом 10 робочих днів" in team
    assert "Посилання збережено" in mgr.get(url + "?meeting=saved").text and "Посилання збережено" not in mgr.get(url).text
    assert confirm("ann") == confirm("mgr") == 403  # her report is not open to her yet
    page = hr.get(f"/app/results?tab=rel&cycle={cid}").text
    assert LINK in page and "Звіт ще не відкрито працівнику" in page and "листа ще не було" in page
    assert LINK not in people["adm"].get(f"/app/results?tab=rel&cycle={cid}").text
    release(hr, cid, ANN)
    assert LINK not in ann.get(url).text and "Посилання на підсумок зустрічі вже додано" in ann.get(url).text
    assert confirm("mgr") == confirm("hr") == 403 and confirm("ann") == confirm("ann") == 303
    assert "Проведено" in hr.get(f"/app/results?tab=rel&cycle={cid}").text
    assert env.db.execute("SELECT count(*) AS n FROM cycle_audit WHERE action = 'one_to_one'").fetchone()["n"] == 2


@needs_db
def test_either_of_two_managers_may_add_the_link(env):
    cid = built(env)
    env.db.execute("INSERT INTO report_recipient (cycle_id, reviewee, role, person_key) VALUES (%s, %s, 'manager2', 'k-boss')",
                   (cid, ANN))
    people = browsers(app_of(env), "hr", "mgr", "boss")
    check(people["hr"], cid)
    path = f"/app/reports/{cid}/{ANN}/meeting-link"
    assert post(people["boss"], path, link=LINK).status_code == post(people["mgr"], path, link=LINK + "2").status_code == 303
    with env.web() as conn:
        assert repo_one_to_one.of_report(conn, cid, ANN)["link"] == LINK + "2"
        assert repo_one_to_one.for_cycle(conn, cid)[ANN]["managers"] == "Boss, Mgr"


def mailer(env, monkeypatch):
    monkeypatch.setattr(notify_sender.wiring, "notifier",
                        lambda: SimpleNamespace(send=None, blocked_errors=(), send_errors=()))
    config = {"webhook_url": "https://x.test", "mode": "live", "allowlist": [], "link": "https://s/app/", "secret": "s",
              "dev_env": False, "share_links": False}

    def run(now, send=True):
        sent = []
        with env.web() as conn:
            conn.execute("RESET ROLE")
            conn.execute("SET ROLE surveys_notify")
            notify_sender.queue_events(conn, now)
            if send:
                notify_sender.send_pending(conn, now, config,
                                           send=lambda url, p, **kw: sent.append(p) or SimpleNamespace(status="sent"))
        kinds = (*n.MANAGER_KINDS, n.REPORT_RELEASED)
        return sorted((p["kind"], p["recipient_email"]) for p in sent if p["kind"] in kinds), sent
    return run


@needs_db
def test_one_letter_per_manager_and_one_reminder_while_a_link_is_missing(env, monkeypatch):
    cid = built(env)
    hr = browsers(app_of(env), "hr")["hr"]
    run, now = mailer(env, monkeypatch), datetime.now(timezone.utc)
    assert run(now)[0] == []
    bulk(hr, cid, ANN, BOB)
    got, sent = run(now)
    assert got == [(n.ONE_TO_ONE, mail("mgr"))]
    letter = next(p for p in sent if p["kind"] == n.ONE_TO_ONE)
    assert letter["link"].endswith("/app/team#one-to-one") and "Ann" not in letter["text"] and "Bob" not in letter["text"]
    bulk(hr, cid, mail("cat"))
    assert run(now)[0] == [(n.ONE_TO_ONE, mail("boss"))] and run(now)[0] == []
    release(hr, cid, ANN)
    assert run(now)[0] == [(n.REPORT_RELEASED, ANN)]
    with env.web() as conn:  # one of the manager's two people, and the boss's only one
        assert repo_one_to_one.add_link(conn, mail("mgr"), cid, ANN, LINK)
        assert repo_one_to_one.add_link(conn, mail("boss"), cid, mail("cat"), LINK)
    due = due_date(env.db.execute("SELECT DISTINCT sent_on FROM one_to_one_notice").fetchone()["sent_on"])

    def at(day, hour=11):
        return datetime(day.year, day.month, day.day, hour, tzinfo=n.KYIV)

    after = due + timedelta(days=1)
    while not n.is_workday(after):
        after += timedelta(days=1)
    assert run(at(due))[0] == run(at(after, 9))[0] == []
    assert due.strftime("%d.%m.%Y") in hr.get(f"/app/results?tab=rel&cycle={cid}").text
    assert run(at(after))[0] == [(n.ONE_TO_ONE_LATE, mail("mgr"))] and run(at(after))[0] == []


@needs_db
def test_no_letter_about_a_mark_that_was_taken_back_and_no_late_backlog(env, monkeypatch):
    cid = built(env)
    hr = browsers(app_of(env), "hr")["hr"]
    run, now = mailer(env, monkeypatch), datetime.now(timezone.utc)
    check(hr, cid)
    run(now, send=False)
    check(hr, cid, action="unmark")
    assert run(now)[0] == [] and env.db.execute("SELECT count(*) AS n FROM one_to_one_notice").fetchone()["n"] == 0
    check(hr, cid)
    assert run(now)[0] == [(n.ONE_TO_ONE, mail("mgr"))]
    late = due_date(env.db.execute("SELECT sent_on FROM one_to_one_notice").fetchone()["sent_on"]) + timedelta(days=20)
    while not n.is_workday(late):
        late += timedelta(days=1)
    assert run(datetime(late.year, late.month, late.day, 11, tzinfo=n.KYIV))[0] == []
    other = built(env)
    env.db.execute("UPDATE report SET checked_at = now() - interval '5 days', checked_by = %s WHERE cycle_id = %s",
                   (mail("hr"), other))
    assert run(now)[0] == []  # mail switched on later sends no backlog
    with env.web() as conn:
        conn.execute("RESET ROLE")
        conn.execute("SET ROLE surveys_notify")
        for column in ("link", "link_by", "confirmed_at"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(f"SELECT {column} FROM one_to_one")


@both_rules
@needs_db
def test_closed_access_closes_the_new_ways_in_too(env):
    cid = built(env)
    people = browsers(app_of(env), "hr", "mgr", "ann")
    bulk(people["hr"], cid, *map(mail, REVIEWED))
    release(people["hr"], cid)
    assert "one-to-one" in people["mgr"].get("/app/team").text
    with env.web() as conn:
        assert repo_manage.set_access_closed(conn, cid, "adm@x.test", True, "why") == "ok"
    assert "one-to-one" not in people["mgr"].get("/app/team").text
    path = f"/app/reports/{cid}/{ANN}"
    assert post(people["mgr"], path + "/meeting-link", link=LINK).status_code == 403
    assert post(people["ann"], path + "/meeting-confirm").status_code == 403
    assert check(people["hr"], cid).status_code == check(people["hr"], uuid.uuid4()).status_code == 404
