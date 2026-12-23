"""The blocks of a 360 report: which are shown and in which order (cycle.report_blocks, migration 0100). Pure logic."""
from __future__ import annotations

from typing import Mapping, Sequence

BLOCKS = ("scores", "radar", "trend", "tips", "comments")  # the default order
ALWAYS = "scores"  # the report is its score table: it can move, not disappear


def chosen(stored: Sequence[str] | None) -> list[str]:
    """What the report shows, in order. None (nothing chosen) = every block; unknown names and repeats are dropped."""
    if stored is None:
        return list(BLOCKS)
    out = [b for b in dict.fromkeys(stored) if b in BLOCKS]
    return out if ALWAYS in out else [ALWAYS, *out]


def from_form(form: Mapping[str, str]) -> list[str]:
    """The posted settings: `on_<block>` = "1" for a shown block, `pos_<block>` = its place (the default order breaks a
    tie, a missing or odd place goes last)."""
    def place(block):
        value = str(form.get(f"pos_{block}") or "")
        return int(value) if value in {str(i) for i in range(1, len(BLOCKS) + 1)} else len(BLOCKS) + 1

    on = [b for b in BLOCKS if b == ALWAYS or form.get(f"on_{b}") == "1"]
    return sorted(on, key=lambda b: (place(b), BLOCKS.index(b)))


def comments_unread(cycle) -> bool:
    """The form asks for words and the report will show none of them: the admin is warned (not stopped)."""
    return bool(cycle.get("free_text") and cycle.get("asks_text") and "comments" not in chosen(cycle.get("report_blocks")))
