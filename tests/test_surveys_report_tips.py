"""Recommendations in a report (0165): the drafts HR gets, who may change them in which state, who reads them, and every
refused step, by direct request and in the database. Real Postgres as `surveys_web`."""
import contextlib
import datetime
import json
import uuid

import psycopg
import pytest

from older_cycle import older_rules
from veilback.core import report_tips as rt
from veilback.web import repo_cycles, repo_report_tips, repo_tip_library
from sealed import opened, sealed
from test_surveys_archive import app_of, browsers, post
from test_surveys_assistant import both_rules, rules, PG, call, env, mail, payload  # noqa: F401 (env is a fixture)
from test_surveys_report_check import BOB, built, bulk, check, release, state

needs_db = pytest.mark.skipif(not PG, reason="VEILBACK_TEST_PG_DSN not set")
ANN = mail("ann")
TEAM, FOCUS = "c:команда", "c:фокус"
LIBRARY, OWN, CHANGED = "zzLIBRARY one\nzzSECOND line", "zzOWN words", "zzCHANGED by manager"


@pytest.fixture(autouse=True)
def _older(request):
    """This file holds what a cycle launched before 0190 does; test_surveys_access.py holds the new rules."""
    if "env" not in request.fixturenames or ("rules" in request.fixturenames and request.getfixturevalue("rules")):
        yield
        return
    with older_rules(request.getfixturevalue("env").db):
        yield


# ---- pure

def view_of(*topics):
    """(competency, average text, manager text or None = hidden)"""
    sections = []
    for name, average, manager in topics:
        row = {"average": {"shown": average is not None, "text": average, "mean": 9.0},
               "cells": {"self": {"shown": False}, "manager": {"shown": manager is not None, "text": manager, "mean": 9.0}}}
        sections.append({"name": name, "head": row, "rows": []} if name
                        else {"name": None, "head": None, "rows": [{"text": "Q long", "short": "Q", **row}]})
    return {"sections": sections}


def item(name, group="any", role="any"):
    return {"id": name, "competency": "Команда", "score_from": 1, "score_to": 3, "person_role": role, "low_group": group,
            "text_uk": name, "text_en": name + " en", "state": "approved", "approved_at": datetime.datetime(2026, 1, 1)}


def test_the_form_has_the_low_topics_as_the_reader_sees_them():
    view = view_of(("Команда", "3.0", "3.0"), ("Фокус", "2.0", None), ("Інше", "3.1", "1.0"), ("Ще", None, "1.0"), (None, "1.0", None))
    got = rt.fields(view, None, [item("any"), item("by manager", "manager")])
    assert [(f["key"], f["text"], f["state"], f["known"]) for f in got] == [
        (TEAM, "by manager", rt.DRAFT, True), (FOCUS, "", rt.NO_MATCH, False), ("q:Q long", "", rt.NO_MATCH, False),
        (rt.GENERAL, "", rt.EMPTY, False)]
    hidden = view_of(("Команда", "3.0", None))
    assert rt.fields(hidden, None, [item("by manager", "manager")])[0]["state"] == rt.NO_MATCH  # a hidden group says nothing
    lead = [item("any"), item("lead", role="manager")]
    assert [rt.fields(hidden, None, lead, role, "en")[0]["text"] for role in ("employee", "manager")] == ["any en", "lead en"]
    # what is stored wins over the library, a cleared field too; without a library nothing is offered
    stored_ = [{"key": TEAM, "title": "Команда", "text": ""}, {"key": "c:gone", "title": "Gone", "text": "kept"}]
    got = rt.fields(view, stored_, [item("any")])
    assert [(f["key"], f["text"]) for f in got if f["known"]] == [(TEAM, ""), ("c:gone", "kept")]
    assert not any(f["text"] for f in rt.fields(view, None))


