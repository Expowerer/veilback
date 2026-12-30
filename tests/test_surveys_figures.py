"""Figures and summaries of cycles launched under the rules of 0190: formula 3 (exact to the end), no list of people by
score, HR staff in no summary, team figures from four. The pure part needs no database; the rest VEILBACK_TEST_PG_DSN."""
import csv
import io
import random
import uuid
from fractions import Fraction

import pytest

from veilback.core import cycle_compare as cc
from veilback.core import scoring
from veilback.core.aggregate import Answer, aggregate_report
from veilback.core.report_build import scored_payload
from veilback.web import repo_report
from veilback.web.screens import cycle_export, report_export

from sealed import sealed
from test_surveys_archive import app_of, browsers, post
from test_surveys_assistant import PG, call, context_of, env, mail  # noqa: F401 (env is a fixture)
from test_surveys_report_export import read_csv, signed_in
from test_surveys_scoring import earlier, view
from test_surveys_team_report import PEOPLE, QUESTIONS, URL, cycle, team  # noqa: F401 (team is a fixture)

needs_db = pytest.mark.skipif(not PG, reason="VEILBACK_TEST_PG_DSN not set")
NEW = scoring.Rules(formula=scoring.EXACT)


def made(scores, names=None, rules=NEW):
    """`scores` = {question: {role: [scores]}} -> the stored payload, as the opening job makes it."""
    answers = [Answer(role, q, s) for q, groups in scores.items() for role, given in groups.items() for s in given]
    report = aggregate_report(answers, questions=list(scores), k=3, manager_count=1, rng=random.Random(1),
                              places=scoring.PLACES)
    return scored_payload(report, rules, names or {})


def total(payload):
    cell = scoring.total_average(payload)
    return (cell.get("mean"), cell.get("exact"))


# ---- formula 3

def test_the_worked_examples_are_exact_to_the_end():
    one = {"q1": {"self": [4], "manager": [5], "peer": [3, 4, 4]}}
    assert total(made(one)) == (4.33, "13/3")  # (5 + 11/3) / 2
    assert total(made(one, rules=scoring.Rules(2, 1, 1, formula=3))) == (4.56, "41/9")
    two_colleagues = {"q1": {"self": [4], "manager": [5], "peer": [3, 4]}}  # the third could not assess
    assert total(made(two_colleagues)) == (5.0, "5/1")
    assert total(made(one, rules=scoring.Rules()))[0] == 4.34  # formula 2 rounds the colleagues first


def test_a_topic_is_the_mean_of_the_unrounded_question_means():
    names = {"q1": "Work", "q2": "Work", "q3": "Work"}
    scores = {"q1": {"manager": [3], "peer": [4, 4, 3]}, "q2": {"manager": [3], "peer": [4, 4, 3]},
              "q3": {"manager": [2], "peer": [3, 3, 4]}}
    scores = {q: {"peer": g["peer"] if q != "q3" else [2, 3, 3]} for q, g in scores.items()}  # 11/3, 11/3, 8/3
    topic = made(scores, names)["topics"][0]
    assert (topic["average"]["mean"], topic["average"]["exact"]) == (3.33, "10/3")
    assert made(scores, names, scoring.Rules())["topics"][0]["average"]["mean"] == 3.34


def test_a_group_under_three_answers_to_a_question_is_left_out_per_question_not_per_topic():
    names = {"q1": "Work", "q2": "Work"}
    topic = made({"q1": {"manager": [5], "peer": [1, 1]}, "q2": {"manager": [5], "peer": [1]}}, names)["topics"][0]
    assert topic["groups"]["peer"] == {"shown": False} and topic["average"]["exact"] == "5/1"


def test_only_a_self_review_left_says_not_enough_data_without_zero_or_level():
    payload = made({"q1": {"self": [4], "peer": [2, 2]}})
    assert scoring.total_average(payload) == {"shown": False, "short": True}
    shown = view(payload)
    assert shown["total"]["average"] == {"shown": False, "short": True}
    assert report_export.score(shown["total"]["average"]) == "Недостатньо даних"


@pytest.mark.parametrize("exact, figure, level", [
    (Fraction(3004, 1000), 3.0, "low"), (Fraction(3005, 1000), 3.01, "medium"), (Fraction(3995, 1000), 4.0, "high"),
    (Fraction(39949, 10000), 3.99, "medium")])
def test_the_level_is_that_of_the_shown_figure(exact, figure, level):
    assert scoring.round2(exact) == figure and scoring.level(figure, NEW) == level


