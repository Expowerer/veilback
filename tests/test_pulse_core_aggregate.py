import random

import pytest

from veilback.core import pulse_aggregate as pa
from veilback.core.pulse_aggregate import (
    SegmentCell,
    aggregate_wave,
    enps,
    segment_trend_allowed,
    suppress_segments,
    trend_total,
    uniformity_hides,
)

QS = {"enps": "nps11", "q1": "agree5"}


def wave(enps_scores, q1_scores=None):
    q1_scores = q1_scores if q1_scores is not None else [3] * len(enps_scores)
    return [{"enps": e, "q1": q} for e, q in zip(enps_scores, q1_scores)]


def test_enps_buckets_and_score():
    e = enps([10, 9, 8, 7, 6, 0, None])
    assert (e.n, e.promoters, e.passives, e.detractors) == (6, 2, 2, 2)
    assert e.score == 0 and e.promoters_pct == 33.3
    assert enps([9] * 3 + [0]).score == 50  # 100*(3-1)/4
    assert enps([None, None]) is None


def test_enps_rounds_half_up_from_unrounded_counts():
    # 100*(1-0)/8 = 12.5 -> 13 ; negative: -12.5 -> -13 (half away from zero)
    assert enps([9] + [8] * 7).score == 13
    assert enps([0] + [8] * 7).score == -13


def test_thresholds_and_floor():
    assert (pa.K_TOTAL, pa.K_SEG, pa.K_THEME, pa.K_DELTA) == (10, 5, 5, 3)
    with pytest.raises(ValueError):
        aggregate_wave(wave([9] * 10), QS, k_total=9)
    with pytest.raises(ValueError):
        suppress_segments({"a": [1] * 9}, "agree5", k_seg=4)
    with pytest.raises(ValueError):
        segment_trend_allowed(None, None, k_delta=2)
    assert aggregate_wave(wave([9] * 12), QS, k_total=12) is not None  # raising is allowed


def test_p8_abandoned_below_k_total():
    assert aggregate_wave(wave([9] * 9), QS) is None
    assert aggregate_wave([], QS) is None
    assert aggregate_wave(wave([9] * 10), QS).received == 10


def test_total_result_and_agree_distribution_and_blank_question_hidden():
    subs = wave([10] * 6 + [0] * 4, [5, 5, 4, 4, 3, 3, 2, 1, 1, 1])
    r = aggregate_wave(subs, QS)
    e, q1 = r.questions
    assert e.shown and e.enps.score == 20 and e.enps.n == 10
    assert q1.agree.mean == 2.9 and q1.agree.distribution == {1: 3, 2: 1, 3: 2, 4: 2, 5: 2}
    subs[0]["q1"] = None  # 9 answered: that question alone is hidden, wave still counts
    r = aggregate_wave(subs, QS)
    assert r.received == 10 and not r.questions[1].shown and r.questions[1].agree is None and r.questions[0].shown


def test_p2_trend_only_for_passed_waves():
    w1 = aggregate_wave(wave([9] * 10), QS)
    w2 = aggregate_wave(wave([9] * 4), QS)  # abandoned
    w3 = aggregate_wave(wave([0] * 10), QS)
    pts = trend_total([(3, w3), (2, w2), (1, w1)], "enps")
    assert [(p.wave_no, p.value) for p in pts] == [(1, 100.0), (3, -100.0)]
    assert [p.wave_no for p in trend_total([(1, w1), (2, w2)], "q1")] == [1]


def test_p7_segment_threshold_and_p9_score_only():
    out = suppress_segments({"a": [9] * 5 + [8], "b": [0] * 4 + [9], "c": [9] * 2, "d": [7] * 3}, "nps11")
    assert out["a"].shown and out["a"].n == 6 and out["a"].score == 83.0
    assert out["b"].shown and out["c"] == SegmentCell("c", False)
    assert not hasattr(out["a"], "distribution")


@pytest.mark.parametrize("scale,scores", [("nps11", [10] * 3 + [9] * 3), ("nps11", [0] * 6), ("agree5", [5] * 6),
                                           ("agree5", [1] * 6)])
def test_a_uniform_extreme_cell_is_hidden(scale, scores):
    mixed = [3, 4, 3, 4, 3, 4] if scale == "agree5" else [9, 8, 3, 9, 8, 3]
    out = suppress_segments({"u": scores, "m": mixed, "n": mixed + [2]}, scale)
    assert not out["u"].shown and out["u"].n is None and out["u"].score is None
    # alone in the remainder it would be read off "total minus shown": the smallest other cell goes too
    assert not out["m"].shown and out["n"].shown


def test_a_uniform_remainder_of_two_small_cells_takes_another_cell():
    out = suppress_segments({"a": [3, 4, 5, 3, 4, 3], "b": [5] * 3, "c": [5] * 2, "d": [3, 4, 3, 4, 3, 4, 2]}, "agree5")
    assert [out[x].shown for x in "abcd"] == [False, False, False, True]