def test_what_is_stored_from_a_posted_form():
    form = rt.fields(view_of(("Команда", "2.0", None), ("Фокус", "2.0", None)), None, [item("any")])

    def store(typed, known=(TEAM,), stored_=None):
        return [(e["key"], e["text"]) for e in rt.posted(form, stored_, list(typed), list(typed.values()), known)]

    assert store({TEAM: " a\r\nb \x00", FOCUS: " ", rt.GENERAL: ""}) == [(TEAM, "a\nb")]
    assert store({TEAM: "", FOCUS: ""}) == [(TEAM, "")]  # taken out on purpose; nothing was offered for the other one
    assert store({FOCUS: "x"}, stored_=[{"key": TEAM, "title": "Команда", "text": "old"}]) == [(TEAM, "old"), (FOCUS, "x")]
    for bad in (([TEAM], []), ([TEAM, TEAM], ["a", "b"]), (["c:other"], ["a"])):
        with pytest.raises(KeyError):
            rt.posted(form, None, *bad, [])
    with pytest.raises(ValueError):
        store({TEAM: "x" * 2001})
    assert rt.shown([{"key": TEAM, "title": "T", "text": "a\n\n b"}, {"key": FOCUS, "title": "F", "text": ""}]) == [
        {"title": "T", "lines": ["a", "b"]}]


# ---- the states

@contextlib.contextmanager
def as_owner(env):
    """A state no application role can make: the owner writes past the triggers of a launched cycle."""
    env.db.execute("SET session_replication_role = replica")
    yield env.db
    env.db.execute("SET session_replication_role = origin")


def library(env, text=LIBRARY):
    with env.web() as conn:
        made = repo_tip_library.create(conn, {"competency": "команда", "score_from": 1, "score_to": 3, "person_role": "any",
                                              "low_group": "any", "text_uk": text, "text_en": ""}, mail("hr"))
        assert repo_tip_library.step(conn, made, 1, "approve", mail("hr")) == "ok"
    return made


def low_cycle(env, steps=True):
    """Ann's report: «Команда» 2.5 and «Фокус» 2.0; the others have no low topic."""
    with older_rules(env.db):  # HR reads single comments here: a cycle from before the summaries
        cid = built(env) if steps else env.cycle("closed")
    with as_owner(env) as db:
        db.execute("UPDATE cycle_question SET competency = 'Команда' WHERE cycle_id = %s", (cid,))
        db.execute("INSERT INTO cycle_question (cycle_id, question_id, position, text, competency) "
                   "VALUES (%s, 'q3', 3, 'Third', 'Фокус')", (cid,))
    low = payload(0)
    low["questions"][0]["average"]["mean"] = 2.5
    low["questions"].append({"question": "q3", "groups": low["questions"][0]["groups"],
                             "average": {"shown": True, "mean": 2.0, "n": 5}})
    env.db.execute("UPDATE report SET payload = %s WHERE cycle_id = %s AND reviewee = %s", (sealed(env.db, cid, ANN, low), cid, ANN))
    return cid


def version(env, cid, who=ANN):
    row = env.db.execute("SELECT version FROM report_recommendation WHERE cycle_id = %s AND reviewee = %s", (cid, who)).fetchone()
    return row["version"] if row else 0


def fields(env, cid, v=None, who=ANN, **typed):
    texts = {TEAM: typed.get("team", LIBRARY), FOCUS: typed.get("focus", ""), rt.GENERAL: typed.get("general", "")}
    if who != ANN:
        texts = {rt.GENERAL: typed.get("general", "")}
    return {"tip_key": list(texts), "tip_text": list(texts.values()), "tip_known": [TEAM] if who == ANN else [],
            "tip_version": str(version(env, cid, who) if v is None else v)}


def hr_saves(env, hr, cid, action="mark", summary="", **typed):
    return post(hr, f"/app/reports/{cid}/{ANN}/check", action=action, summary=summary, **fields(env, cid, **typed))


def manager_saves(env, browser, cid, who=ANN, **typed):
    return post(browser, f"/app/reports/{cid}/{who}/recommendations", **fields(env, cid, who=who, **typed))


