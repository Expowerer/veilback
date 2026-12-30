"""The team report of a manager, the heat map by people, the radar of a role and the topics on the report settings page
(INS-1, 3, 4, 8, 9, 10, REP-6). Who may read what is tested on a real Postgres as `surveys_web` (VEILBACK_TEST_PG_DSN)."""
import contextlib
import re
import uuid

import pytest

import report_addresses

from veilback.core import cycle_compare as cc
from veilback.core import scoring
from veilback.core.aggregate import Answer, aggregate_report
from veilback.core.report_build import scored_payload
from veilback.core.fifths import fifths
from veilback.web import repo_competency_map, repo_report, repo_team_report
from veilback.web.screens import team_report
from veilback.web.screens.people_map import people_map
from older_cycle import decided, older_rules
from sealed import sealed
from test_surveys_archive import app_of, archive, browsers, close, post
from test_surveys_assistant import both_rules, rules, PG, call, context_of, env, mail  # noqa: F401 (env is a fixture)
from test_surveys_scoring import csv_of, earlier, payload, view

needs_db = pytest.mark.skipif(not PG, reason="VEILBACK_TEST_PG_DSN not set")
URL = "/app/team/report"


# ---- pure

def test_a_fifth_of_the_figures_each_and_the_same_colour_for_the_same_figure():
    assert fifths([1, 2, 3, 4, 5]) == [1, 2, 3, 4, 5]
    assert fifths([5, 1, 3, 2, 4, 6, 7, 8, 9, 10]) == [3, 1, 2, 1, 2, 3, 4, 4, 5, 5]
    assert fifths([]) == [] and fifths([4.2]) == [3] and fifths([3, 3, 3]) == [3, 3, 3]
    assert fifths([1, 1, 2, 3, 3]) == [1, 1, 3, 5, 5]  # symmetric: both ends keep their colour
    assert fifths([2.0, 4.0]) == [2, 4]


def test_a_team_column_needs_three_open_figures():
    def one(v, can_open=True):
        return {"can_open": can_open, "total": 3.0, "columns": [v, 4.0]}

    assert cc.team_columns({"a": one(1.0), "b": one(2.0), "c": one(4.5)}) == [2.5, 4.0]
    assert cc.team_columns({"a": one(1.0), "b": one(2.0), "c": one(None)}) == [None, 4.0]
    assert cc.team_columns({"a": one(1.0), "b": one(2.0), "c": one(5.0, None)}) == [None, None]
    assert cc.team_columns({}) == []


def test_a_report_compares_renamed_topics_marks_the_rest_and_totals_only_the_common_ones():
    names = {"q1": "Planning", "q2": "New one", "q3": "Same"}
    now = payload({"q1": {"manager": [5]}, "q2": {"manager": [1]}, "q3": {"manager": [4]}}, names)
    old_names = {"q1": "Order", "q2": "Dropped", "q3": "same"}
    before = payload({"q1": {"manager": [3]}, "q2": {"manager": [2]}, "q3": {"manager": [5]}}, old_names)
    previous = {**earlier(before, old_names), "links": {"order": "planning"}}
    got = view(now, names, previous=previous)["trend"]
    heads = {s["name"]: s["head"] for s in got["sections"]}
    assert heads["Planning"] == {"known": True, "now": "5.00", "before": "3.00", "diff": "+2.00", "was": "Order"}
    assert heads["Same"] == {"known": True, "now": "4.00", "before": "5.00", "diff": "−1.00"}
    assert heads["New one"] == {"known": False, "state": "у попередньому циклі не було"}
    assert got["gone"] == [{"name": "Dropped", "known": False, "state": "не оцінювалась"}]
    assert got["total"] == {"topics": 2, "known": True, "now": "4.50", "before": "4.00", "diff": "+0.50"}
    rows = csv_of(now, names, previous=previous)
    assert ["За спільними компетенціями (2)", "4,00", "4,50", "+0,50"] in rows
    assert ["Компетенція: Dropped", "не оцінювалась"] in rows
    without = view(now, names, previous=earlier(before, old_names))["trend"]  # no link: another name is another topic
    assert without["total"]["topics"] == 1


# ---- the table by type of review, by hand

def person(name, manager, peers, me=2):
    """One question. manager = the total while peers are hidden (< 3 answers); else (manager + mean of peers) / 2."""
    return {"name": name, "link": "/x/" + name, "calibrated": None,
            "payload": payload({"q1": {"self": [me], "manager": [manager], "peer": peers}})}


