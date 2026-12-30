"""Topic scores, totals, weights and levels (core/scoring.py, formula 2) and what they may give away. No database."""
import copy
import itertools
import json
import random
from datetime import datetime, timezone
from fractions import Fraction

import pytest

from veilback.core import scoring
from veilback.core.aggregate import Answer, aggregate_report
from veilback.core.report_build import _two_decimals, report_payload
from veilback.core.team_average import team_median
from veilback.web.screens import cycle_export, heatmap, report, report_export, results, team

EVERYONE = ("self", "manager", "peer", "report")


def payload(scores, names=None, rules=scoring.Rules(), **kw):
    """`scores` = {question: {role: [scores]}} -> the stored report payload of a cycle with score rules."""
    answers = [Answer(role, q, s) for q, groups in scores.items() for role, given in groups.items() for s in given]
    kw.setdefault("second_manager", any("manager2" in g for g in scores.values()))
    made = aggregate_report(answers, questions=list(scores), k=3, manager_count=1, rng=random.Random(1),
                            places=scoring.PLACES, **kw)
    return scoring.add_scores(_two_decimals(report_payload(made)), names or {}, rules)


def view(p, names=None, assigned=None, **kw):
    ids = [q["question"] for q in p["questions"]]
    meta = {q: {"question_id": q, "text": q, "competency": (names or {}).get(q), "scored": True} for q in ids}
    return report.build_view(p, [(q, q) for q in ids], False, assigned, meta, **kw)


def csv_of(p, names=None, **kw):
    ctx = {"report": {"reviewee_name": "Person", "cycle_name": "Cycle", "released_at": datetime(2026, 1, 2, tzinfo=timezone.utc)},
           "view": view(p, names, **kw), "cal": None, "comments_allowed": False}
    return [[str(c) for c in row] for row in report_export.rows_of(ctx)]


ONE = {"q1": {"self": [4], "manager": [5], "peer": [3, 4, 4]}}


# ---- the formula

def test_the_two_worked_examples():
    for rules, expected in ((scoring.Rules(), 4.34), (scoring.Rules(2, 1, 1), 4.56)):
        p = payload(ONE, rules=rules)
        assert p["questions"][0]["groups"]["peer"]["mean"] == 3.67
        assert p["questions"][0]["average"]["mean"] == p["total"]["average"]["mean"] == expected


def test_a_group_that_was_not_asked_leaves_the_sum_and_the_weights_and_is_never_a_zero():
    roles = {"q1": ("self", "peer", "report")}
    p = payload({"q1": {"self": [1], "peer": [3, 4, 4]}}, question_roles=roles)
    assert p["total"]["average"]["mean"] == 3.67
    assert p["total"]["groups"]["manager"] == {"shown": False, "asked": False}


def test_only_a_self_review_gives_no_score():
    p = payload({"q1": {"self": [4]}})
    assert p["total"]["average"] == {"shown": False} and p["total"]["groups"]["self"]["mean"] == 4


def test_two_managers_are_one_group_with_their_own_columns():
    p = payload({"q1": {"manager": [5], "manager2": [4], "peer": [3, 3, 3]}})
    assert p["total"]["average"]["mean"] == 3.75  # (4.5 + 3) / 2, not (5 + 4 + 3) / 3
    assert [p["total"]["groups"][g]["mean"] for g in ("manager", "manager2")] == [5, 4]
    only_one = payload({"q1": {"manager": [], "manager2": [4], "peer": [3, 3, 3]}}, second_manager=True)
    assert only_one["total"]["average"]["mean"] == 3.5


