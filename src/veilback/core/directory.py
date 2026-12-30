"""Zoho People employee records -> surveys directory rows (RULES W6). Pure: no I/O.

Who is in: `Employeestatus` Active or Part-time (employees and contractors alike). HR test profiles are filtered
by two signals: (1) the email is missing, malformed, or (when `email_domains` is given) off the company domains;
(2) a name or email-local-part token reads as a test marker (`test`, `tester`, `testman`, `testing`, `testuser`,
optionally followed by digits). One person per address: records of different people on the same address are never
merged (RULES W6 identity).

Known limitation: person keys cover sign-in, grants, report access and the cycle holder seat. A holder's registered key
(`holder_key`, whose integrity MAC is bound to the e-mail), the cycle participant rows and `report_access_override`
still name people by e-mail text, so after an address change those records keep the old address until they are re-issued."""
import re
from datetime import date, datetime

# Length of service: the lower bound in full years of each band. Migration 0071 lists the same names.
TENURE_BANDS = ((0, "до 1 року"), (1, "1-3 роки"), (3, "3-5 років"), (5, "понад 5 років"))
_DATE_FORMATS = ("%d-%b-%Y", "%Y-%m-%d", "%d-%m-%Y", "%d.%m.%Y", "%d/%m/%Y")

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


def source_id(record) -> str:
    """The source system's immutable record id (`Zoho_ID`, falling back to `Record_ID`). Not `EmployeeID`: a staff
    number is editable and reused. Zoho People sends `Zoho_ID` as a number, so an int is accepted (a bool is not)."""
    for key in ("Zoho_ID", "Record_ID"):
        value = record.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return str(value)
        if _text(value):
            return _text(value)
    return ""


def _by_address(records, email_domains):
    groups = {}
    for r in records:
        if not is_test_profile(r, email_domains):
            groups.setdefault(_email(r.get("EmailID")), []).append(r)
    return groups


def build_directory(records, email_domains=None):  # rule: W6
    """Rows (work_email, display_name, manager_email, department, source_id, may_adopt), one per lower-cased email,
    sorted. An address is NOT merged across different people: two active records with different ids, or an active
    record without an id, give no row (see `build_ambiguous`). `may_adopt` = no other record, active or not, ever
    used this address, so the row may take over the history of the provisional key of that address."""
    people = {}
    for email, group in _by_address(records, email_domains).items():
        active = [r for r in group if is_active(r)]
        ids = {source_id(r) for r in active}
        if len(ids) != 1 or "" in ids:
            continue
        r = active[0]
        manager = _manager_email(r)
        every = {source_id(g) for g in group}
        people[email] = (
            email, _text(r.get("Full_Name_EN")) or email.split("@")[0],
            None if manager == email else manager, _text(r.get("Department")) or None,
            source_id(r), every == ids)
    return sorted(people.values())


def tenure_band(joined, today: date) -> str | None:  # rule: W6
    """The band of a date of joining as the source writes it (a string); None when it is missing, unreadable or in the
    future. Only the band is ever stored."""
    for fmt in _DATE_FORMATS:
        try:
            d = datetime.strptime(_text(joined), fmt).date()
        except ValueError:
            continue
        if d > today:
            return None
        years = today.year - d.year - ((today.month, today.day) < (d.month, d.day))
        return [name for low, name in TENURE_BANDS if years >= low][-1]
    return None


def build_places(records, email_domains=None, today=None):  # rule: W6
    """{lower-cased email: (location, tenure band)} of the active people: the record fields `LocationName` (else
    `Location`) and `Dateofjoining`. An address that `build_directory` gives no row is of no use to the caller."""
    today = today or date.today()
    out = {}
    for email, group in _by_address(records, email_domains).items():
        for r in (r for r in group if is_active(r)):
            location = (_text(r.get("LocationName")) or _text(r.get("Location")))[:200].strip()
            out[email] = (location or None, tenure_band(r.get("Dateofjoining"), today))
    return out


