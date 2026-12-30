"""The reminder to a manager after a low score (migration 0296): which report counts and when a letter is due. Pure."""
from __future__ import annotations

from datetime import date, timedelta

from veilback.core import report_check
from veilback.core.notify import is_workday

EVERY = 3  # working days between letters; 7 = once a week, counted in calendar days (cycle.low_reminder_days, 0320)
WEEK = 7
MOST = 4


def has_low(view) -> bool:
    """An average the report shows is 3.0 or lower, as the reader sees it; a hidden one is no score."""
    return bool(report_check.low_rows(view))


def due(since: date, sent: int, last_on: date | None, today: date, every: int = EVERY) -> bool:
    """`since` = the opening of the oldest report that still waits. The first letter one interval after it, then one an
    interval; the day of the last letter is never due again."""
    start = last_on or since
    days = (today - start).days
    if every != WEEK:
        days = sum(is_workday(start + timedelta(d)) for d in range(1, days + 1))
    return sent < MOST and days >= every