def test_p5_complementary_suppression_smallest_shown_hidden():
    # hidden total 2 < 5: smallest shown ("b", 5) goes too; hidden total 7 now
    out = suppress_segments({"a": [3] * 9, "b": [3] * 5, "c": [3] * 2}, "agree5")
    assert [out[x].shown for x in "abc"] == [True, False, False]
    assert out["b"].n is None and out["b"].score is None
    # hidden total >= k: nothing extra hidden
    out = suppress_segments({"a": [3] * 9, "b": [3] * 5, "c": [3] * 4, "d": [3] * 4}, "agree5")
    assert [out[x].shown for x in "abcd"] == [True, True, False, False]
    # blanks do not count toward n_valid
    out = suppress_segments({"a": [3] * 4 + [None] * 9, "b": [3] * 9, "c": [3] * 7, "d": [3] * 1}, "agree5")
    assert not out["a"].shown and out["b"].shown and out["c"].shown and not out["d"].shown  # 4+1 hidden = 5 >= k


def _uniform(scores, scale):
    if scale == "nps11":
        return abs(enps(scores).score) == 100
    return pa.agree_summary(scores).mean in (1.0, 5.0)


@pytest.mark.parametrize("scale,lo,hi", [("agree5", 1, 5), ("nps11", 0, 10)])
def test_p5_property_hidden_remainder_is_empty_or_large_and_not_uniform(scale, lo, hi):
    rng = random.Random(42)
    for _ in range(3000):
        scores = {}
        for i in range(rng.randint(1, 8)):
            n = rng.randint(0, 12)
            one = rng.choice([lo, hi, None, None])  # half of the cells are uniform at an end
            scores[f"s{i}"] = [one if one is not None else rng.randint(lo, hi) for _ in range(n)]
        out = suppress_segments(scores, scale)
        for lab, c in out.items():
            if c.shown:
                assert c.n >= pa.K_SEG and not _uniform(scores[lab], scale)
            else:
                assert c.n is None and c.score is None
        rest = [s for lab, c in out.items() if not c.shown for s in scores[lab]]
        if any(c.shown for c in out.values()) and rest:
            assert len(rest) >= pa.K_SEG and not _uniform(rest, scale)


def test_p3_segment_trend_gate():
    def cell(n):
        return SegmentCell("x", True, n, 1.0)

    assert segment_trend_allowed(cell(8), cell(8))
    assert not segment_trend_allowed(cell(8), cell(9))  # delta 1
    assert not segment_trend_allowed(cell(8), cell(10))  # delta 2
    assert segment_trend_allowed(cell(8), cell(11))  # delta == k_delta
    assert not segment_trend_allowed(cell(4), cell(4)) and not segment_trend_allowed(cell(8), SegmentCell("x", False))
    assert not segment_trend_allowed(None, cell(8))


def test_a_uniform_cell_or_size_only_remainder_is_reported():
    mixed = [3, 4, 3, 4, 3]
    assert not uniformity_hides({"a": mixed, "b": mixed + [2], "c": mixed + [2] * 4}, "agree5")
    assert uniformity_hides({"a": [5] * 5, "b": mixed + [2], "c": mixed + [2] * 4}, "agree5")
    assert uniformity_hides({"a": [9] * 5, "b": [9, 3, 8, 9, 3, 1]}, "nps11")
    # two cells too small on their own, together 5 uniform answers: only the remainder is uniform
    assert uniformity_hides({"a": mixed + [4], "b": [5] * 3, "c": [5] * 2, "d": mixed + [4, 2]}, "agree5")
    # fewer than 5 uniform answers in all are hidden for size, together with a mixed cell
    assert not uniformity_hides({"a": mixed, "b": [5] * 2, "c": mixed + [2] * 4}, "agree5")
    assert not uniformity_hides({"a": [5] * 3}, "agree5") and not uniformity_hides({}, "agree5")


@pytest.mark.parametrize("scale,lo,hi", [("agree5", 1, 5), ("nps11", 0, 10)])
def test_what_is_published_hides_cells_for_size_only(scale, lo, hi):
    """When nothing is reported, the hidden labels follow from the cell sizes: other answers of the same sizes hide the same."""
    rng, seen = random.Random(7), {True: 0, False: 0}
    mid = [3, 4] if scale == "agree5" else [9, 3]
    for _ in range(4000):
        scores = {}
        for i in range(rng.randint(1, 6)):
            one = rng.choice([lo, hi, None, None, None, None])
            scores[f"s{i}"] = [one if one is not None else rng.randint(lo, hi) for _ in range(rng.randint(0, 12))]
        by_size = suppress_segments({lab: [mid[j % 2] for j in range(len(v))] for lab, v in scores.items()}, scale)
        same = {k for k, c in suppress_segments(scores, scale).items() if c.shown} == {k for k, c in by_size.items() if c.shown}
        reported = uniformity_hides(scores, scale)
        seen[reported] += 1
        assert reported or same
    assert min(seen.values()) > 200