def stored(env, cid, who=ANN):
    row = env.db.execute("SELECT recommendations FROM report_recommendation WHERE cycle_id = %s AND reviewee = %s", (cid, who)).fetchone()
    return {e["key"]: e["text"] for e in json.loads(opened(env.db, cid, who, row["recommendations"], "recommendations"))} if row else None


@needs_db
def test_hr_gets_a_draft_or_the_mark_and_the_report_keeps_its_own_copy(env):
    cid, made = low_cycle(env), library(env)
    people = browsers(app_of(env), "hr", "mgr", "ann")
    hr, url = people["hr"], f"/app/reports/{cid}/{ANN}"
    page = hr.get(url).text
    panel = page.split('id="tips-fields"')[1].split("</form>")[0]
    assert LIBRARY in panel and "Чернетка з бібліотеки" in panel and panel.count("Немає відповідного тексту") == 1
    assert "zzPEER" in panel and "Поради для двох компетенцій із найнижчою оцінкою" not in page and 'id="tips"' not in page
    assert stored(env, cid) is None  # looking writes nothing
    assert hr_saves(env, hr, cid, "save", focus=OWN).status_code == 303
    raw = env.db.execute("SELECT * FROM report_recommendation").fetchone()
    assert "zzOWN" not in str(raw["recommendations"]) and (raw["hr_by"], raw["manager_by"]) == (mail("hr"), None) and raw["hr_at"]
    assert stored(env, cid) == {TEAM: LIBRARY, FOCUS: OWN}
    assert [people[w].get(url).status_code for w in ("mgr", "ann")] == [403, 403]
    with env.web() as conn:  # the library moves on, the report does not
        assert repo_tip_library.step(conn, made, 1, "retire", mail("hr")) == "ok"
    assert LIBRARY in hr.get(url).text
    assert hr_saves(env, hr, cid, team="", focus=OWN).status_code == 303  # taken out
    page = people["mgr"].get(url).text
    shown = page.split('id="tips"')[1].split("</details>")[0]
    assert OWN in shown and "Команда" not in shown and LIBRARY not in page and "Ці рекомендації перевірив HR" in shown
    # frozen for HR until the mark is taken back
    assert hr_saves(env, hr, cid, "save").status_code == hr_saves(env, hr, cid).status_code == 409
    assert check(hr, cid, action="unmark").status_code == 303
    library(env, "zzLATER")  # a cleared topic is not filled again
    assert "zzLATER" not in hr.get(url).text
    assert hr_saves(env, hr, cid, "save", team="again").status_code == 303 and stored(env, cid)[TEAM] == "again"


@needs_db
def test_a_topic_without_a_text_takes_a_text_approved_later(env):
    cid = low_cycle(env)
    hr, url = browsers(app_of(env), "hr")["hr"], f"/app/reports/{cid}/{ANN}"
    typed = {**fields(env, cid, team="", focus="", general=OWN), "tip_known": []}
    assert post(hr, url + "/check", action="save", summary="", **typed).status_code == 303
    assert stored(env, cid) == {rt.GENERAL: OWN}
    library(env)
    assert LIBRARY in hr.get(url).text


