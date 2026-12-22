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
    out = suppress_segments({"a": [9] * 6, "b": [0] * 5, "c": [9] * 2, "d": [9] * 3}, "nps11")
    assert out["a"].shown and out["a"].n == 6 and out["a"].score == 100.0
    assert out["b"].shown and out["c"] == SegmentCell("c", False)
    assert not hasattr(out["a"], "distribution")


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


def test_p5_property_hidden_total_not_recoverable_within_dimension():
    rng = random.Random(42)
    for _ in range(3000):
        sizes = {f"s{i}": rng.randint(0, 12) for i in range(rng.randint(1, 8))}
        out = suppress_segments({lab: [rng.randint(1, 5) for _ in range(n)] for lab, n in sizes.items()}, "agree5")
        hidden = [lab for lab, c in out.items() if not c.shown]
        for lab in hidden:
            assert out[lab].n is None and out[lab].score is None
        shown_sum = sum(c.n for c in out.values() if c.shown)
        hidden_total = sum(sizes.values()) - shown_sum  # what total minus shown cells reveals
        assert not hidden or hidden_total >= pa.K_SEG or not any(c.shown for c in out.values())
        assert all(c.n >= pa.K_SEG for c in out.values() if c.shown)


def test_p3_segment_trend_gate():
    def cell(n):
        return SegmentCell("x", True, n, 1.0)

    assert segment_trend_allowed(cell(8), cell(8))
    assert not segment_trend_allowed(cell(8), cell(9))  # delta 1
    assert not segment_trend_allowed(cell(8), cell(10))  # delta 2
    assert segment_trend_allowed(cell(8), cell(11))  # delta == k_delta
    assert not segment_trend_allowed(cell(4), cell(4)) and not segment_trend_allowed(cell(8), SegmentCell("x", False))
    assert not segment_trend_allowed(None, cell(8))