def test_topics_and_totals_use_the_rounded_figures_of_the_step_before():
    scores = {"a1": {"manager": [5], "peer": [3, 4, 4]}, "a2": {"manager": [4], "peer": [5, 5, 4]},
              "b1": {"manager": [2], "peer": [1, 2, 2]}, "lone": {"manager": [3], "peer": [3, 3, 4]}}
    p = payload(scores, {"a1": "Work", "a2": " work ", "b1": "Words"})
    work, words = p["topics"]
    assert (work["name"], work["questions"], words["name"]) == ("Work", ["a1", "a2"], "Words")
    assert (work["groups"]["peer"]["mean"], work["average"]["mean"]) == (4.17, 4.34)  # (3.67 + 4.67)/2; (4.5 + 4.17)/2
    assert (words["average"]["mean"], p["questions"][3]["average"]["mean"]) == (1.84, 3.17)  # (2 + 1.67)/2; (3 + 3.33)/2
    assert p["total"]["average"]["mean"] == 3.12  # (4.34 + 1.84 + 3.17) / 3
    assert p["total"]["groups"]["peer"]["mean"] == 3.06  # (4.17 + 1.67 + 3.33) / 3 = 3.0567


def test_rounding_is_half_up_on_the_exact_value():
    assert [scoring.round2(x) for x in (4.335, 1.005, 2.675, Fraction(8, 3), 3)] == [4.34, 1.01, 2.68, 2.67, 3.0]


def test_a_group_with_weight_zero_is_shown_and_does_not_count():
    p = payload(ONE, rules=scoring.Rules(0, 1, 1))
    assert p["total"]["average"]["mean"] == 3.67 and p["total"]["groups"]["manager"]["mean"] == 5
    lonely = payload({"q1": {"manager": [5]}}, rules=scoring.Rules(0, 1, 1), question_roles={"q1": ("self", "manager")})
    assert view(lonely)["total"]["average"] == {"shown": False, "none": True}  # «none», not «hidden»
    hidden = payload({"q1": {"manager": [5], "peer": [1, 2]}}, rules=scoring.Rules(0, 1, 1))
    assert hidden["total"]["average"] == {"shown": False}


@pytest.mark.parametrize("bad", [(0, 0, 0), (11, 1, 1), (-1, 1, 1), (1.5, 1, 1), (True, 1, 1), (1, 1, 1, 4, 4), (1, 1, 1, 1, 4),
                                 (1, 1, 1, 3, 5.01)])
def test_rules_that_make_no_sense_are_refused(bad):
    with pytest.raises(ValueError):
        scoring.Rules(*bad)


def test_unknown_stored_rules_are_an_error_not_a_guess():
    assert scoring.rules_of(None) is None and scoring.rules_of(scoring.Rules(3, 2, 1).stored()) == scoring.Rules(3, 2, 1)
    for raw in ({"formula": 3}, {}, "x"):
        with pytest.raises(ValueError):
            scoring.rules_of(raw)


def test_levels_and_their_limits():
    rules = scoring.Rules()
    assert [scoring.level(v, rules) for v in (1, 3.0, 3.01, 3.99, 4.0, 5)] == ["low", "low", "medium", "medium", "high", "high"]


# ---- what the figures may give away

def random_cycle(rng):
    names = {f"q{i}": rng.choice([None, "A", "B"]) for i in range(rng.randint(1, 5))}
    scores = {q: {"self": [rng.randint(1, 5)][:rng.randint(0, 1)], "manager": [rng.randint(1, 5)][:rng.randint(0, 1)],
                  "manager2": [rng.randint(1, 5)][:rng.randint(0, 1)],
                  "peer": [rng.randint(1, 5) for _ in range(rng.randint(0, 6))],
                  "report": [rng.randint(1, 5) for _ in range(rng.randint(0, 6))]} for q in names}
    rules = scoring.Rules(rng.randint(0, 3), rng.randint(0, 3), rng.randint(1, 3))
    return scores, names, rules


