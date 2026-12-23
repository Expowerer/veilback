"""The team column of a 360 report: the mean of the OTHER people of the same department in the same cycle.

Pure logic, no I/O. Input is published averages only. The viewer of a report may be able to open other reports of the
same team (manager, HR, a person a report was shared with), and could subtract those from a team figure. So a figure is
shown only when at least `MIN_OTHERS` other people are in it, AND the people in it whose report the viewer cannot open
are either none (the viewer learns nothing new) or again at least `MIN_OTHERS` (the viewer learns only their sum)."""
from __future__ import annotations

from typing import Iterable

from veilback.core.aggregate import MIN_K
from veilback.core.rounding import round_half_up

MIN_OTHERS = MIN_K


def team_average(others: Iterable[tuple[float | None, bool]], min_others: int = MIN_OTHERS) -> float | None:
    """`others` = (that person's published average or None when hidden, the viewer can open their report), the person
    of the report itself left out. None = too few people, show no figure."""
    shown = [(mean, known) for mean, known in others if mean is not None]
    unknown = sum(1 for _, known in shown if not known)
    if len(shown) < min_others or 0 < unknown < min_others:
        return None
    return round_half_up(sum(mean for mean, _ in shown) / len(shown))