def types_of(people, need=4):
    form = [{"question_id": "q1", "text": "q1", "competency": "Work", "scored": True}]
    ranked = sorted(people, key=team_report.by_total)
    grid = people_map(ranked, form, by_column=True)
    return team_report.type_table(grid, [p["payload"] for p in ranked], need)


def crew(hidden=(1, 1)):
    # totals: Ann (5+4)/2 = 4.50, Bob (3+3)/2 = 3.00, Cid 4.00 (peers hidden), Dan (2+5)/2 = 3.50
    return [person("Ann", 5, [4, 4, 4]), person("Bob", 3, [2, 3, 4]), person("Cid", 4, list(hidden)),
            person("Dan", 2, [5, 5, 5])]


def test_the_table_by_type_sorts_by_total_and_leaves_a_hidden_group_out_of_every_figure():
    got = types_of(crew(), need=3)
    assert got["groups"] == ["manager", "peer", "self"]  # no direct reports anywhere; self last, before the total
    assert [(r["name"], r["total"]["text"]) for r in got["rows"]] == [
        ("Ann", "4.50"), ("Cid", "4.00"), ("Dan", "3.50"), ("Bob", "3.00")]
    assert [c and c["text"] for c in got["rows"][1]["cells"]] == ["4.00", None, "2.00"]
    assert got["means"] == ["3.50", "4.00", "2.00"]  # manager (5+4+2+3)/4; peers of the three shown only: (4+5+3)/3
    assert types_of(crew(), need=4)["means"] == ["3.50", None, "2.00"]  # three shown figures are too few
    for one, cell in zip(got["rows"], [r["cells"] for r in got["rows"]]):  # the cells of the person's own report
        report_total = view(next(p for p in crew() if p["name"] == one["name"])["payload"])["total"]
        assert [c and c["text"] for c in cell] == [report_total["cells"][g]["text"] if report_total["cells"][g]["shown"]
                                                   else None for g in got["groups"]]


def test_no_figure_of_the_table_moves_with_what_is_hidden():
    """A try to work a hidden value out: any other answers of the hidden group give the same table."""
    first = types_of(crew((1, 1)), need=3)
    for hidden in ((5, 5), (1, 5), (3, 4)):
        assert types_of(crew(hidden), need=3) == first


def test_colours_are_relative_within_one_column():
    got = types_of(crew(), need=3)
    by_name = {r["name"]: [c and c["cls"] for c in r["cells"]] + [r["heat"]] for r in got["rows"]}
    assert by_name["Ann"][0] == "h5" and by_name["Dan"][0] == "h1"  # manager: 5 highest, 2 lowest
    assert by_name["Dan"][1] == "h5" and by_name["Bob"][1] == "h1"  # peers: 5 highest, 3 lowest of the same column
    assert [by_name[n][2] for n in by_name] == ["h3"] * 4  # self is 2 for everybody: one colour, whatever the other columns
    assert by_name["Ann"][3] == "h5" and by_name["Bob"][3] == "h1"  # the total has its own scale


# ---- the page

QUESTIONS = ("q1", "q2", "q3")
PEOPLE = ("p1", "p2", "p3", "p4")


@pytest.fixture
def team(env):  # noqa: F811
    for who in PEOPLE:
        env.db.execute("INSERT INTO directory (work_email, display_name, manager_email, department, person_key) "
                       "VALUES (%s, %s, %s, 'Dev', %s)", (mail(who), "Person " + who, mail("mgr"), "k-" + who))
    return env