def test_group_cells_carry_the_level_word_from_formula_3_only():
    scores = {"q1": {"manager": [5], "peer": [3, 3, 3]}}
    new, old = view(made(scores, {"q1": "Work"}), {"q1": "Work"}), view(made(scores, {"q1": "Work"}, scoring.Rules()),
                                                                        {"q1": "Work"})
    head = new["sections"][0]["head"]["cells"]
    assert (head["manager"]["level"], head["peer"]["level"]) == ("високий", "низький")
    assert new["rows"][0]["cells"]["peer"]["level"] == new["total"]["cells"]["peer"]["level"] == "низький"
    assert "level" not in old["sections"][0]["head"]["cells"]["peer"]


def test_formula_2_and_3_and_other_weights_show_no_difference():
    now = made({"q1": {"manager": [5]}})
    for before in (made({"q1": {"manager": [3]}}, rules=scoring.Rules()),
                   made({"q1": {"manager": [3]}}, rules=scoring.Rules(2, 1, 1, formula=3))):
        got = view(now, previous=earlier(before))["trend"]
        assert got["differs"] and got["sections"] == []
    assert not view(now, previous=earlier(made({"q1": {"manager": [3]}})))["trend"]["differs"]
    assert scoring.rules_of(now["scoring"]) == NEW


def test_the_fraction_reaches_neither_the_page_nor_the_print_view_nor_the_file(monkeypatch):
    stored = []

    def exact_rules(row):
        ids = [q["question"] for q in row["payload"]["questions"]]
        row["payload"] = made({q: {"manager": [5], "peer": [3, 4, 4]} for q in ids})
        stored.append(total(row["payload"])[1])

    client, url, _, _ = signed_in(monkeypatch, "ann@x.test", mutate=exact_rules)
    pages = [client.get(url).text, client.get(url + "/print").text, str(read_csv(client.get(url + "/export.csv")))]
    assert stored == ["13/3"] and "4.33" in pages[0] and "4,33" in pages[2]
    assert not any("13/3" in page or "11/3" in page for page in pages)


# ---- the team figures

def person(value):
    return {"can_open": True, "total": value, "columns": [value]}


def test_a_team_figure_of_new_cycles_needs_four_people_and_is_made_of_exact_totals():
    three = {k: person(Fraction(v)) for k, v in zip("abc", ("11/3", "11/3", "8/3"))}
    assert cc.team_score(three, cc.NEW_MIN_PEOPLE)["score"] is None and cc.team_median(three, 4) is None
    assert cc.team_columns(three, 4) == [None]
    assert cc.team_score(three)["score"] == 3.33  # shown figures 3.67, 3.67, 2.67 would give 3.34
    four = {k: person(v) for k, v in zip("abcd", (2.0, 4.0, 4.0, 5.0))}
    assert (cc.team_score(four, 4)["score"], cc.team_median(four, 4), cc.team_columns(four, 4)) == (3.75, 4.0, [3.75])


def test_a_comparison_of_new_cycles_needs_four_people_in_both():
    def one(v):
        return {"can_open": True, "total": v, "topics": [("Work", v)]}

    three = {k: one(3.0) for k in "abc"}
    four = {k: one(4.0) for k in "abcd"}
    got = cc.compare_team(four, three, {}, rules_now=1, rules_before=1, min_people=4)
    assert got["total"] is None and got["rows"] == []  # three in the overlap: no difference
    got = cc.compare_team(four, {**three, "d": one(3.0)}, {}, rules_now=1, rules_before=1, min_people=4)
    assert got["total"]["diff"] == 1.0 and got["rows"][0]["diff"] == 1.0


# ---- the pages, on a real database

def same(*values):
    """{p1..: ("mgr", one score on every question)}"""
    return {who: ("mgr", v if isinstance(v, tuple) else (v, v, v)) for who, v in zip(PEOPLE, values)}


FOUR = ((3, 3, 4), (4, 4, 4), (4, 4, 4), (5, 5, 5))


def fifth(site):
    site.db.execute("INSERT INTO directory (work_email, display_name, manager_email, department, person_key) "
                    "VALUES (%s, 'Person p5', %s, 'Dev', 'k-p5')", (mail("p5"), mail("mgr")))
    return {**same(*FOUR), "p5": ("mgr", (2, 2, 3))}


def protect(site, cid, who):
    site.db.execute("INSERT INTO cycle_protected_person (cycle_id, person_key) VALUES (%s, %s)", (cid, "k-" + who))


def fractions_of(site, cid):
    from veilback.web import report_seal
    seal = report_seal.for_cycle(site.db, cid)
    rows = site.db.execute("SELECT reviewee, payload FROM report WHERE cycle_id = %s", (cid,)).fetchall()
    out = set()
    for row in rows:
        payload = seal.open(row["reviewee"], "payload", row["payload"])
        for cell in [payload["total"]["average"], *(t["average"] for t in payload["topics"])]:
            if not cell["exact"].endswith("/1"):
                out.add(cell["exact"])
    return out


