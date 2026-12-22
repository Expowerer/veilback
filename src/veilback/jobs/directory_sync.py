"""Directory + grant copy into the surveys database (RULES W4, W6). Writes the surveys DB as `surveys_sync`.

Two cadences, one job: `--directory` (hourly) reads the active people from Zoho People through the host's
read-only directory source and replaces `directory` and the `directory_mismatch` list; `--grants` (every <= 5 min) copies the
`surveys_*` rows of the host's grants store (read-only). No flag runs both. Each replace-all is
ONE transaction, so web never sees a half-copied state."""
import os
import sys

if __name__ == "__main__":  # run as a file (`python veilback/jobs/x.py --help`): repo root on sys.path first
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import psycopg  # noqa: E402

from veilback.core.directory import (  # noqa: E402
    assign_person_keys, build_ambiguous, build_directory, build_mismatches, build_places)
from veilback.core import db_guard, wiring  # noqa: E402


def build_grants(grant_rows):
    """Only known `surveys_*` scopes are copied; nothing else of permission_grants ever leaves the main DB."""
    # Lazy import: the --help-safety scan only knows the host's own top-level packages, not veilback.web.
    from veilback.web.settings import SURVEYS_SCOPES
    return sorted({(r["email"].strip().lower(), r["scope"]) for r in grant_rows if r["scope"] in SURVEYS_SCOPES})


def bind_grants(grants, current_keys, previous_keys):
    """[(email, scope, person_key)] and the number withheld. A grant belongs to the PERSON who held the address when
    it was first copied. If the address now belongs to another person (reused address, rehire), the grant keeps its old
    key, so it matches nobody, until the host drops the grant and issues it again."""
    out, withheld = [], 0
    for email, scope in grants:
        cur, prev = current_keys.get(email), previous_keys.get((email, scope))
        if prev and cur and prev != cur:
            withheld += 1
        out.append((email, scope, prev if prev and (cur is None or prev != cur) else cur))
    return out, withheld


def sync_grants(grants_source, surveys_conn):
    """`grants_source` is a GrantsSource port (rows of {email, scope}); the host's grants store stays behind it.
    Returns (rows copied, rows withheld because the address changed person)."""
    grants = build_grants(grants_source.rows())
    with surveys_conn.transaction():
        current = {r["work_email"].lower(): r["person_key"] for r in surveys_conn.execute(
            "SELECT work_email, person_key FROM directory")}
        previous = {(r["email"], r["scope"]): r["person_key"] for r in surveys_conn.execute(
            "SELECT lower(email) AS email, scope, person_key FROM directory_grant")}
        rows, withheld = bind_grants(grants, current, previous)
        surveys_conn.execute("DELETE FROM directory_grant")
        with surveys_conn.cursor() as cur:
            cur.executemany("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s,%s,%s)", rows)
        stamp_success(surveys_conn, "grants")
    return len(rows), withheld


def stamp_success(surveys_conn, sync_type):
    """Record this copy's last successful sync (inside the replace transaction; a failed run leaves the old stamp)."""
    surveys_conn.execute(
        "INSERT INTO sync_status (sync_type, last_success_at) VALUES (%s, now()) "
        "ON CONFLICT (sync_type) DO UPDATE SET last_success_at = excluded.last_success_at", (sync_type,))


def sync_directory(surveys_conn, zoho_records, email_domains=None, today=None):
    """W6: replace `directory` with the active people of `zoho_records`; a person no longer active is gone (loses
    sign-in at once). Rewrites the mismatch list (never signed in, plus addresses that cannot be given to one person).
    An empty result is refused (never wipe on a bad read)."""
    people = build_directory(zoho_records, email_domains)
    if not people:
        raise RuntimeError("Zoho People returned no active people; refusing to wipe the directory copy")
    with surveys_conn.transaction():
        signed_in = [r["work_email"] for r in surveys_conn.execute("SELECT work_email FROM directory_signin")]
        known = {r["source_id"]: r["person_key"] for r in surveys_conn.execute("SELECT source_id, person_key FROM person_source")}
        provisional = {r["work_email"].lower(): r["person_key"] for r in surveys_conn.execute(
            "SELECT work_email, person_key FROM directory WHERE person_key IS NOT NULL AND person_key NOT IN "
            "(SELECT person_key FROM person_source)")}
        directory, new_sources = assign_person_keys(people, known, provisional)
        mismatches = sorted(build_mismatches(people, signed_in) + build_ambiguous(zoho_records, email_domains))
        places = build_places(zoho_records, email_domains, today)
        surveys_conn.execute("DELETE FROM directory")
        surveys_conn.execute("DELETE FROM directory_mismatch")
        with surveys_conn.cursor() as cur:
            cur.executemany("INSERT INTO person_source (source_id, person_key) VALUES (%s,%s)", new_sources)
            cur.executemany(
                "INSERT INTO directory (work_email, display_name, manager_email, department, person_key, location, tenure_band) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s)", [(*row, *places.get(row[0], (None, None))) for row in directory])
            cur.executemany(
                "INSERT INTO directory_mismatch (work_email, display_name, reason) VALUES (%s,%s,%s)", mismatches)
        stamp_success(surveys_conn, "directory")
    return len(directory), len(mismatches)


def main(argv=None) -> int:
    import argparse

    from psycopg.rows import dict_row
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--directory", action="store_true", help="sync the directory from Zoho People (hourly)")
    ap.add_argument("--grants", action="store_true", help="sync the surveys_* grants (every <= 5 min)")
    args = ap.parse_args(argv)
    do_directory, do_grants = args.directory or not args.grants, args.grants or not args.directory
    # Optional allow-list of company email domains (comma separated); off-domain records count as test profiles.
    domains = [d for d in os.environ.get("SURVEYS_DIRECTORY_EMAIL_DOMAINS", "").split(",") if d.strip()]
    with db_guard.connect(os.environ["SURVEYS_SYNC_DATABASE_URL"], row_factory=dict_row) as surveys_conn:
        who = surveys_conn.execute("SELECT current_user AS u").fetchone()["u"]
        if who != "surveys_sync":
            raise RuntimeError(f"directory sync must connect as surveys_sync, not {who!r}")
        if do_directory:
            people, mismatches = sync_directory(surveys_conn, wiring.directory_source().fetch(), domains)
            print(f"directory_sync: {people} people, {mismatches} on the mismatch list")
        if do_grants:
            # The ONE surveys piece that reads the host's main DB: the provider owns its
            # read-only role and fails closed if that role could write or is a superuser.
            with wiring.grants_provider().open() as source:
                copied, withheld = sync_grants(source, surveys_conn)
                print(f"directory_sync: {copied} surveys grants, {withheld} withheld (address changed person)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
