"""Pulse / eNPS aggregation (design P2-P5, P7-P9). Pure logic, no I/O.

The job uses `aggregate_wave` and `suppress_segments`, the screens `trend_total`; `segment_trend_allowed` is written and
tested but not used (there is no trend by segment). Thresholds are engine constants with a floor: a caller may raise one, never lower it
(a lower value raises ValueError).
"""

from __future__ import annotations

import secrets
import unicodedata
from dataclasses import dataclass
from decimal import Decimal
from typing import Mapping, Sequence

from veilback.core.aggregate import normalize_comment
from veilback.core.rounding import round_half_up

K_TOTAL = 10
K_SEG = 5
K_THEME = 5
K_DELTA = 3

PROMOTER_MIN = 9
PASSIVE_MIN = 7


def _k(value: int, floor: int) -> int:
    if type(value) is not int or value < floor:
        raise ValueError(f"threshold must be an int >= {floor}")
    return value


@dataclass(frozen=True)
class Enps:
    n: int  # answered (blanks dropped)
    promoters: int
    passives: int
    detractors: int
    promoters_pct: float
    passives_pct: float
    detractors_pct: float
    score: int  # round_half_up(100 * (P - D) / n), from unrounded counts


@dataclass(frozen=True)
class Agree:
    n: int
    mean: float
    distribution: dict[int, int]  # 1..5 -> count


@dataclass(frozen=True)
class QuestionTotal:
    code: str
    scale: str
    shown: bool  # False when fewer than k_total answered this question: no figures at all
    enps: Enps | None = None
    agree: Agree | None = None


@dataclass(frozen=True)
class WaveResult:
    received: int
    questions: tuple[QuestionTotal, ...]


def _pct(count: int, n: int) -> float:
    return round_half_up(Decimal(100 * count) / Decimal(n))


def enps(scores: Sequence[int | None]) -> Enps | None:
    """eNPS of one question: promoters 9-10, passives 7-8, detractors 0-6; blanks dropped; None when nobody answered."""
    valid = [s for s in scores if s is not None]
    n = len(valid)
    if n == 0:
        return None
    p = sum(1 for s in valid if s >= PROMOTER_MIN)
    d = sum(1 for s in valid if s < PASSIVE_MIN)
    a = n - p - d
    score = int(round_half_up(Decimal(100 * (p - d)) / Decimal(n), 0))  # once, from unrounded counts
    return Enps(n, p, a, d, _pct(p, n), _pct(a, n), _pct(d, n), score)


def agree_summary(scores: Sequence[int | None]) -> Agree | None:
    valid = [s for s in scores if s is not None]
    if not valid:
        return None
    dist = {i: valid.count(i) for i in range(1, 6)}
    return Agree(len(valid), round_half_up(Decimal(sum(valid)) / Decimal(len(valid))), dist)


def aggregate_wave(
    submissions: Sequence[Mapping[str, int | None]], questions: Mapping[str, str], *, k_total: int = K_TOTAL
) -> WaveResult | None:
    """Total result of one wave. `submissions` = one code->score mapping per received ballot, `questions` the frozen
    code->scale set in form order. P8: received < k_total returns None (abandoned, no result at all). A question
    answered by fewer than k_total people is hidden (shown=False, no figures)."""
    k = _k(k_total, K_TOTAL)
    received = len(submissions)
    if received < k:
        return None
    out: list[QuestionTotal] = []
    for code, scale in questions.items():
        scores = [s[code] for s in submissions if s.get(code) is not None]
        if len(scores) < k:
            out.append(QuestionTotal(code, scale, False))
        elif scale == "nps11":
            out.append(QuestionTotal(code, scale, True, enps=enps(scores)))
        elif scale == "agree5":
            out.append(QuestionTotal(code, scale, True, agree=agree_summary(scores)))
        else:
            raise ValueError("unknown scale")
    return WaveResult(received, tuple(out))


def open_texts(texts: Sequence[str | None], *, k_total: int = K_TOTAL, rng=None) -> list[str] | None:
    """The answers to the open question, normalised like a 360 comment and shuffled; None when fewer than k_total people
    wrote one (the caller then stores none). Control and surrogate characters are dropped: the database takes no NUL or
    half of a character pair, and one such answer must not stop the whole wave."""
    k = _k(k_total, K_TOTAL)
    cleaned = ("".join(c for c in normalize_comment(t) if unicodedata.category(c) not in ("Cc", "Cs")).strip()
               for t in texts if t is not None)
    written = [t for t in cleaned if t]
    if len(written) < k:
        return None
    (rng or secrets.SystemRandom()).shuffle(written)
    return written


@dataclass(frozen=True)
class TrendPoint:
    wave_no: int
    n: int
    value: float  # eNPS score or agree5 mean


