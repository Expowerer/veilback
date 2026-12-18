"""Zoho People employee records -> surveys directory rows (RULES W6). Pure: no I/O.

Who is in: `Employeestatus` Active or Part-time (employees and contractors alike). HR test profiles are filtered
by two signals: (1) the email is missing, malformed, or (when `email_domains` is given) off the company domains;
(2) a name or email-local-part token reads as a test marker (`test`, `tester`, `testman`, `testing`, `testuser`,
optionally followed by digits). Rehires with two records collapse to one row per lower-cased email."""
import re

ACTIVE_STATUSES = frozenset({"active", "part-time"})
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_TEST_TOKEN = re.compile(r"^test(er|man|ing|user)?\d*$")
_SPLIT = re.compile(r"[\s._\-+]+")


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _email(value):
    e = _text(value).lower()
    return e if _EMAIL.match(e) else ""


def is_active(record) -> bool:  # rule: W6
    return _text(record.get("Employeestatus")).lower() in ACTIVE_STATUSES


def is_test_profile(record, email_domains=None) -> bool:  # rule: W6
    email = _email(record.get("EmailID"))
    if not email:
        return True
    if email_domains and email.rsplit("@", 1)[1] not in {d.strip().lower() for d in email_domains}:
        return True
    tokens = _SPLIT.split(_text(record.get("Full_Name_EN")).lower()) + _SPLIT.split(email.split("@")[0])
    return any(_TEST_TOKEN.match(t) for t in tokens)


def _manager_email(record):
    """`Reporting_To` arrives flattened (`Reporting_To.MailID`) or as an object (`{"MailID": ...}`)."""
    nested = record.get("Reporting_To")
    raw = record.get("Reporting_To.MailID")
    if raw is None and isinstance(nested, dict):
        raw = nested.get("MailID")
    return _email(raw) or None


def build_directory(records, email_domains=None):  # rule: W6
    """Rows (work_email, display_name, manager_email, department), one per lower-cased email, sorted."""
    people = {}
    for r in records:
        if not is_active(r) or is_test_profile(r, email_domains):
            continue
        email = _email(r.get("EmailID"))
        manager = _manager_email(r)
        people.setdefault(email, (
            email, _text(r.get("Full_Name_EN")) or email.split("@")[0],
            None if manager == email else manager, _text(r.get("Department")) or None))
    return sorted(people.values())


def build_mismatches(directory_rows, signed_in_emails):  # rule: W6
    """People active in Zoho who never signed in to surveys: (work_email, display_name, reason). HR clears the
    list (fixes the Zoho or Entra email, or confirms the person) before a cycle launches."""
    seen = {e.strip().lower() for e in signed_in_emails}
    return sorted((email, name, "never_signed_in") for email, name, _m, _d in directory_rows if email not in seen)
