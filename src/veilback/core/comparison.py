"""The pilot comparison of original comments with their AI summaries: what is kept and how it is sealed. No I/O.

The same cryptography as for stored reports (core/report_crypto.py): the job holds the public report key only, so it
can seal and never open; the web process opens. A data key of its own per cycle, deleted with the texts.
"""
from __future__ import annotations

import json
import random
import uuid
from typing import Any, Mapping

from veilback.core import report_crypto as rc

ORIGINAL, AI = "original", "ai"
# With the originals of one or two people in the store, every text would be known to be about them.
MIN_PEOPLE = 3
PAD = 8192  # bytes: the length of a sealed value says nothing about the text in it
FIELD = "comparison"


def items(reports: Mapping[str, Mapping[str, Any]],
          texts: Mapping[str, Mapping[str, list[str]]], rng: random.Random | None = None) -> list[tuple[str, str]]:
    """(kind, text) in random order, or [] when too few people are in it. `texts` = what core/comment_summary made
    eligible; only the competencies whose summary reached the report are taken: the originals behind it and the
    summary, with nothing that says which go together."""
    out: list[tuple[str, str]] = []
    people = 0
    for who, found in texts.items():
        summaries = (reports.get(who) or {}).get("summaries") or {}
        kept = [where for where in found if where in summaries]
        for where in kept:
            out += [(ORIGINAL, text) for text in found[where]]
            out.append((AI, summaries[where]["text"]))
        people += bool(kept)
    if people < MIN_PEOPLE:
        return []
    (rng or random.SystemRandom()).shuffle(out)
    return out


def seal(data_key: bytes, cycle_id: str, item_id: str, kind: str, text: str) -> dict:
    plain = json.dumps({"kind": kind, "text": text}, ensure_ascii=False)
    plain += " " * (-len(plain.encode("utf-8")) % PAD)
    return rc.seal(data_key, str(uuid.UUID(cycle_id)), item_id, FIELD, plain)


def open_item(data_key: bytes, cycle_id: str, item_id: str, envelope) -> tuple[str, str]:
    found = json.loads(rc.open_sealed(data_key, str(uuid.UUID(cycle_id)), item_id, FIELD, envelope))
    return found["kind"], found["text"]