def test_no_figure_anywhere_changes_with_the_answers_of_a_hidden_group():
    """The proof that a hidden group cannot be worked back out of anything: whatever its one or two answers are, and
    however many of them there are, the stored report is the same to the byte, so every screen and export made of it is."""
    rng, tried = random.Random(20), 0
    for _ in range(400):
        scores, names, rules = random_cycle(rng)
        base = payload(scores, names, rules, second_manager=True)
        for q, role in itertools.product(scores, ("peer", "report")):
            if len(scores[q][role]) < 3:
                other = copy.deepcopy(scores)
                other[q][role] = [rng.randint(1, 5) for _ in range(rng.randint(0, 2))]
                assert json.dumps(payload(other, names, rules, second_manager=True)) == json.dumps(base)
                tried += 1
    assert tried > 300


def test_every_score_can_be_made_from_the_shown_question_figures_alone():
    """So a topic score or a total says nothing that the rows of the same table do not say. Counts are not used either."""
    rng = random.Random(21)
    for _ in range(200):
        scores, names, rules = random_cycle(rng)
        p = payload(scores, names, rules, second_manager=True)
        bare = {"questions": [{"question": q["question"], "groups": {
            g: {k: c[k] for k in ("shown", "mean", "asked", "places") if k in c} for g, c in q["groups"].items()}} for q in p["questions"]],
            "total": {"groups": dict.fromkeys(p["total"]["groups"])}}
        again = scoring.add_scores(bare, names, rules)
        assert (again["topics"], again["total"]["groups"], again["total"]["average"]) == (
            p["topics"], p["total"]["groups"], p["total"]["average"])


def test_why_a_topic_is_not_the_mean_of_all_its_answers():
    """Worked example of docs/anonymity.md: 3 colleagues answered q1 and 2 of them q2, so q2 is hidden. The mean of all
    five answers next to the shown 4.33 would give the sum of the two hidden answers, in every possible case."""
    p = payload({"q1": {"peer": [5, 4, 4]}, "q2": {"peer": [1, 2]}}, {"q1": "A", "q2": "A"})
    topic = p["topics"][0]["groups"]["peer"]
    assert topic["mean"] == p["questions"][0]["groups"]["peer"]["mean"] == 4.33
    for q1 in itertools.combinations_with_replacement(range(1, 6), 3):
        first = scoring.round2(Fraction(sum(q1), 3))
        found = {hidden for hidden in range(2, 11) if any(
            scoring.round2(Fraction(s, 3)) == first and scoring.round2(Fraction(s + hidden, 5)) == scoring.round2(Fraction(sum(q1) + 3, 5))
            for s in range(3, 16))}
        assert found == {3}  # what such a figure would have told


def test_the_number_of_answers_per_question_does_not_show():
    """Four colleagues, one skipped q2: the mean of all answers would be 4.14 with a skip and 4.13 without one, and a reader
    who is one of the four (own score 2, shown 4.00) would know that both others who answered gave 5."""
    names = {"q1": "A", "q2": "A"}
    skipped = payload({"q1": {"peer": [5, 4, 4, 4]}, "q2": {"peer": [2, 5, 5]}}, names)
    everyone = payload({"q1": {"peer": [5, 4, 4, 4]}, "q2": {"peer": [2, 5, 5, 4]}}, names)
    assert skipped["topics"] == everyone["topics"] and skipped["total"] == everyone["total"]


def test_two_decimals_of_a_small_group_say_no_more_than_one_did_when_everyone_answered():
    for n in range(3, 11):
        for places in (1, 2):
            seen = {round(float(Fraction(s, n)) + 1e-9, places) for s in range(n, 5 * n + 1)}
            assert len(seen) == 4 * n + 1  # the sum was known already with one decimal


# ---- the median of the department

def test_the_median_needs_three_other_people_and_never_leaves_one_or_two_unknown():
    assert team_median([(3.0, False), (4.0, False)]) is None
    assert team_median([(3.0, False), (4.01, False), (5.0, False)]) == 4.01
    assert team_median([(3.0, False), (4.0, False), (None, False)]) is None
    assert team_median([(3.0, True), (4.0, True), (5.0, False)]) is None
    assert team_median([(3.0, True), (4.0, True), (5.0, True)]) == 4.0
    assert team_median([(2.0, False), (3.33, False), (3.34, False), (5.0, False)]) == 3.34  # 3.335, half up