@needs_db
def test_the_manager_changes_only_this_field_until_the_report_is_opened(env):
    cid = low_cycle(env)
    library(env)
    app = app_of(env)
    people = browsers(app, "hr", "mgr", "ann", "boss", "adm", "eve", "exec")
    hr, mgr, url = people["hr"], people["mgr"], f"/app/reports/{cid}/{ANN}"
    listed = f"/app/results?tab=rel&cycle={cid}"

    def tries():
        return {who: manager_saves(env, b, cid, team=CHANGED).status_code for who, b in people.items()}

    everybody = dict.fromkeys(people, 403)
    assert tries() == everybody  # not checked yet
    assert hr_saves(env, hr, cid).status_code == 303
    checked = state(env, cid)["checked_at"]
    assert tries() == {**everybody, "mgr": 303}
    assert stored(env, cid) == {TEAM: CHANGED} and state(env, cid)["checked_at"] == checked  # the mark stays
    page = mgr.get(url).text
    assert 'id="tips-edit"' in page and "Немає відповідного тексту" not in page and "Чернетка з бібліотеки" not in page
    assert "Перевірив HR, потім змінив керівник" in page and 'id="tips-changed"' not in page
    assert "Керівник змінив рекомендації" in hr.get(listed).text  # HR: that, who, when, the text
    page = hr.get(url).text
    assert CHANGED in page and "Mgr" in page.split('id="tips-changed"')[1][:120]
    assert "змінив рекомендації" not in people["adm"].get(listed).text
    assert manager_saves(env, mgr, cid, who=mail("cat")).status_code == 403  # somebody else's person
    assert post(mgr, url + "/check", action="save", summary="x").status_code == 403
    # another window with the old version: nothing is lost and nothing is overwritten
    stale = manager_saves(env, mgr, cid, v=1, team="zzSTALE <b>")
    assert stale.status_code == 409 and "zzSTALE &lt;b&gt;" in stale.text and stored(env, cid) == {TEAM: CHANGED}
    assert manager_saves(env, mgr, cid, team="x" * 2001).status_code == 400
    assert post(mgr, url + "/recommendations", tip_key=["c:other"], tip_text=["x"], tip_version="2").status_code == 400

    assert release(hr, cid, ANN).status_code == 303
    assert tries() == everybody and 'id="tips-edit"' not in mgr.get(url).text
    for who in ("ann", "mgr", "hr"):
        for path in (url, url + "/print", url + "/export.csv"):
            assert CHANGED in people[who].get(path).text, (who, path)
    assert "Керівник змінив" not in people["ann"].get(url).text and "Керівник змінив" in hr.get(url).text
    assert post(people["ann"], url + "/share", recipient=mail("eve")).status_code == 303
    share = env.db.execute("SELECT id FROM report_share").fetchone()["id"]
    shared = people["eve"].get(f"/app/shared/{share}")
    assert shared.status_code == 200 and CHANGED not in shared.text and "Рекомендації" not in shared.text
    for who, tool, args in (("ann", "my_report", {}), ("mgr", "team_report", {"person": ANN}), ("hr", "report", {"person": ANN})):
        data, text = call(app, env.connect_assistant(who), tool, cycle=str(cid), **args)
        assert data is not None and "zz" not in text
    log = [(r["actor"], r["detail"]) for r in env.db.execute(
        "SELECT actor, detail FROM cycle_audit WHERE action = 'report_tips' ORDER BY id").fetchall()]
    ref = state(env, cid)["audit_ref"]
    assert log == [(mail("hr"), f"hr; report {ref}"), (mail("mgr"), f"manager; report {ref}")]


@needs_db
def test_a_changed_text_is_read_again_by_hr_before_a_new_mark(env):
    cid = low_cycle(env)
    people = browsers(app_of(env), "hr", "mgr")
    hr, mgr = people["hr"], people["mgr"]
    path = f"/app/reports/{cid}/{BOB}"
    assert check(hr, cid, BOB).status_code == 303
    assert manager_saves(env, mgr, cid, who=BOB, general=OWN).status_code == 303  # own words, no low topic
    assert manager_saves(env, mgr, cid, who=BOB, general=OWN).status_code == 303 and version(env, cid, BOB) == 1  # nothing differs
    assert OWN in mgr.get(path).text
    assert check(hr, cid, BOB, "unmark").status_code == 303
    assert manager_saves(env, mgr, cid, who=BOB, general="x").status_code == 403
    assert "marked=0&left=1" in bulk(hr, cid, BOB).headers["location"]  # not with the others
    listed = hr.get(f"/app/results?tab=rel&cycle={cid}").text
    assert f'name="reviewee" value="{BOB}" aria-label' not in listed and f'name="reviewee" value="{mail("cat")}" aria-label' in listed
    assert post(hr, path + "/check", action="mark", summary="", **fields(env, cid, who=BOB, general=OWN)).status_code == 303
    assert "Ці рекомендації перевірив HR" in mgr.get(path).text
    assert "Керівник змінив" not in hr.get(f"/app/results?tab=rel&cycle={cid}").text