def cycle(site, name, people, topics=("Work", "Team", "Order"), months=0, checked=None, weights=None,
          new_rules=False):
    """A cycle with the check step. `people` = {who: (manager, score per question)}; `checked` = whose reports HR marked
    (None = everybody's, and the whole cycle is published)."""
    if weights:
        site.db.execute("INSERT INTO score_rule (weight_manager, weight_peer, weight_report, level_medium, level_high) "
                        "VALUES (%s, %s, %s, 3.01, 4)", weights)
    rules = scoring.Rules(*(weights or (1, 1, 1)), formula=3 if new_rules else 2)
    cid = site.db.execute("INSERT INTO cycle (name) VALUES (%s) RETURNING id", (name,)).fetchone()["id"]
    for i, (q, topic) in enumerate(zip(QUESTIONS, topics), 1):
        site.db.execute("INSERT INTO cycle_question (cycle_id, question_id, position, text, competency) "
                        "VALUES (%s, %s, %s, %s, %s)", (cid, q, i, "Text " + q, topic))
    for who, (manager, _) in people.items():
        for reviewer, role in ((who, "self"), (manager, "manager")):
            site.db.execute("INSERT INTO participant (cycle_id, reviewer, reviewee, role, approved) "
                            "VALUES (%s, %s, %s, %s, true)", (cid, mail(reviewer), mail(who), role))
    new_rules = new_rules or site.new_rules
    if site.new_rules:  # HR reads scores only from the cycle's own list (0191)
        site.db.execute("INSERT INTO cycle_hr_viewer (cycle_id, person_key) VALUES (%s, 'k-hr')", (cid,))
    if new_rules:
        decided(site.db, cid)  # as the launch page requires: each one's manager receives the report
    with contextlib.nullcontext() if new_rules else older_rules(site.db):
        site.db.execute("UPDATE cycle SET status = 'launched', launched_at = now() - make_interval(months => %s) WHERE id = %s",
                        (months, cid))
    site.db.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
    for who, (_, scores) in people.items():
        given = {q: {"manager": [s]} for q, s in zip(QUESTIONS, scores)}
        names = dict(zip(QUESTIONS, topics))
        made = payload(given, names, rules) if not new_rules else scored_payload(
            aggregate_report([Answer("manager", q, s) for q, s in zip(QUESTIONS, scores)], questions=list(QUESTIONS), k=3,
                             manager_count=1, places=scoring.PLACES), rules, names)
        site.db.execute("INSERT INTO report (cycle_id, reviewee, payload, department) VALUES (%s, %s, %s, 'Dev')",
                        (cid, mail(who), sealed(site.db, cid, mail(who), made)))
    marked = [mail(w) for w in (people if checked is None else checked)]
    site.db.execute("UPDATE report SET checked_at = now(), checked_by = %s WHERE cycle_id = %s AND reviewee = ANY(%s)",
                    (mail("hr"), cid, marked))
    if checked is None:
        site.db.execute("UPDATE report SET released_at = now() WHERE cycle_id = %s", (cid,))
        site.db.execute("INSERT INTO published_counts (cycle_id, destroyed) VALUES (%s, 8)", (cid,))
        site.db.execute("UPDATE cycle SET status = 'released' WHERE id = %s", (cid,))
    return cid


def by(manager, *scores):
    return {who: (manager, s) for who, s in zip(PEOPLE, scores)}


THREE = ((4, 5, 1), (4, 4, 4), (3, 2, 5))
FOUR = (*THREE, (5, 5, 5))
BEFORE = ((3, 3, 3), (4, 4, 4), (2, 2, 2))


def logged(site, cid):
    """{(actor, screen): number of reports} in the log of one cycle"""
    rows = site.db.execute("SELECT actor, detail FROM cycle_audit WHERE action = 'report_view' AND cycle_id = %s",
                           (cid,)).fetchall()
    out = {}
    for r in rows:
        key = r["actor"], re.match(r"report 360 (.*?); report ", r["detail"]).group(1)
        out[key] = out.get(key, 0) + 1
    return out