def build_titles(records, email_domains=None):  # rule: W6
    """{lower-cased email: job title} of the active people: the record field `Designation`."""
    return {email: title for email, group in _by_address(records, email_domains).items()
            for r in group if is_active(r) and (title := _text(r.get("Designation"))[:200].strip())}


def build_ambiguous(records, email_domains=None):  # rule: W6
    """Addresses that get NO row and so no rights: (work_email, display_name, reason). HR resolves them in the
    source system (one active record per address, every record carries an id)."""
    out = []
    for email, group in _by_address(records, email_domains).items():
        active = [r for r in group if is_active(r)]
        ids = {source_id(r) for r in active}
        if not active or (len(ids) == 1 and "" not in ids):
            continue
        reason = "no_source_id" if "" in ids else "ambiguous_address"
        out.append((email, _text(active[0].get("Full_Name_EN")) or email.split("@")[0], reason))
    return sorted(out)


def assign_person_keys(rows, source_keys, provisional_keys):  # rule: W6
    """Directory rows + person_key: [(email, name, manager, dept, key)], and the new (source_id, key) pairs to store.
    `source_keys` = {source_id: key} already known; `provisional_keys` = {address: key} of rows from before person
    keys existed. A known source id keeps its key whatever its address now is (rename). A new source id takes the
    provisional key of its address only when `may_adopt`; otherwise it is a new person with a new key, so a reused
    address inherits nothing."""
    keys, new, taken = [], [], set(source_keys.values())
    for email, name, manager, dept, sid, may_adopt in rows:
        key = source_keys.get(sid)
        if key is None:
            prov = provisional_keys.get(email)
            key = prov if may_adopt and prov and prov not in taken else f"p:{sid}"
            new.append((sid, key))
            taken.add(key)
        keys.append((email, name, manager, dept, key))
    return keys, new


def with_hand_changes(rows, manual, corrections):  # rule: W6
    """The source's rows (email, name, manager, dept, key) with what an admin changed by hand on top (0151).
    `manual` = [(key, email, name, manager key)] of people added by hand who have not arrived yet; `corrections` =
    {person key: manager key, None = no manager}. Returns (rows, {key: the source's manager} of the corrected people,
    keys of the people who have arrived: the source has a row with their address and their key now, and that row counts).
    A row with their address and the key of another person (a record of a former employee, a used address) counts too, but
    is not them: see `hand_conflicts`.
    A chosen manager who is no longer there gives way to the source's manager; the correction itself stays."""
    here = {r[0]: r[4] for r in rows}
    arrived = [key for key, email, _, _ in manual if here.get(email) == key]
    waiting = [m for m in manual if m[1] not in here]
    address = {r[4]: r[0] for r in rows} | {key: email for key, email, _, _ in waiting}
    out, source = [], {}
    for email, name, manager, dept, key in [*rows, *((e, n, address.get(m), None, k) for k, e, n, m in waiting)]:
        if key in corrections:
            source[key] = manager
            chosen = corrections[key]
            if chosen is None or chosen in address:
                manager = address.get(chosen)
        out.append((email, name, None if manager == email else manager, dept, key))
    return out, source, arrived


def hand_conflicts(rows, manual):  # rule: W6
    """People added by hand whose address the source now gives to a record of another person: (work_email, display_name,
    reason) for the mismatch list. Nothing of one goes to the other; an admin finds out whether they are one person."""
    here = {r[0]: (r[4], r[1]) for r in rows}
    return sorted((email, here[email][1], "hand_conflict") for key, email, _, _ in manual
                  if email in here and here[email][0] != key)


def build_mismatches(directory_rows, signed_in_emails):  # rule: W6
    """People active in Zoho who never signed in to surveys: (work_email, display_name, reason). HR clears the
    list (fixes the Zoho or Entra email, or confirms the person) before a cycle launches."""
    seen = {e.strip().lower() for e in signed_in_emails}
    return sorted((row[0], row[1], "never_signed_in") for row in directory_rows if row[0] not in seen)
