"""RESULTSFIX: overall excludes self, one rounding, complementary band suppression, no-answer
reviewees. Pure logic, no DB."""
import decimal
from datetime import datetime, timezone
import random

from veilback.web.screens import heatmap, results
from veilback.core.aggregate import Answer, aggregate_report
from veilback.core.rounding import fmt1, round_half_up
from veilback.jobs.aggregate_destroy import unanswered_count


def _agg(answers, qs=("q1",), manager_count=1):
    return aggregate_report(answers, questions=qs, k=3, manager_count=manager_count, rng=random.Random(1))


def test_a2_overall_excludes_self():  # rule: A2, A8
    rep = _agg([Answer("manager", "q1", 3), Answer("self", "q1", 5)])
    assert rep.questions[0].groups["self"].mean == 5.0  # self stays its own column
    assert rep.questions[0].average.mean == 3.0 and rep.total.average.mean == 3.0
    assert _agg([Answer("self", "q1", 5)]).total.average.shown is False  # self alone gives no overall


def test_a8_total_is_the_mean_of_unrounded_means_rounded_once():  # rule: A8
    # per-question means 3.75 / 3.75 / 4.0 (peers, n=4/4/3): rounded first would give 3.9, unrounded 3.833 -> 3.8
    ans = ([Answer("peer", "q1", s) for s in (4, 4, 4, 3)] + [Answer("peer", "q2", s) for s in (4, 4, 4, 3)]
           + [Answer("peer", "q3", s) for s in (4, 4, 4, 4)])
    # 3.75 for q1/q2, 4.0 for q3: use 4 peers so all shown
    rep = _agg(ans, qs=("q1", "q2", "q3"))
    assert [q.average.mean for q in rep.questions] == [3.8, 3.8, 4.0]
    assert rep.total.average.mean == 3.8 and rep.total.groups["peer"].mean == 3.8


def test_rounding_is_half_up_everywhere():  # rule: A4
    assert round_half_up(3.85) == 3.9 and fmt1(decimal.Decimal("3.85")) == "3.9" and fmt1(2.25) == "2.3"
    assert heatmap.heat_class(3.65) == "h3" and heatmap.heat_class(3.649) == "h2"  # 3.65 shows as 3.7 -> h3
    assert results.parse_calibration({"c:a": "3.25", "w:a": "why"}, [{"reviewee": "a", "name": "A", "calc_value": None}]) \
        == [("a", decimal.Decimal("3.3"), "why")]


def _rep(avg):
    return {"department": "X", "calibrated": None, "payload": {"total": {"average": {"shown": True, "mean": avg}}}}


def test_m7_one_small_band_blanks_the_smallest_other_too():  # rule: M7
    reps = [_rep(4.5)] * 12 + [_rep(3.6)] * 7 + [_rep(2.0)]
    assert [b["n"] for b in heatmap.performance(reps, k=3)] == [12, None, None]
    reps = [_rep(4.5)] * 12 + [_rep(3.6)] * 7 + [_rep(2.0)] * 4  # nothing under k: all shown
    assert [b["n"] for b in heatmap.performance(reps, k=3)] == [12, 7, 4]
    reps = [_rep(4.5)] * 12 + [_rep(3.6)] * 1 + [_rep(2.0)] * 1  # two under k: just those two
    assert [b["n"] for b in heatmap.performance(reps, k=3)] == [12, None, None]


def test_no_report_reviewees_are_counted_and_listed():  # rule: V1
    assigned = {("a@x", "self"): 1, ("a@x", "peer"): 3, ("b@x", "self"): 1}
    assert unanswered_count(assigned, {"a@x": {}}) == 1
    rows = results.unanswered_rows([{"reviewee": "b@x", "name": "Bob"}])
    assert results.NO_ANSWERS in rows[0]["name"] and rows[0]["calc"]["shown"] is False


def test_the_calibration_date_is_the_kyiv_one():
    row = {"reviewee": "a", "name": "A", "payload": {}, "calibrated": None, "calibration_reason": None,
           "released_at": None, "calibrated_by": "HR", "calibrated_at": datetime(2026, 12, 23, 23, 30, tzinfo=timezone.utc)}
    assert results.calibration([row])[0]["at"].strftime("%d.%m.%Y") == "24.12.2026"