@needs_db
def test_hr_never_writes_about_themselves_and_a_stale_window_gives_the_words_back(env):
    cid = low_cycle(env)
    env.db.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_hr', 'k-ann')", (ANN,))
    people = browsers(app_of(env), "hr", "ann", "adm")
    assert hr_saves(env, people["ann"], cid).status_code == 404 and hr_saves(env, people["adm"], cid).status_code == 403
    assert hr_saves(env, people["hr"], cid, "save", team=OWN).status_code == 303
    stale = hr_saves(env, people["hr"], cid, v=0, team="zzMINE", summary="zzSUMMARY")
    assert stale.status_code == 409 and "zzMINE" in stale.text and "zzSUMMARY" in stale.text
    assert state(env, cid)["summary"] is None and state(env, cid)["checked_at"] is None and stored(env, cid) == {TEAM: OWN}
    # the description changed meanwhile: the page comes back with it and with both typed texts; the version stays the old one
    assert hr_saves(env, people["hr"], cid, "save", team=OWN, summary="zzFIRST").status_code == 303
    stale = hr_saves(env, people["hr"], cid, v=0, team="zzMINE", summary="zzSECOND").text
    assert 'id="summary-changed"' in stale and all(x in stale for x in ("zzFIRST", ">zzSECOND</textarea>", ">zzMINE</textarea>"))
    assert 'name="tip_version" value="0"' in stale and stored(env, cid) == {TEAM: OWN}


@needs_db
def test_an_older_cycle_and_a_report_without_the_block(env):
    library(env)
    old = low_cycle(env, steps=False)
    people = browsers(app_of(env), "hr", "mgr")
    release(people["hr"], old, ANN)
    page = people["mgr"].get(f"/app/reports/{old}/{ANN}").text
    assert "Поради для двох компетенцій із найнижчою оцінкою" in page and "tips-edit" not in page and "zzLIBRARY" not in page
    assert manager_saves(env, people["mgr"], old, team=OWN).status_code == 403
    assert "Поради для розвитку" in people["mgr"].get(f"/app/reports/{old}/{ANN}/export.csv").text
    cid = low_cycle(env)
    with as_owner(env) as db:
        db.execute("UPDATE cycle SET report_blocks = '{scores,comments}' WHERE id = %s", (cid,))
    assert 'id="tips-fields"' not in people["hr"].get(f"/app/reports/{cid}/{ANN}").text
    assert hr_saves(env, people["hr"], cid).status_code == 303 and stored(env, cid) is None
    assert manager_saves(env, people["mgr"], cid, team=OWN).status_code == 403


