"""Five colours of a map, a fifth of the shown figures each (relative: the same figure can have another colour on another
map). Pure logic, no I/O. Only figures the same map shows go in, so a colour says nothing the map does not."""
from __future__ import annotations

from typing import Sequence


def fifths(values: Sequence[float]) -> list[int]:
    """1 (lowest fifth) .. 5 (highest) for every value, by its place among all of them. Equal figures share the middle of
    their places, so they always get the same colour; all equal = 3. On a border the colour is the outer one."""
    n, out = len(values), []
    for v in values:
        place = 5 * (2 * sum(x < v for x in values) + sum(x == v for x in values))  # out of 10 n
        fifth, rest = divmod(place, 2 * n)
        out.append(fifth if rest == 0 and place <= 5 * n else fifth + 1)
    return out