# ---- every reader takes the stored figure

def test_the_report_and_its_csv_show_scores_levels_weights_and_the_median():
    names = {"q1": "Work", "q2": "Work"}
    p = payload({"q1": ONE["q1"], "q2": {"self": [2], "manager": [2], "peer": [2, 3, 3]}}, names)
    others = [{"payload": payload({"q1": {"manager": [n]}}), "known": False} for n in (2, 3, 5)]
    v = view(p, names, {"self": 1, "manager": 1, "peer": 3}, team=others)
    head = v["sections"][0]["head"]
    assert (head["average"]["text"], head["average"]["level"], head["average"]["cls"]) == ("3.34", "середній", "s3")
    assert (head["cells"]["peer"]["text"], head["cells"]["peer"]["cls"], head["diff"]) == ("3.17", "", "\u22120.34")
    assert "level" not in v["rows"][0]["average"]  # a question of a topic is not a score with a level
    assert (v["total"]["average"]["text"], v["median"], v["team"]) == ("3.34", "3.00", False)
    assert all("team" not in r for r in [*v["rows"], v["total"]])
    page = report.templates.get_template("_score_note.html").render(view=v)
    assert "3.00" in page and "Ваги груп" not in page  # the weights are under the page's «Докладніше»
    rows = csv_of(p, names, assigned={"self": 1, "manager": 1, "peer": 3}, team=others)
    head = next(r for r in rows if r and r[0] == "Компетенція")
    assert head[:3] == ["Компетенція", "Середнє", "Рівень"]
    assert ["Загалом", "3,34", "середній"] == next(r for r in rows if r and r[0] == "Загалом")[:3]
    assert ["Типова оцінка у відділі", "3,00"] in rows and ["Ваги груп", "Керівник: 1", "Колеги: 1", "Підлеглі: 1"] in rows


def test_the_results_table_the_team_page_and_the_nine_box_show_the_same_total():
    p = payload(ONE)
    row = {"reviewee": "a@x.test", "name": "A", "payload": p, "display_name": "A", "released": True,
           "released_at": datetime(2026, 1, 2), "acknowledged_at": None, "cycle_id": 1, "link_key": "k"}
    assert results.calibration([row])[0]["calc"]["text"] == "4.34"
    assert team.report_row(row)["avg"]["text"] == "4.34" and team.report_row(row)["avg"]["level"] == "високий"
    assert heatmap.result_value(row) == 4.34


def test_the_cycle_csv_ends_with_the_level():
    p = payload(ONE)
    lines = list(cycle_export.person_rows({"name": "A", "department": None, "calibrated": None}, view(p), levels=True))
    assert lines[-1][3:5] == ["Загалом", "4,34"] and lines[-1][-1] == "високий"
    assert "Рівень" in cycle_export.to_csv("C", lines, levels=True).decode("utf-8-sig").splitlines()[2]


def test_the_heat_map_uses_topic_scores_with_one_decimal_and_keeps_the_floor_of_three():
    names = {"q1": "Work", "q2": "Work", "q3": None}
    questions = [{"question_id": q, "text": q, "competency": c} for q, c in names.items()]
    people = [payload({"q1": {"manager": [n]}, "q2": {"manager": [n]}, "q3": {"manager": [n] if n > 1 else []}}, names)
              for n in (1, 4, 5)]
    reports = [{"department": "D", "payload": p} for p in people]
    columns, rows = heatmap.topic_columns(questions, reports)
    heat = heatmap.heatmap(columns, rows)
    assert [c["text"] for c in columns] == ["Work", "q3"]
    assert [c and c["text"] for c in heat[0]["cells"]] == ["3.3", None]  # q3: two people have a score
    assert heatmap.topic_columns(questions, [{"department": "D", "payload": {"questions": []}}])[0] is questions