@both_rules
@needs_db
def test_the_manager_sees_the_team_the_people_and_the_change_and_every_opening_is_logged(team):
    old = cycle(team, "OLD", by("mgr", *BEFORE), topics=("Tasks", "Team", "Gone"), months=12)
    new = cycle(team, "NEW", by("mgr", *FOUR))
    with team.web() as conn:
        assert repo_competency_map.add(conn, "Tasks", "Work", mail("hr")) is None
    mgr = browsers(app_of(team), "mgr")["mgr"]
    assert f"{URL}?cycle={new}" in mgr.get("/app/team").text
    ctx = context_of(mgr, f"{URL}?cycle={new}")
    assert ctx["score"] == "3.92" and ctx["people"] == 4 and ctx["without"] == []  # 3.33, 4, 3.33, 5
    assert ctx["grid"]["head"] == ["Work", "Team", "Order"] and ctx["columns"] == ["4.00", "4.00", "3.75"]
    assert [r["name"] for r in ctx["grid"]["rows"]] == ["Person " + p for p in ("p4", "p2", "p1", "p3")]
    if team.new_rules:  # a figure of a team needs four open reports in both cycles; the older one has three
        assert ctx["past"] is None or ctx["past"]["total"] is None
        assert logged(team, new)[mail("mgr"), "team report"] == 4
        return
    past = ctx["past"]
    assert past["total"] == {"people": 3, "now": "3.67", "before": "3.00", "diff": "+0.67"}  # 4.5, 4, 2.5 now; 3, 4, 2 then
    assert [(r["name"], r["was"], r["state"], r["diff"]) for r in past["rows"]] == [
        ("Work", "Tasks", "", "+0.67"), ("Team", None, "", "+0.67"), ("Order", None, "у попередньому циклі не було", None),
        ("Gone", None, "не оцінювалась", None)]
    assert past["without"] == ["Person p4"]  # came later: moves nothing
    assert [(p["name"][-2:], p["diff"], p["topics"]) for p in past["people"]] == [
        ("p1", "+1.50", 2), ("p2", "0.00", 2), ("p3", "+0.50", 2)]
    assert logged(team, new)[mail("mgr"), "team report"] == 4
    assert logged(team, old) == {(mail("mgr"), "comparison"): 3}
    page = mgr.get(f"{URL}?cycle={new}").text
    assert f'href="{report_addresses.path(team.db, new, mail("p1"))}"' in page and "раніше: Tasks" in page and 'id="fifths"' in page
    assert re.search(r'<td class="h1">1.00<div class="small">внизу</div>', page) and 'id="type-empty"' in page
    mgr.cookies.set("sv-lang", "en", path="/app")
    assert "Team score" in mgr.get(f"{URL}?cycle={new}").text


@both_rules
@needs_db
def test_everybody_else_gets_the_answer_of_an_unknown_cycle(team):
    cid = cycle(team, "NEW", by("mgr", *THREE))
    unchecked = cycle(team, "WAITS", by("mgr", *THREE), checked=())
    people = browsers(app_of(team), "boss", "p1", "adm", "hr", "exec", "eve", "mgr")

    def answer(browser, c):
        got = browser.get(f"{URL}?cycle={c}")
        return got.status_code, got.text.replace(str(c), "CID")

    for who, browser in people.items():
        unknown = answer(browser, uuid.uuid4())
        assert unknown[0] == 403
        for c in [unchecked] if who == "mgr" else [cid, unchecked]:
            assert answer(browser, c) == unknown, who
        text = browser.get("/app/team").text
        assert (URL in text) == (who == "mgr") and str(unchecked) not in text, who
    assert people["mgr"].get(URL).status_code == 200 and people["boss"].get(URL).status_code == 403
    archive(team, cid)  # archiving only leaves the list; closing the access is what takes the reports away (0270)
    assert people["mgr"].get(f"{URL}?cycle={cid}").status_code == 200
    close(team, cid)
    assert people["mgr"].get(f"{URL}?cycle={cid}").status_code == 403 and people["mgr"].get(URL).status_code == 403
    assert team.db.execute("SELECT count(*) AS n FROM cycle_audit WHERE action = 'report_view' AND actor <> %s",
                           (mail("mgr"),)).fetchone()["n"] == 0


@both_rules
@needs_db
def test_the_refusal_says_the_rule_and_no_figure_of_anybody(team):
    text = browsers(app_of(team), "eve")["eve"].get(URL).text
    assert "щонайменше 4 відкриті звіти" in text


def test_a_manager_of_one_of_the_two_cycles_learns_nothing_of_the_other(team):
    old = cycle(team, "zzOLD", by("boss", *BEFORE), months=12)
    new = cycle(team, "zzNEW", by("mgr", *THREE))
    people = browsers(app_of(team), "mgr", "boss")
    got = people["mgr"].get(f"{URL}?cycle={new}")
    assert got.status_code == 200 and "zzOLD" not in got.text and str(old) not in got.text
    assert context_of(people["mgr"], f"{URL}?cycle={new}")["past"] is None
    assert people["mgr"].get(f"{URL}?cycle={old}").status_code == 403
    assert people["boss"].get(f"{URL}?cycle={new}").status_code == 403  # was the manager then: keeps the old cycle only
    assert people["boss"].get(f"{URL}?cycle={old}").status_code == 200
    assert logged(team, old) == {(mail("boss"), "team report"): 3}