@needs_db
@pytest.mark.parametrize("new_rules", [True, False])
def test_the_heat_map_screen_of_a_new_cycle_has_no_number_of_reports_per_department(team, new_rules):  # noqa: F811
    cid = cycle(team, "NEW" if new_rules else "OLD", fifth(team), new_rules=new_rules)
    hr = browsers(app_of(team), "hr")["hr"]
    page = hr.get(f"/app/heatmap?cycle={cid}").text
    assert "Dev" in page and ("n=5" in page) is not new_rules
    summary = hr.get(f"/app/heatmap?cycle={cid}&tab=sum")
    assert summary.status_code == 200 and "Відділів на карті: 1" in summary.text
    assert ("опублікованих звітів у них" in summary.text) is not new_rules


@needs_db
def test_the_launch_stores_formula_3_and_an_older_cycle_keeps_2(team):  # noqa: F811
    old = cycle(team, "OLD", same(*FOUR), months=12)
    new = cycle(team, "NEW", same(*FOUR), new_rules=True)
    stored = {cid: team.db.execute("SELECT score_rules FROM cycle WHERE id = %s", (cid,)).fetchone()["score_rules"]
              for cid in (old, new)}
    assert (stored[old]["formula"], stored[new]["formula"]) == (2, 3)


@needs_db
def test_no_list_of_people_by_score_and_hr_staff_in_no_summary(team):  # noqa: F811
    cid = cycle(team, "NEW", fifth(team), new_rules=True)
    app = app_of(team)
    hr = browsers(app, "hr")["hr"]
    heat = f"/app/heatmap?cycle={cid}"
    ctx = context_of(hr, heat)
    assert [(t["team"], t["n"]) for t in ctx["heat"]] == [("Dev", 5)] and "rd" not in dict(ctx["tabs"])
    page = hr.get(heat).text
    assert 'id="hr-staff-left-out"' in page and "by=people" not in page
    for url in (heat + "&by=people", heat + "&tab=rd", f"/app/results?tab=cal&cycle={cid}"):
        assert hr.get(url).status_code == 403, url
    nine = hr.get(heat + "&tab=nb").text
    assert "Person p" not in nine and 'id="nine-closed"' in nine and 'id="potential"' not in nine  # the address says why
    assert "nb" not in dict(ctx["tabs"]) and 'class="nine"' not in nine and 'id="perf-list"' not in nine
    assert post(hr, "/app/heatmap/potential", cycle=str(cid), person="k-p1", potential="high").status_code == 403
    results = hr.get(f"/app/results?cycle={cid}")
    assert results.status_code == 200 and "tab=cal" not in results.text
    summary = hr.get(heat + "&tab=sum")
    assert summary.status_code == 200
    stored = fractions_of(team, cid)
    assert stored and not any(f in text for f in stored for text in (page, nine, summary.text, results.text))

    protect(team, cid, "p5")  # five become four: still shown, without that report
    ctx = context_of(hr, heat)
    assert [(t["team"], t["n"]) for t in ctx["heat"]] == [("Dev", 4)]
    assert [c["text"] for c in ctx["heat"][0]["cells"]] == ["4.0", "4.0", "4.3"]
    protect(team, cid, "p4")  # three: under the floor of four
    assert [t["hidden"] for t in context_of(hr, heat)["heat"]] == [True]


@needs_db
def test_the_file_of_a_new_cycle_is_the_department_map_without_names(team):  # noqa: F811
    cid = cycle(team, "NEW", fifth(team), new_rules=True)
    protect(team, cid, "p5")
    team.db.execute("ALTER TABLE cycle DISABLE TRIGGER USER")
    team.db.execute("UPDATE cycle SET report_access_level = 'full' WHERE id = %s", (cid,))
    team.db.execute("ALTER TABLE cycle ENABLE TRIGGER USER")
    who = browsers(app_of(team), "hr", "mgr")
    got = who["hr"].get(f"/app/results/export.csv?cycle={cid}")
    assert got.status_code == 200
    rows = list(csv.reader(io.StringIO(got.content.decode("utf-8-sig")), delimiter=";"))
    assert rows[-1] == ["Dev", "4,0", "4,0", "4,3"] and rows[-2][0] == "Відділ"  # no number of reports per department
    assert "Person" not in got.content.decode("utf-8-sig") and "@" not in got.content.decode("utf-8-sig")
    assert who["mgr"].get(f"/app/results/export.csv?cycle={cid}").status_code == 403
    audit = team.db.execute("SELECT detail FROM cycle_audit WHERE action = %s", (cycle_export.AUDIT_ACTION,)).fetchall()
    assert [a["detail"] for a in audit] == ["report 360 anonymous summary csv"]