def earlier(p, names=None):
    return {"cycle_name": "Before", "released_at": datetime(2025, 1, 2), "payload": p,
            "questions": [{"question_id": q["question"], "text": q["question"], "competency": (names or {}).get(q["question"]), "scored": True}
                          for q in p["questions"]]}


def test_cycles_of_different_formulas_or_weights_are_not_compared():
    old = report_payload(aggregate_report([Answer("manager", "q1", 3)], questions=["q1"], k=3, manager_count=1))
    now = payload(ONE)
    for a, b in ((now, old), (old, now), (now, payload(ONE, rules=scoring.Rules(2, 1, 1)))):
        got = view(a, previous=earlier(b))["trend"]
        assert got["differs"] and got["sections"] == []
    assert any("по-різному" in str(r) for r in csv_of(now, previous=earlier(old)))
    levels = scoring.Rules(1, 1, 1, 2.0, 3.0)  # other limits of the levels do not change a figure
    assert not view(now, previous=earlier(payload(ONE, rules=levels)))["trend"]["differs"]


def test_the_comparison_of_a_topic_is_of_the_two_scores_the_reports_show():
    names = {"q1": "Work", "q2": "Work"}
    now = payload({"q1": {"manager": [5]}, "q2": {"manager": [4]}}, names)
    before = payload({"q1": {"manager": [3]}, "other": {"manager": [2]}}, {"q1": "work", "other": "Work"})
    section = view(now, names, previous=earlier(before, {"q1": "work", "other": "Work"}))["trend"]["sections"][0]
    assert section["head"] == {"known": True, "now": "4.50", "before": "2.50", "diff": "+2.00"}
    assert [r["known"] for r in section["rows"]] == [True, False]
    assert section["rows"][1]["state"] == "нове питання"  # 11.9
    # 11.2: a topic with nothing to compare with shows no change at its questions either
    renamed = view(now, names, previous=earlier(payload({"q1": {"manager": [3]}}, {"q1": "Other"}), {"q1": "Other"}))
    [topic] = renamed["trend"]["sections"]
    assert not topic["head"]["known"]
    assert [(r["known"], r["state"]) for r in topic["rows"]] == [(False, "не порівнюється"), (False, "нове питання")]


def test_an_older_report_keeps_its_figures_words_and_columns():
    old = report_payload(aggregate_report([Answer("manager", "q1", 5), *[Answer("peer", "q1", s) for s in (3, 4, 4)]],
                                          questions=["q1"], k=3, manager_count=1))
    v = view(old)
    assert (v["total"]["average"]["text"], "scoring" in v, "median" in v) == ("4.0", False, False)
    assert "level" not in v["total"]["average"] and v["total"]["average"]["cls"] == "s4"
    assert "Рівень" not in {c for row in csv_of(old) for c in row}


def test_the_whole_page_the_print_view_and_the_file_render_with_the_new_scores(monkeypatch):
    from test_surveys_report_export import read_csv, signed_in
    made = {}

    def new_formula(row):
        ids = [q["question"] for q in row["payload"]["questions"]]
        made.update(payload({q: ONE["q1"] for q in ids}))
        row["payload"] = made

    client, url, _, _ = signed_in(monkeypatch, "ann@x.test", mutate=new_formula)
    page = client.get(url)
    assert page.status_code == 200 and '<span class="chip s5">4.34 · високий</span>' in page.text
    assert 'id="score-note"' in page.text and '<span class="chip ">3.67</span>' in page.text
    assert "Ваги груп: Керівник — 1" in page.text
    assert "4.34 · високий" in client.get(url + "/print").text
    assert next(r for r in read_csv(client.get(url + "/export.csv")) if r and r[0] == "Загалом")[1:3] == ["4,34", "високий"]
    client.cookies.set("sv-lang", "en", path="/app")
    assert "4.34 · high" in client.get(url).text and "Group weights: Manager — 1; Peers — 1; Direct reports — 1." in client.get(url).text
