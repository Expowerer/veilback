"""The check of finished 360 reports by HR (migration 0120): which reports are looked at one by one. Pure logic."""
from __future__ import annotations

import hashlib

LOW = 3.0  # a topic at this score or lower: the report is highlighted and left out of the bulk mark
MAX_SUMMARY = 4000

BUILT, CHECKED, OPENED, ACKNOWLEDGED = "built", "checked", "opened", "acknowledged"


def state(row) -> str:
    """The one state of a report in a cycle with the check step. `acknowledged_at` counts for the shown version only."""
    if row.get("released_at") is not None:
        return ACKNOWLEDGED if row.get("acknowledged_at") else OPENED
    return CHECKED if row.get("checked_at") is not None else BUILT


def low_rows(view) -> list[tuple]:
    """(competency or None, title, row) of the topics of a report (screens/report.build_view) whose shown score is LOW or
    lower: a competency by its own row, a question without one by its own. Compared as shown to the reader; a hidden
    figure is no score."""
    out = []
    for section in view["sections"]:
        topics = ([(section["name"], section["name"], section["head"])] if section["name"]
                  else [(None, row["short"], row) for row in section["rows"]])
        out += [t for t in topics if t[2]["average"]["shown"] and float(t[2]["average"]["text"]) <= LOW]
    return out


def low_topics(view) -> list[str]:
    return [title for _, title, _ in low_rows(view)]


def clean_summary(text) -> str | None:
    """HR's general description: None = empty = no block in the report. Raises ValueError when it is too long."""
    text = str(text or "").replace("\r\n", "\n").replace("\x00", "").strip()
    if len(text) > MAX_SUMMARY:
        raise ValueError("the description is too long")
    return text or None


def fingerprint(text) -> str:
    """Of the description a page showed. It comes back with the form: what somebody else wrote since is never replaced."""
    return hashlib.sha256((clean_summary(text) or "").encode()).hexdigest()
