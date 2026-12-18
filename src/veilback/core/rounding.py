"""One half-up rounding for every shown survey figure (RULES A4; no half-even, no float formatting)."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal


def round_half_up(x: float | Decimal | int, places: int = 1) -> float:
    """Round on the shortest decimal text of `x` (3.85 -> 3.9, not the binary 3.8499...)."""
    return float(Decimal(str(x)).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP))


def fmt1(x: float | Decimal | int) -> str:
    """The displayed text: half-up, always one decimal."""
    return f"{round_half_up(x):.1f}"
