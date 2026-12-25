"""Comparison of two cycles, the team score, and what they must never let anybody work out (core/cycle_compare.py)."""
import copy
import random

import pytest

from veilback.core import cycle_compare as cc
from veilback.core.competency_map import end, key, notes, refusal

RULES = ("mean of topics", 1, 1, 1)
SAME = {"rules_now": RULES, "rules_before": RULES}


def person(total, topics=(), can_open=True):
    return {"can_open": can_open, "total": total, "topics": list(topics)}


def by_name(rows):
    return {r["name"]: r for r in rows}


# --- the names ---------------------------------------------------------------------------------------------------

def test_a_name_is_read_as_the_end_of_its_chain_and_a_circle_joins_nothing():
    links = {"a": "b", "b": "c"}
    assert [end(links, k) for k in ("a", "b", "c", "x")] == ["c", "c", "c", "x"]
    assert end({"a": "b", "b": "a"}, "a") == "a" and end({"a": "b", "b": "a"}, "b") == "b"
    assert key("  Робота   в КОМАНДІ ") == "робота в команді" and key(None) == ""


def test_a_link_is_refused_when_it_leads_nowhere_back_or_twice():
    known, links = ["a", "b", "c", "d"], {"a": "b", "b": "c"}
    assert refusal(links, known, "D", " c ") is None
    assert refusal(links, known, "d", "never used") == "unknown" == refusal(links, known, "", "a")
    assert refusal(links, known, "c", "C ") == "same"
    assert refusal(links, known, "a", "d") == "taken"
    assert refusal(links, known, "c", "a") == "circle" == refusal(links, known, "c", "b")


def test_hr_is_told_about_a_dead_end_and_about_two_names_in_one_form():
    links = {"a": "b", "b": "c"}
    assert notes(links, [{"a"}, {"c"}], "a") == {"end": "c", "nowhere": False, "together": False}
    assert notes(links, [{"a"}, {"b"}], "a")["nowhere"]
    assert notes(links, [{"a", "c"}], "a")["together"] and not notes(links, [{"a", "c"}], "b")["together"]


# --- one person --------------------------------------------------------------------------------------------------

def test_only_common_competencies_count_and_the_rest_is_new_or_not_rated():
    now = [("Команда", 4.34), ("Планування", 4.0), ("Наставництво", 5.0), ("Якість", None)]
    before = [("команда ", 4.0), ("Організація", 3.5), ("Якість", 1.0), ("Відвага", 1.0)]
    out = cc.compare_person(now, before, {key("Організація"): key("Планування")}, **SAME)
    rows = by_name(out["rows"])
    assert [(r["name"], r["state"], r["diff"]) for r in out["rows"]] == [
        ("Команда", cc.BOTH, 0.34), ("Планування", cc.BOTH, 0.5), ("Наставництво", cc.NEW, None),
        ("Якість", cc.NOT_RATED, None), ("Відвага", cc.NOT_RATED, None)]
    assert rows["Планування"]["was"] == "Організація" and rows["Команда"]["was"] is None
    # 4.17 and 3.75: neither the 5.0 of the new one nor the 1.0 of the dropped ones is in the total
    assert out["total"] == {"now": 4.17, "before": 3.75, "diff": 0.42, "topics": 2}


def test_nothing_in_common_gives_no_total_and_other_rules_give_no_difference():
    assert cc.compare_person([("A", 4.0)], [("B", 4.0)], {}, **SAME)["total"] is None
    for other in (("mean of topics", 2, 1, 1), None):
        out = cc.compare_person([("A", 4.0)], [("A", 3.0)], {}, rules_now=RULES, rules_before=other)
        assert out["rules_differ"] and out["total"] is None
        assert (out["rows"][0]["now"], out["rows"][0]["before"], out["rows"][0]["diff"]) == (4.0, 3.0, None)
    assert cc.compare_person([("A", 4.0)], [("A", 3.0)], {}, rules_now=None, rules_before=None)["rules_differ"]


def test_two_names_of_one_form_that_mean_the_same_are_not_compared():
    out = cc.compare_person([("C", 4.0), ("D", 3.0)], [("A", 2.0), ("B", 5.0), ("D", 3.0)], {"a": "c", "b": "c"}, **SAME)
    assert [(r["name"], r["state"]) for r in out["rows"]] == [
        ("C", cc.UNCLEAR), ("A", cc.UNCLEAR), ("B", cc.UNCLEAR), ("D", cc.BOTH)]
    assert out["total"]["topics"] == 1


# --- the team ----------------------------------------------------------------------------------------------------

def test_the_team_score_needs_three_people():
    team = {"a": person(3.0), "b": person(3.5), "c": person(4.01)}
    assert cc.team_score(team) == {"score": 3.5, "people": 3, "without": []}  # 3.50333...
    assert cc.team_score({**team, "c": person(None)}) == {"score": None, "people": 2, "without": ["c"]}
    assert cc.team_score({}) == {"score": None, "people": 0, "without": []}