@both_rules
@needs_db
def test_one_person_opened_in_one_cycle_only_moves_no_figure(team):
    """p4 was somebody else's in the old cycle: named as not included, and the figures are those without p4."""
    cycle(team, "OLD", {**by("mgr", *BEFORE), "p4": ("boss", (1, 1, 1))}, months=12)
    new = cycle(team, "NEW", by("mgr", *FOUR))
    past = context_of(browsers(app_of(team), "mgr")["mgr"], f"{URL}?cycle={new}")["past"]
    if team.new_rules:  # three people to compare are too few for a new cycle: no figure of the older one at all
        assert past is None or past["total"] is None
        return
    assert past["total"]["people"] == 3 and past["total"]["before"] == "3.00"
    assert past["without"] == ["Person p4"] and "1.00" not in str(past)


@both_rules
@needs_db
def test_not_checked_left_and_no_report_look_the_same(team):
    cid = cycle(team, "PART", by("mgr", (4, 4, 4), (4, 4, 4), (3, 2, 5), (1, 1, 1)), checked=("p1", "p2", "p3"))
    mgr = browsers(app_of(team), "mgr")["mgr"]
    if team.new_rules:  # nothing before the opening: a cycle with one report not opened has no team page at all
        assert mgr.get(f"{URL}?cycle={cid}").status_code == 403
        return

    def shown():
        got = context_of(mgr, f"{URL}?cycle={cid}")
        assert mail("p4") not in mgr.get(f"{URL}?cycle={cid}").text.replace("%40", "@")  # no link to what cannot be opened
        return got["score"], got["people"], got["without"], got["columns"]

    first = shown()
    assert first[:3] == ("3.78", 3, ["Person p4"])
    team.db.execute("DELETE FROM report WHERE cycle_id = %s AND reviewee = %s", (cid, mail("p4")))
    assert shown() == first
    team.db.execute("INSERT INTO directory_left (person_key, work_email, display_name) VALUES ('k-p4', %s, 'Person p4')",
                    (mail("p4"),))
    team.db.execute("DELETE FROM directory WHERE person_key = 'k-p4'")
    assert shown() == first
    # a new owner of the address is not named for the person who left
    team.db.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, 'Somebody new', 'k-other')",
                    (mail("p4"),))
    assert shown() == first
    team.db.execute("DELETE FROM directory WHERE person_key = 'k-p3'")  # below three
    got = context_of(mgr, f"{URL}?cycle={cid}")
    assert got["score"] is None and got["people"] == 2 and set(got["columns"]) == {None}


@both_rules
@needs_db
def test_the_directory_of_today_changes_no_team(team):
    cid = cycle(team, "NEW", by("mgr", *THREE))
    team.db.execute("UPDATE directory SET manager_email = %s WHERE person_key LIKE 'k-p%%'", (mail("boss"),))
    people = browsers(app_of(team), "mgr", "boss")
    assert context_of(people["mgr"], f"{URL}?cycle={cid}")["people"] == 3
    assert people["boss"].get(f"{URL}?cycle={cid}").status_code == 403
    with team.web() as conn:
        assert repo_team_report.team(conn, mail("boss"), cid) == {}


@both_rules
@needs_db
def test_other_weights_are_shown_side_by_side_without_a_difference(team):
    cycle(team, "OLD", by("mgr", *BEFORE), months=12)
    new = cycle(team, "NEW", by("mgr", *THREE), weights=(2, 1, 1))
    mgr = browsers(app_of(team), "mgr")["mgr"]
    past = context_of(mgr, f"{URL}?cycle={new}")["past"]
    if team.new_rules:  # three people: no figure of the older cycle, so none to set beside another
        assert past is None or (past["total"] is None and not past["rows"])
        return
    assert past["differs"] and past["total"] is None and {r["diff"] for r in past["rows"]} == {None}
    assert past["rows"][0]["before"] == "3.00" and 'id="rules-differ"' in mgr.get(f"{URL}?cycle={new}").text


@both_rules
@needs_db
def test_the_persons_own_report_and_the_managers_view_of_it_compare_renamed_topics(team):
    cycle(team, "OLD", by("mgr", (3, 3, 3)), topics=("Tasks", "Team", "Gone"), months=12)
    new = cycle(team, "NEW", by("mgr", (4, 5, 1)))
    with team.web() as conn:
        assert repo_competency_map.add(conn, "Tasks", "Work", mail("hr")) is None
    people = browsers(app_of(team), "p1", "mgr")
    for who in people:
        page = people[who].get(f"/app/reports/{new}/{mail('p1')}").text
        assert 'id="trend-total"' in page and "раніше: Tasks" in page and "+1.50" in page, who


