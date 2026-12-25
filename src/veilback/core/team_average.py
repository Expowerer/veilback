"""The team figure of a 360 report: the mean (older cycles: per question and in total) or the median (cycles with score
rules: of the totals only) of the OTHER people of the same department in the same cycle.

Pure logic, no I/O. Input is published averages only. The viewer of a report may be able to open other reports of the
same team (manager, HR, a person a report was shared with), and could subtract those from a team figure. So a figure is
shown only when at least `MIN_OTHERS` other people are in it, AND the people in it whose report the viewer cannot open
are either none (the viewer learns nothing new) or again at least `MIN_OTHERS`. The viewer then learns only their sum
(mean) or, from a median, a figure that belongs to one of them, never to which one."""
from __future__ import annotations

from typing import Iterable

from veilback.core.aggregate import MIN_K
from veilback.core.rounding import round_half_up
from veilback.core.scoring import mean as mean2

MIN_OTHERS = MIN_K


def team_average(others: Iterable[tuple[float | None, bool]], min_others: int = MIN_OTHERS) -> float | None:
    """`others` = (that person's published average or None when hidden, the viewer can open their report), the person
    of the report itself left out. None = too few people, show no figure."""
    means = _allowed(others, min_others)
    return None if means is None else round_half_up(sum(means) / len(means))


def team_median(others: Iterable[tuple[float | None, bool]], min_others: int = MIN_OTHERS) -> float | None:
    """The same people and the same rule, the median of their totals (two middle ones: their mean, two decimals)."""
    means = _allowed(others, min_others)
    if means is None:
        return None
    ordered = sorted(means)
    half = (len(ordered) - 1) // 2
    return mean2(ordered[half:len(ordered) - half])


def may_show(known: Iterable[bool], min_others: int = MIN_OTHERS) -> bool:
    """The rule for any figure made of several people's published averages (team figure, heat map row and cell). `known` =
    one flag per person in it: the reader can open that person's report. Enough people, and nobody or at least
    `min_others` of them unknown to the reader; one or two could be worked out by subtraction."""
    known = list(known)
    unknown = sum(1 for k in known if not k)
    return len(known) >= min_others and not 0 < unknown < min_others


def _allowed(others, min_others) -> list[float] | None:
    shown = [(mean, known) for mean, known in others if mean is not None]
    return [mean for mean, _ in shown] if may_show((known for _, known in shown), min_others) else None