def test_a_team_is_compared_over_the_same_people_and_their_common_competencies():
    def two(a, b):
        return [("A", a), ("B", b)]

    now = {"a": person(4.0, two(4, 4)), "b": person(3.0, two(3, 3)), "c": person(5.0, two(5, 5)),
           "joined": person(1.0, two(1, 1))}
    before = {"a": person(3.0, two(3, 3)), "b": person(3.0, two(3, 3)), "c": person(4.0, [("A", 4), ("Z", 1)]),
              "left": person(1.0, two(1, 1))}
    out = cc.compare_team(now, before, {}, **SAME)
    assert out["people"] == ["a", "b", "c"] and out["without"] == ["joined", "left"]
    assert out["total"] == {"now": 4.0, "before": 3.33, "diff": 0.67, "people": 3}
    rows = by_name(out["rows"])
    assert (rows["A"]["state"], rows["A"]["now"], rows["A"]["before"], rows["A"]["diff"]) == (cc.BOTH, 4.0, 3.33, 0.67)
    assert rows["B"]["state"] == cc.FEW and rows["B"]["now"] is None and rows["B"]["diff"] is None
    assert rows["Z"]["state"] == cc.NOT_RATED and rows["Z"]["before"] is None  # one person: no figure
    two_people = {k: before[k] for k in ("a", "b")}
    assert cc.compare_team(now, two_people, {}, **SAME)["rows"] == []
    assert cc.compare_team(now, two_people, {}, **SAME)["total"] is None


def test_a_new_competency_of_the_team_has_a_figure_but_no_difference_and_other_rules_neither():
    now = {k: person(4.0, [("A", 4), ("N", 2)]) for k in "abc"}
    before = {k: person(3.0, [("A", 3)]) for k in "abc"}
    rows = by_name(cc.compare_team(now, before, {}, **SAME)["rows"])
    assert rows["N"]["state"] == cc.NEW and rows["N"]["now"] == 2.0 and rows["N"]["diff"] is None
    out = cc.compare_team(now, before, {}, rules_now=RULES, rules_before=("old",))
    assert out["rules_differ"] and out["total"] is None and by_name(out["rows"])["A"]["diff"] is None


# --- privacy: can a hidden total be computed? --------------------------------------------------------------------

def test_the_subtractions_that_the_rule_closes_really_work():
    """The reason for the rule, with numbers: naive figures, as if every report of the team went in."""
    totals = {"a": 3.12, "b": 3.55, "c": 4.08, "leaver": 2.27}
    whole, same = cc.mean(list(totals.values())), cc.mean([totals[k] for k in "abc"])
    assert (whole, same) == (3.26, 3.58)  # what two lines of one page would show
    assert round(whole * 4 - same * 3, 2) == 2.30  # the leaver's hidden 2.27, never further off than 0.005 * 7
    assert round(same * 3 - 3.12 - 3.55, 2) == 4.07  # own total and one colleague's known: the third one's 4.08
    # one person without the fifth competency: the total and the five competency rows of ONE page give their total
    full = [[3, 4, 2, 5, 4], [4, 4, 3, 3, 5], [5, 3, 4, 4, 2]]
    hole = [2, 3, 2, 1]
    total_sum = sum(sum(p) / 5 for p in full) + sum(hole) / 4
    topic_sums = [sum(p[i] for p in full) + (hole[i] if i < 4 else 0) for i in range(5)]
    assert abs(5 * (total_sum - sum(topic_sums) / 5) - sum(hole) / 4) < 1e-9


@pytest.mark.parametrize("flag", [False, None, "yes", 1])
def test_a_report_the_reader_cannot_open_is_the_same_as_no_report(flag):
    team = {"a": person(3.0), "b": person(3.5), "c": person(4.0), "hidden": person(1.0, can_open=flag)}
    none = {**team, "hidden": {}}
    assert cc.team_score(team) == cc.team_score(none) == {"score": 3.5, "people": 3, "without": ["hidden"]}


def test_whatever_a_hidden_report_holds_no_team_figure_changes():
    """Non-interference: if this holds, nothing about a hidden report can be computed from the figures, alone or
    together, for any joining, leaving, missing competency or known total."""
    rnd = random.Random(20)
    names = ["A", "B", "C", "D", "E"]

    def figure():
        return None if rnd.random() < 0.15 else round(rnd.uniform(1, 5), 2)

    def report(can_open):
        return person(figure(), [(n, figure()) for n in rnd.sample(names, rnd.randint(1, 5))], can_open)

    shown = 0
    for _ in range(400):
        cycles = [{k: report(rnd.random() < 0.9) for k in "abcdefghijkl" if rnd.random() < 0.9} for _ in range(2)]
        other = copy.deepcopy(cycles)
        for team in other:
            for k, p in team.items():
                if not p["can_open"]:
                    team[k] = report(False)
        links = rnd.choice([{}, {"e": "a"}, {"d": "e"}])
        assert [cc.team_score(t) for t in cycles] == [cc.team_score(t) for t in other]
        out = cc.compare_team(*cycles, links, **SAME)
        assert out == cc.compare_team(*other, links, **SAME)
        shown += out["total"] is not None
    assert shown > 200  # the test looked at real figures, not at empty pages