# ---- the heat map

@both_rules
@needs_db
def test_only_hr_gets_people_as_rows_and_the_radar(team):
    cid = cycle(team, "NEW", by("mgr", *FOUR))
    app = app_of(team)
    people = browsers(app, "hr", "exec", "mgr", "adm", "p1")
    url = f"/app/heatmap?cycle={cid}"
    for who in ("mgr", "adm", "p1"):
        for tail in ("", "&by=people", "&tab=rd&role=others"):
            assert people[who].get(url + tail).status_code == 403, who
    plain = people["exec"].get(url).text
    assert "Person p" not in plain and "by=people" not in plain and "Радар ролі" not in plain and 'id="fifths"' in plain
    if team.new_rules:  # no list of people by score and no radar in a new cycle, for HR either
        for who in ("hr", "exec"):
            for tail in ("&by=people", "&tab=rd&role=others"):
                assert people[who].get(url + tail).status_code == 403, (who, tail)
        assert "by=people" not in people["hr"].get(url).text and "Person p" not in people["hr"].get(url).text
        return
    for tail in ("&by=people", "&tab=rd&role=others"):
        assert people["exec"].get(url + tail).text == plain
    assert "Person p" not in people["hr"].get(url).text and logged(team, cid) == {}  # departments first, nothing to log
    grid = context_of(people["hr"], url + "&by=people")["people_grid"]
    assert [r["total"]["text"] for r in grid["rows"]] == ["3.33", "4.00", "3.33", "5.00"]
    assert logged(team, cid) == {(mail("hr"), "heat map"): 4}
    with team.web() as conn:
        from veilback.web import repo_viewlog
        assert [(r["screen"], r["n"], r["person"]) for r in repo_viewlog.openings(conn, cid)] == [
            ("Теплова карта за людьми", 4, None)]
    assert "Person p" not in call(app, team.connect_assistant("hr"), "heatmap", cycle=str(cid))[1]


@both_rules
@needs_db
def test_a_partly_opened_cycle_is_on_no_heat_map(team):
    cid = cycle(team, "PART", by("mgr", *THREE), checked=("p1", "p2"))
    hr = browsers(app_of(team), "hr")["hr"]
    for tail in ("&by=people", "&tab=rd&role=others"):
        ctx = context_of(hr, f"/app/heatmap?cycle={cid}{tail}")
        assert ctx["people_grid"] is None and ctx["role_view"] is None


@both_rules
@needs_db
def test_the_radar_of_a_role_needs_three_people(team):
    cid = cycle(team, "NEW", by("mgr", *FOUR))
    group = team.db.execute("INSERT INTO person_group (name, created_by) VALUES ('Testers', 'x') RETURNING id").fetchone()["id"]

    def join(who):
        team.db.execute("INSERT INTO person_group_member (group_id, person_key, name) VALUES (%s, %s, %s)",
                        (group, "k-" + who, who))

    join("p1")
    join("p2")
    hr = browsers(app_of(team), "hr")["hr"]
    url = f"/app/heatmap?tab=rd&cycle={cid}&role="
    if team.new_rules:
        assert hr.get(url + str(group)).status_code == 403
        return
    assert context_of(hr, url + str(group))["role_view"]["few"] is True
    assert context_of(hr, url + "nobody")["role_view"] is None
    join("p3")
    got = context_of(hr, url + str(group))["role_view"]
    assert got["people"] == 3 and [r["role"] for r in got["rows"]] == ["3.67", "3.67", "3.33"]
    assert [r["every"] for r in got["rows"]] == ["4.00", "4.00", "3.75"]
    page = hr.get(url + str(group)).text
    assert '<svg class="radar"' in page and "Testers" in page and "Person p" not in page
    assert context_of(hr, url + "managers")["role_view"]["few"] is True  # none of the four has direct reports
    assert context_of(hr, url + "others")["role_view"]["people"] == 4


# ---- REP-6