@needs_db
def test_the_database_decides_who_writes(env):
    cid, old = low_cycle(env), low_cycle(env, steps=False)
    body = sealed(env.db, cid, ANN, "[]", "recommendations")
    env.db.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_hr', 'k-ann')", (ANN,))

    def save(conn, who, as_, cycle=cid, person=ANN, v=0, text=body):
        return conn.execute("SELECT report_recommendation_save(%s, %s, %s, %s, %s, %s::jsonb) AS r",
                            (mail(who), as_, cycle, person, v, text)).fetchone()["r"]

    with env.web() as conn:
        def refused_but(*allowed):
            for as_ in ("hr", "manager", "ann", None):
                for who in ("hr", "mgr", "boss", "ann", "adm", "exec", "eve", "nobody"):
                    if (who, as_) not in allowed:
                        assert save(conn, who, as_) == "refused", (who, as_)

        for sql in ("INSERT INTO report_recommendation (cycle_id, reviewee, recommendations) VALUES (%s, %s, NULL)",
                    "UPDATE report_recommendation SET version = 9 WHERE cycle_id = %s AND reviewee = %s",
                    "DELETE FROM report_recommendation WHERE cycle_id = %s AND reviewee = %s"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(sql, (cid, ANN))
        refused_but(("hr", "hr"))
        for args in ({"cycle": old}, {"cycle": uuid.uuid4()}, {"person": "nobody@x.test"}, {"text": None}, {"v": None}):
            assert save(conn, "hr", "hr", **args) == "refused", args
        with pytest.raises(psycopg.errors.CheckViolation):
            save(conn, "hr", "hr", text='{"a": 1}')  # plain text
        assert [save(conn, "hr", "hr", v=v) for v in (1, 0, 0)] == ["moved", "ok", "moved"]
        conn.execute("UPDATE report SET checked_at = now(), checked_by = %s WHERE cycle_id = %s AND reviewee = %s",
                     (mail("hr"), cid, ANN))
        refused_but(("mgr", "manager"))
        assert save(conn, "mgr", "manager", v=1) == "ok"
        conn.execute("UPDATE report SET released_at = now() WHERE cycle_id = %s AND reviewee = %s", (cid, ANN))
        refused_but()


@needs_db
def test_closed_access_refuses_the_texts_and_deleting_the_cycle_takes_them(env):
    cid = low_cycle(env)
    people = browsers(app_of(env), "hr", "mgr")
    assert hr_saves(env, people["hr"], cid, team=OWN).status_code == 303
    bulk(people["hr"], cid, *map(mail, ("bob", "cat", "dan")))
    with as_owner(env) as db:  # before the opening: the database itself does not allow it
        db.execute("ALTER TABLE cycle DROP CONSTRAINT cycle_access_closed_finished")
        db.execute("UPDATE cycle SET access_closed_at = now(), access_closed_by = '', access_closed_reason = 'x' "
                   "WHERE id = %s", (cid,))
    assert manager_saves(env, people["mgr"], cid, team=CHANGED).status_code == 403
    assert hr_saves(env, people["hr"], cid).status_code == 404
    with env.web() as conn:
        assert repo_report_tips.get(conn, cid, ANN)["entries"] is None
        for who, as_ in (("mgr", "manager"), ("hr", "hr")):
            assert repo_report_tips.save(conn, mail(who), as_, cid, ANN, 1, []) == "refused"
    with as_owner(env) as db:
        db.execute("UPDATE cycle SET access_closed_at = NULL, access_closed_by = NULL, access_closed_reason = NULL "
                   "WHERE id = %s", (cid,))
    assert release(people["hr"], cid).status_code == 303
    name = env.db.execute("SELECT name FROM cycle WHERE id = %s", (cid,)).fetchone()["name"]
    with env.web() as conn:
        assert repo_cycles.set_archived(conn, cid, "adm@x.test", True)
        assert conn.execute("SELECT delete_finished_cycle(%s, 'adm@x.test', %s) AS r", (cid, name)).fetchone()["r"] == "ok"
    assert not env.db.execute("SELECT 1 FROM report_recommendation").fetchall()


@both_rules
@needs_db
def test_who_is_a_manager_and_in_which_language(env):
    cid = built(env)

    def of(who):
        with env.web() as conn:
            found = repo_report_tips.person(conn, cid, mail(who))
            return found["role"], found["lang"]

    assert of("ann") == ("employee", "uk")
    env.db.execute("INSERT INTO person_language (person_key, lang) VALUES ('k-ann', 'en')")
    env.db.execute("INSERT INTO report_recipient (cycle_id, reviewee, role, person_key) "
                   "VALUES (%s, 'x@x.test', 'manager', 'k-ann')", (cid,))
    assert of("ann") == ("manager", "en")  # as fixed at launch
    env.db.execute("UPDATE directory SET manager_email = %s WHERE person_key = 'k-eve'", (BOB,))
    assert of("bob") == ("manager", "uk") and of("cat") == ("employee", "uk")