def trend_total(waves: Sequence[tuple[int, WaveResult | None]], code: str) -> list[TrendPoint]:
    """P2: a point only for a wave that has a result with this question shown; ordered by wave number."""
    pts: list[TrendPoint] = []
    for wave_no, res in sorted(waves, key=lambda w: w[0]):
        if res is None:
            continue
        for q in res.questions:
            if q.code == code and q.shown:
                if q.enps is not None:
                    pts.append(TrendPoint(wave_no, q.enps.n, float(q.enps.score)))
                elif q.agree is not None:
                    pts.append(TrendPoint(wave_no, q.agree.n, q.agree.mean))
    return pts


@dataclass(frozen=True)
class SegmentCell:
    label: str
    shown: bool
    n: int | None = None  # None when hidden (P5/P7)
    score: float | None = None  # P9: the score only, no distribution


def _uniform_extreme(valid: Sequence[int], scale: str) -> bool:
    """True when the published figure of these answers says that all of them sit at one end: agreement mean at the lowest
    or highest scale value, eNPS +100 or -100. Judged on the rounded figure, so it errs on the side of hiding."""
    if not valid:
        return False
    if scale == "nps11":
        return abs(enps(valid).score) == 100  # type: ignore[union-attr]
    return agree_summary(valid).mean in (1.0, 5.0)  # type: ignore[union-attr]


def suppress_segments(
    scores_by_label: Mapping[str, Sequence[int | None]], scale: str, *, k_seg: int = K_SEG
) -> dict[str, SegmentCell]:
    """One dimension. P7: a cell needs n_valid >= k_seg, and its figure must not show that all its answers are the same at
    one end of the scale. P5: the hidden remainder (the total minus the shown cells) is either empty, or holds at least
    k_seg answers and its own figure does not show that either; otherwise the smallest shown cell is hidden too (ties: by
    label) and the check repeats. So a hidden cell cannot be recovered as total minus shown. Hidden cells carry no n and
    no score. P9: shown cells carry the score only."""
    k = _k(k_seg, K_SEG)
    if scale not in ("nps11", "agree5"):
        raise ValueError("unknown scale")
    valid = {lab: [s for s in sc if s is not None] for lab, sc in scores_by_label.items()}
    sizes = {lab: len(v) for lab, v in valid.items()}
    shown = {lab for lab, n in sizes.items() if n >= k and not _uniform_extreme(valid[lab], scale)}
    while shown:
        rest = [s for lab, v in valid.items() if lab not in shown for s in v]
        if not rest or (len(rest) >= k and not _uniform_extreme(rest, scale)):
            break
        shown.remove(min(shown, key=lambda lab: (sizes[lab], lab)))
    out: dict[str, SegmentCell] = {}
    for lab in scores_by_label:
        if lab not in shown:
            out[lab] = SegmentCell(lab, False)
        elif scale == "nps11":
            out[lab] = SegmentCell(lab, True, sizes[lab], float(enps(valid[lab]).score))  # type: ignore[union-attr]
        else:
            out[lab] = SegmentCell(lab, True, sizes[lab], agree_summary(valid[lab]).mean)  # type: ignore[union-attr]
    return out


def uniformity_hides(scores_by_label: Mapping[str, Sequence[int | None]], scale: str, *, k_seg: int = K_SEG) -> bool:
    """True when `suppress_segments` would hide something of this question because answers are uniform at one end, not for
    size alone. The pattern of hidden labels would then tell which cell answered uniformly, so the caller publishes no
    breakdown at all. A cell of k_seg or more is uniform, or the remainder that size alone hides is."""
    k = _k(k_seg, K_SEG)
    valid = {lab: [s for s in sc if s is not None] for lab, sc in scores_by_label.items()}
    shown = {lab for lab, v in valid.items() if len(v) >= k}
    if any(_uniform_extreme(valid[lab], scale) for lab in shown):
        return True
    while True:
        rest = [s for lab, v in valid.items() if lab not in shown for s in v]
        if not rest or len(rest) >= k or not shown:
            return len(rest) >= k and _uniform_extreme(rest, scale)
        shown.remove(min(shown, key=lambda lab: (len(valid[lab]), lab)))


def segment_trend_allowed(
    prev: SegmentCell | None, cur: SegmentCell | None, *, k_seg: int = K_SEG, k_delta: int = K_DELTA
) -> bool:
    """P3: both cells shown with n >= k_seg, and the two n are equal or differ by at least k_delta (a difference of
    1..k_delta-1 would expose the few people who joined or left)."""
    k, kd = _k(k_seg, K_SEG), _k(k_delta, K_DELTA)
    if prev is None or cur is None or not prev.shown or not cur.shown or prev.n is None or cur.n is None:
        return False
    if prev.n < k or cur.n < k:
        return False
    diff = abs(prev.n - cur.n)
    return diff == 0 or diff >= kd