@both_rules
@needs_db
def test_topics_are_renamed_and_regrouped_on_the_settings_page_of_a_draft_only(team):
    draft, launched = team.cycle("draft"), team.cycle("launched")
    people = browsers(app_of(team), "adm", "hr", "mgr")
    adm = people["adm"]

    def topics(cid=draft):
        return {r["question_id"]: r["competency"] for r in team.db.execute(
            "SELECT question_id, competency FROM cycle_question WHERE cycle_id = %s", (cid,)).fetchall()}

    page = adm.get(f"/app/admin/cycles/{draft}/report-blocks").text
    mark = re.search(r'name="form" value="(\w+)"', page).group(1)
    url = f"/app/admin/cycles/{draft}/report-topics"
    for who in ("hr", "mgr"):
        assert post(people[who], url, form=mark, topic_q1="A", topic_q2="A").status_code == 403
    assert post(adm, url, form=mark, topic_q1="  Team   work ", topic_q2="").status_code == 303
    assert topics() == {"q1": "Team work", "q2": None}
    assert post(adm, url, form=mark, topic_q1="x" * 101, topic_q2="").status_code == 400
    stale = post(adm, url, form="0" * 16, topic_q1="Other", topic_q2="")  # the questions changed meanwhile
    assert stale.status_code == 409 and 'id="topics-error"' in stale.text and 'value="Other"' in stale.text
    assert post(adm, url, form=mark, topic_q1="Other").status_code == 409 and topics()["q1"] == "Team work"
    assert post(adm, f"/app/admin/cycles/{launched}/report-topics", form=mark, topic_q1="A", topic_q2="A").status_code == 409
    with team.web() as conn:
        now = repo_report.topics_form(repo_report.get_questions(conn, launched))
        assert not repo_report.set_topics(conn, launched, now, {"q1": "A", "q2": "A"})
    assert topics(launched) == {"q1": None, "q2": None}
    page = " ".join(adm.get(f"/app/admin/cycles/{launched}/report-blocks").text.split())
    assert 'aria-label="Тема: Question one" disabled' in page and "Зберегти теми" not in page


# ---- INS-9, INS-11: the intro text, the switch

@needs_db
def test_the_intro_is_written_by_the_administrator_and_hr_and_read_by_the_manager(team):
    cid = cycle(team, "NEW", by("mgr", *FOUR))
    people = browsers(app_of(team), "adm", "hr", "mgr", "p1", "eve")
    url = f"/app/admin/cycles/{cid}/team-intro"
    for who in ("mgr", "p1", "eve"):
        assert people[who].get(url).status_code == 404, who
        assert post(people[who], url, text="not mine").status_code == 404, who
    assert post(people["adm"], url, text="  Read this\r\nfirst <b>  ").status_code == 303
    page = people["mgr"].get(f"{URL}?cycle={cid}").text
    assert 'id="team-intro">Read this\nfirst &lt;b&gt;</div>' in page  # plain text, never markup
    assert post(people["hr"], url, text="x" * 2001).status_code == 422
    assert post(people["hr"], url, text="").status_code == 303
    assert 'id="team-intro"' not in people["mgr"].get(f"{URL}?cycle={cid}").text


@needs_db
def test_unset_offers_new_cycles_only_and_the_switch_turns_it_off(team):
    cid = cycle(team, "NEW", by("mgr", *FOUR))
    app = app_of(team)
    mgr = browsers(app, "mgr")["mgr"]
    app.state.team_reports = None  # the installation says nothing
    assert mgr.get(f"{URL}?cycle={cid}").status_code == 200 and URL in mgr.get("/app/team").text
    team.db.execute("UPDATE cycle SET team_report = false WHERE id = %s", (cid,))  # a cycle from before 0315
    assert mgr.get(f"{URL}?cycle={cid}").status_code == 403 and f"{URL}?cycle=" not in mgr.get("/app/team").text
    app.state.team_reports = True  # "1": every cycle, as before
    assert mgr.get(f"{URL}?cycle={cid}").status_code == 200
    app.state.team_reports = False
    assert mgr.get(f"{URL}?cycle={cid}").status_code == 403


@needs_db
def test_hr_outside_the_list_of_a_cycle_does_not_write_its_intro(team):
    cid = cycle(team, "NEW", by("mgr", *FOUR), new_rules=True)  # the list of this cycle's HR is empty
    people = browsers(app_of(team), "adm", "hr")
    url = f"/app/admin/cycles/{cid}/team-intro"
    assert people["hr"].get(url).status_code == 404 and post(people["hr"], url, text="x").status_code == 404
    assert people["adm"].get(url).status_code == 200
