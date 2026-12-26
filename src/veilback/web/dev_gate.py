"""Dev-only sign-in gate: with SURVEYS_DEV_TEST_LAUNCH on, only people who hold at
least one `surveys_*` grant (the synced `directory_grant` copy, `repo.get_scopes`) may sign in or stay signed in.
Flag off = no query, no effect (prod unchanged).

Also the freshness gate of the synced copies: a privileged action is refused when either copy (directory, grants)
was last synced successfully longer ago than the configured maximum age, or never."""
import re
import uuid

from veilback.i18n import tr

DENIED_MESSAGE = "Доступ до тестування на dev лише для учасників тесту. Щоб долучитися, зверніться до HR"
SYNC_TYPES = ("directory", "grants")
# Routes that stay open to a grant holder when the copies are stale: the employee's own flows, incl. ballot issuance.
# Pulse: the own list, the form, its keys and its ballot only; the series, wave and result pages under /app/pulse stay privileged.
BALLOT_FLOW = re.compile(
    r"^/app(/|/reviews(/.*)?|/signin|/account(/assistant)?|/trust|/nominate(/.*)?|/team|/cycles/[^/]+/(ballots|keys|done|receipts)"
    r"|/pulse|/pulse/answer/[^/]+(/(keys|ballot))?)?$")


def denied_message(settings, repo, conn, email):
    """The refusal text when the dev gate rejects this email, else None."""
    if not settings.dev_test_launch:
        return None
    return None if repo.get_scopes(conn, email) else DENIED_MESSAGE


def stale_message(settings, repo, conn):
    """The refusal text when a synced copy is older than the maximum age (or was never synced), else None.
    Test mode has no sync job, so it is exempt."""
    if settings.test_mode:
        return None
    ages = repo.sync_ages(conn)
    limit = settings.sync_max_age_seconds
    bad = [t for t in SYNC_TYPES if ages.get(t) is None or ages[t] > limit]
    if not bad:
        return None
    return tr("Дані прав доступу застаріли або ще не синхронізовані ({types}); привілейовані дії тимчасово недоступні.",
              types=", ".join(bad))


# the report list and one report with its print view, export and acknowledgement
OWN_REPORT = re.compile(r"^/app/reports(?:/([0-9a-fA-F-]{36})/([^/]+)(?:/(?:ack|print|export\.csv))?)?$")


def own_report_request(path: str, is_reviewee) -> bool:
    """True when the request reads the signed-in person's OWN report (`is_reviewee(cycle_id, last part of the address)` says so) or the
    report list, which the screen then narrows to their own rows."""
    m = OWN_REPORT.match(path.rstrip("/"))
    if not m:
        return False
    if m.group(1) is None:
        return True
    try:
        cycle_id = uuid.UUID(m.group(1))
    except ValueError:
        return False
    return bool(is_reviewee(cycle_id, m.group(2)))


def privileged_path(path: str) -> bool:
    return not BALLOT_FLOW.match(path.rstrip("/") or "/")
