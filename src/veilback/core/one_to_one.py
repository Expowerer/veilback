"""The 1-2-1 after a 360 review (migration 0121): the term and the link to the summary. Pure logic, no clock reads."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from urllib.parse import urlsplit

from veilback.core.notify import is_workday, today_kyiv

TERM_WORKDAYS = 10  # of each report: from the day of the letter, or of HR's mark when the report was marked later
MAX_LINK = 500


def due_date(sent_on: date) -> date:
    day, left = sent_on, TERM_WORKDAYS
    while left:
        day += timedelta(days=1)
        left -= is_workday(day)
    return day


def term(sent_on: date | None, checked_at: datetime) -> date | None:
    """The last day for the 1-2-1 about one report; None = its manager has had no letter yet."""
    return None if sent_on is None else due_date(max(sent_on, today_kyiv(checked_at)))


def another_letter(last_on: date, checked_at: datetime, today: date, last_at: datetime | None = None) -> bool:
    """A report the last letter did not announce gets one more, on the next working day after that letter at the
    earliest: so at most one a day. `last_at` (new rules) = the opening time of the newest report announced; without it
    only a report marked on a later day than the letter counts."""
    day = last_on + timedelta(days=1)
    while not is_workday(day):
        day += timedelta(days=1)
    newer = checked_at > last_at if last_at else today_kyiv(checked_at) > last_on
    return newer and today >= day


def parse_hosts(raw) -> tuple[str, ...]:
    """«hr.example.com, docs.example.com» -> host names in lower case."""
    return tuple(h for h in (part.strip().lower() for part in str(raw or "").replace(";", ",").split(",")) if h)


def clean_link(text, https_only: bool = False, hosts: tuple[str, ...] = ()) -> str | None:
    """An http(s) address as it was pasted, or None: any other scheme, a space or control character, no host, a user
    name in the address, or too long. `hosts` = the only host names allowed (exact, no subdomains); empty = any."""
    text = str(text or "").strip()
    if not 0 < len(text) <= MAX_LINK or any(ch.isspace() or not ch.isprintable() for ch in text):
        return None
    try:
        parts = urlsplit(text)
        ok = parts.scheme in (("https",) if https_only else ("http", "https")) and bool(parts.hostname) \
            and "@" not in parts.netloc and "\\" not in text and (not hosts or parts.hostname in hosts)
    except ValueError:
        return None
    return text if ok else None
