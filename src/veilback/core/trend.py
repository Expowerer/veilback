"""Comparison of one person's report with an earlier published one. Pure logic, no I/O.

Only published figures go in, and a pair comes out only when BOTH cycles show a figure for the same question text, so
the comparison says nothing that the two report pages do not already show."""
from __future__ import annotations

from collections import Counter
from decimal import Decimal
from typing import Sequence

from veilback.core.rounding import round_half_up

Figure = "float | None"  # a published mean, or None when the report shows no number


def _key(text: str) -> str:
    return " ".join((text or "").split()).casefold()


def match(now: Sequence[tuple[str, float | None]], before: Sequence[tuple[str, float | None]]) -> list:
    """Per item of `now` = [(question text, figure)]: (figure now, figure before), or None for «no data» (a figure is
    hidden on either side, the question was not asked before, or its text occurs twice in one of the cycles)."""
    once_now = Counter(_key(text) for text, _ in now)
    once_before = Counter(_key(text) for text, _ in before)
    old = {_key(text): mean for text, mean in before}
    out = []
    for text, mean in now:
        key = _key(text)
        ok = once_now[key] == 1 and once_before[key] == 1 and mean is not None and old[key] is not None
        out.append((mean, old[key]) if ok else None)
    return out


def pair_mean(pairs: Sequence) -> tuple[float, float] | None:
    """One competency: both means over the SAME questions (those with a pair), so they compare like with like."""
    got = [p for p in pairs if p is not None]
    if not got:
        return None
    return tuple(round_half_up(sum(Decimal(str(p[i])) for p in got) / len(got)) for i in (0, 1))


def change(pair: tuple[float, float]) -> float:
    return float(Decimal(str(pair[0])) - Decimal(str(pair[1])))