@needs_db
def test_analytics_wait_for_every_report_and_say_how_many_are_missing(team):  # noqa: F811
    cid = cycle(team, "zzWAIT", same(*FOUR), checked=("p1",), new_rules=True)
    with team.db.transaction():  # the number is for the HR list only
        team.db.execute("SET LOCAL session_replication_role = replica")
        team.db.execute("INSERT INTO cycle_hr_viewer (cycle_id, person_key) VALUES (%s, 'k-hr')", (cid,))
    hr = browsers(app_of(team), "hr")["hr"]
    page = hr.get("/app/heatmap").text
    assert 'id="not-opened"' in page and "ще не відкрито звітів: 4." in page and "Person p" not in page


@needs_db
def test_the_median_of_a_report_leaves_hr_staff_out(team):  # noqa: F811
    cid = cycle(team, "NEW", fifth(team), new_rules=True)
    with team.web() as conn:
        assert len(repo_report.team_reports(conn, cid, mail("p1"), mail("p1"), False)) == 4
        protect(team, cid, "p5")
        assert len(repo_report.team_reports(conn, cid, mail("p1"), mail("p1"), False)) == 3


@needs_db
def test_the_median_on_a_report_of_a_new_cycle_needs_four_others(team):  # noqa: F811
    cid = cycle(team, "NEW", fifth(team), new_rules=True)
    team.db.execute("ALTER TABLE cycle DISABLE TRIGGER USER")
    team.db.execute("UPDATE cycle SET report_access_level = 'full' WHERE id = %s", (cid,))  # so that it can be printed
    team.db.execute("ALTER TABLE cycle ENABLE TRIGGER USER")
    people = browsers(app_of(team), "mgr", "p1")
    reader = people["mgr"]
    url = f"/app/reports/{cid}/{mail('p1')}"
    assert 'id="team-median"' in reader.get(url).text  # four others
    for page in (url, url + "/print"):  # SCR-3: never on one's own report, the printed one included
        own = people["p1"].get(page)
        assert own.status_code == 200 and "median" not in own.text and "Типова оцінка у відділі" not in own.text
    protect(team, cid, "p5")  # three: older cycles show it, a new one does not
    page = reader.get(url)
    assert page.status_code == 200 and 'id="team-median"' not in page.text
    assert 'id="median-few"' in page.text  # 10.1: the missing median has its reason, without a number


@needs_db
def test_the_team_report_is_off_by_default(team):  # noqa: F811
    cid = cycle(team, "NEW", same(*FOUR))
    app = app_of(team)
    mgr = browsers(app, "mgr")["mgr"]
    app.state.team_reports = False
    assert mgr.get(f"{URL}?cycle={cid}").status_code == 403
    assert URL not in mgr.get("/app/team").text


@needs_db
def test_the_team_report_of_a_new_cycle_needs_four_published_reports_without_hr_staff(team):  # noqa: F811
    cid = cycle(team, "NEW", same(2, 4, 4, 5), new_rules=True)
    mgr = browsers(app_of(team), "mgr")["mgr"]
    ctx = context_of(mgr, f"{URL}?cycle={cid}")
    assert (ctx["score"], ctx["median"], ctx["need"], ctx["people"]) == ("3.75", "4.00", 4, 4)
    protect(team, cid, "p4")
    ctx = context_of(mgr, f"{URL}?cycle={cid}")
    assert (ctx["score"], ctx["median"], ctx["people"], ctx["columns"]) == (None, None, 3, [None, None, None])
    assert ctx["without"] == ["Person p4"]


@needs_db
def test_an_assistant_answers_only_about_the_own_report_in_a_new_cycle(team):  # noqa: F811
    cid = cycle(team, "NEW", same(*FOUR), new_rules=True)
    team.db.execute("ALTER TABLE cycle DISABLE TRIGGER USER")
    team.db.execute("UPDATE cycle SET assistant_access = true, report_access_level = 'full' WHERE id = %s", (cid,))
    team.db.execute("ALTER TABLE cycle ENABLE TRIGGER USER")
    app = app_of(team)
    hr, mgr = team.connect_assistant("hr"), team.connect_assistant("mgr")
    for secret, tool, args in ((hr, "report", {"person": mail("p1")}), (hr, "cycle_reports", {}), (hr, "heatmap", {}),
                               (hr, "cycle_summary", {}), (mgr, "team_report", {"person": mail("p1")})):
        assert call(app, secret, tool, cycle=str(cid), **args)[0] is None, tool
    assert call(app, mgr, "team_reports")[0]["reports"] == []
    own, text = call(app, team.connect_assistant("p1"), "my_report", cycle=str(cid))
    assert own, text
    assert own["total"]["average"]["value"] == "3.33"
