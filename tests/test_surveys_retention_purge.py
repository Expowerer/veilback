"""Retention purge job. Runs against a real throwaway Postgres: set VEILBACK_TEST_PG_ADMIN_URL to a superuser DSN of a
scratch server (one fresh database per test module is created and dropped). Without it the module is skipped; the
role grants, the trigger exception and the SQL are only proven by this real-database run."""
import datetime as dt
import os
import uuid

import psycopg
import pytest

from veilback.core import protocol
from veilback.jobs import apply_migrations, retention_purge as rp
from sealed import sealed

ADMIN_URL = os.environ.get("VEILBACK_TEST_PG_ADMIN_URL")
pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")

NOW = dt.datetime(2030, 6, 1, 12, 0, tzinfo=dt.timezone.utc)
HOUR = dt.timedelta(hours=1)
DAYS = dict(rp.DEFAULT_DAYS)


@pytest.fixture(scope="module")
def dbname():
    name = "retention_" + uuid.uuid4().hex[:10]
    with psycopg.connect(ADMIN_URL, autocommit=True) as c:
        c.execute(f'CREATE DATABASE "{name}"')
    try:
        yield name
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def _url(name):
    return psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=name)


@pytest.fixture(scope="module")
def admin(dbname):
    with psycopg.connect(_url(dbname), autocommit=True) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (filename text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())")
        for f in sorted((f for f in apply_migrations.MIGRATIONS.iterdir() if f.name.endswith(".sql")), key=lambda f: f.name):
            with conn.transaction():
                conn.execute("SELECT set_config('surveys.protocol_namespace', %s, true)", (protocol.namespace(),))
                conn.execute(f.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO schema_migrations (filename) VALUES (%s)", (f.name,))
        yield conn


@pytest.fixture
def job(dbname, admin):
    """The job's own session: the least-privilege role."""
    with psycopg.connect(_url(dbname), autocommit=True) as conn:
        conn.execute("SET ROLE surveys_retention")
        yield conn


@pytest.fixture(autouse=True)
def _clean(admin):
    yield
    admin.execute("SET session_replication_role = replica")  # skips triggers and FKs: the version guard refuses deletes
    for t in ("retention_purge_record", "directory_gone", "directory_signin", "directory", "receipt", "issuance",
              "ballot_reissue", "participant", "report_access_override", "report_version", "report", "cycle_audit",
              "reminder_record", "cycle_change", "cycle_cancel_request", "outside_reviewer_count", "cycle_aggregation_time", "cycle_closed_time", "submission", "published_counts", "cycle"):
        admin.execute(f"DELETE FROM {t}")
    admin.execute("RESET session_replication_role")


def cycle(admin, aggregated_ago=None):
    cid = uuid.uuid4()
    admin.execute("INSERT INTO cycle (id, name, status) VALUES (%s, 'c', 'released')", (cid,))
    if aggregated_ago is not None:
        admin.execute("INSERT INTO published_counts (cycle_id, destroyed) VALUES (%s, 5)", (cid,))  # the trigger stamps it
        admin.execute("UPDATE cycle_aggregation_time SET aggregated_at = %s WHERE cycle_id = %s", (NOW - aggregated_ago, cid))
    return cid


def seed(admin, cls, days, old):
    """One row of `cls` just past its period (old=True) or just inside it. Returns a SQL count that is 0/1 for it."""
    age = dt.timedelta(days=days) + (HOUR if old else -HOUR)
    if cls == "reports":
        c = cycle(admin)
        admin.execute("INSERT INTO report (cycle_id, reviewee, payload, released_at) VALUES (%s, 'p@example.test', %s, %s)",
                      (c, sealed(admin, c, "p@example.test", {}), NOW - age))
        admin.execute("INSERT INTO report_version (cycle_id, reviewee, version, payload, released_at) "
                      "VALUES (%s, 'p@example.test', 1, %s, %s)", (c, sealed(admin, c, "p@example.test", {}), NOW - age))
        return ("SELECT count(*) FROM report UNION ALL SELECT count(*) FROM report_version "
                "UNION ALL SELECT count(*) FROM cycle_report_key")
    if cls == "audit":
        c = cycle(admin)
        admin.execute("INSERT INTO cycle_audit (cycle_id, action, actor, holder, at) VALUES (%s, 'abandon', 'a', 'h', %s)", (c, NOW - age))
        return "SELECT count(*) FROM cycle_audit"
    if cls == "directory":  # needs the clock to be started first, see test_directory_clock
        return None
    c = cycle(admin, aggregated_ago=age)
    if cls == "receipts":
        admin.execute("INSERT INTO receipt (cycle_id, receipt_hash) VALUES (%s, decode(repeat('ab', 32), 'hex'))", (c,))
        return "SELECT count(*) FROM receipt"
    admin.execute("SET session_replication_role = replica")  # rows of a finished cycle: 0085 refuses to add them now
    admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved, done) "
                  "VALUES (%s, 'p@example.test', 'q@example.test', 'peer', true, true)", (c,))
    admin.execute("RESET session_replication_role")
    if cls == "reissue":
        admin.execute("INSERT INTO ballot_reissue VALUES (%s, 'q@example.test', 'p@example.test', 'peer')", (c,))
        return "SELECT count(*) FROM ballot_reissue"
    admin.execute("INSERT INTO issuance (cycle_id, reviewer, reviewee, role) VALUES (%s, 'q@example.test', 'p@example.test', 'peer')", (c,))
    return "SELECT count(*) FROM participant UNION ALL SELECT count(*) FROM issuance"


def counts(admin, sql):
    return [r[0] for r in admin.execute(sql).fetchall()]


@pytest.mark.parametrize("cls", ["reports", "receipts", "audit", "reissue", "participation"])
@pytest.mark.parametrize("old", [True, False], ids=["day-after", "day-before"])
def test_class_boundary(admin, job, cls, old):
    sql = seed(admin, cls, DAYS[cls], old)
    res = rp.run(job, DAYS, now=NOW)
    got = counts(admin, sql)
    assert got == [0 if old else 1] * len(got)
    assert (res[cls] > 0) is old


def test_a_report_never_opened_goes_from_the_closing_of_its_cycle(admin, job):  # migration 0186
    period, cids = dt.timedelta(days=DAYS["reports"]), []
    for ago in (period + HOUR, period - HOUR):
        cid = uuid.uuid4()
        admin.execute("INSERT INTO cycle (id, name, status) VALUES (%s, 'c', 'launched')", (cid,))
        admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))  # the trigger stamps it
        admin.execute("UPDATE cycle_closed_time SET closed_at = %s WHERE cycle_id = %s", (NOW - ago, cid))
        admin.execute("INSERT INTO report (cycle_id, reviewee, payload) VALUES (%s, 'p@example.test', %s)",
                      (cid, sealed(admin, cid, "p@example.test", {})))
        cids.append(cid)
    rp.run(job, DAYS, now=NOW)
    assert counts(admin, "SELECT cycle_id FROM report") == counts(admin, "SELECT cycle_id FROM cycle_report_key") == [cids[1]]


def test_the_protected_list_goes_with_the_last_report_of_the_cycle(admin, job):  # migration 0201
    old = dt.timedelta(days=DAYS["reports"]) + HOUR
    gone, kept = cycle(admin, aggregated_ago=old), cycle(admin, aggregated_ago=old)
    running = cycle(admin)  # not aggregated: no report yet, the protection must stay
    for cid in (gone, kept, running):
        admin.execute("INSERT INTO cycle_protected_person (cycle_id, person_key) VALUES (%s, 'k-hr')", (cid,))
    for cid, age in ((gone, old), (kept, HOUR)):
        admin.execute("INSERT INTO report (cycle_id, reviewee, payload, released_at) VALUES (%s, 'p@example.test', %s, %s)",
                      (cid, sealed(admin, cid, "p@example.test", {}), NOW - age))
    rp.run(job, DAYS, now=NOW)
    assert sorted(counts(admin, "SELECT cycle_id FROM cycle_protected_person")) == sorted([kept, running])


def test_directory_clock(admin, job):
    admin.execute("INSERT INTO directory_signin (work_email) VALUES ('gone@example.test'), ('here@example.test')")
    admin.execute("INSERT INTO directory (work_email, display_name) VALUES ('here@example.test', 'x')")
    rp.run(job, DAYS, now=NOW)  # starts the clock for the missing person, removes nothing
    left = lambda: counts(admin, "SELECT count(*) FROM directory_signin")[0]
    assert left() == 2
    rp.run(job, DAYS, now=NOW + dt.timedelta(days=365) - HOUR)
    assert left() == 2
    rp.run(job, DAYS, now=NOW + dt.timedelta(days=365) + HOUR)
    assert counts(admin, "SELECT work_email FROM directory_signin") == ["here@example.test"]


def test_own_group_members_who_left_are_purged_with_the_directory_class(admin, job):  # migration 0103
    admin.execute("INSERT INTO directory (person_key, work_email, display_name) VALUES ('p-here', 'here@example.test', 'x')")
    gid = admin.execute("INSERT INTO person_group (name, created_by) VALUES ('g', 'adm') RETURNING id").fetchone()[0]
    for key in ("p-gone", "p-back", "p-here"):
        admin.execute("INSERT INTO person_group_member (group_id, person_key, name) VALUES (%s, %s, %s)", (gid, key, key))
    members = lambda: counts(admin, "SELECT person_key FROM person_group_member ORDER BY 1")
    rp.run(job, DAYS, now=NOW)
    rp.run(job, DAYS, now=NOW + dt.timedelta(days=365) - HOUR)
    assert members() == ["p-back", "p-gone", "p-here"]
    admin.execute("INSERT INTO directory (person_key, work_email, display_name) VALUES ('p-back', 'back@example.test', 'y')")
    res = rp.run(job, DAYS, now=NOW + dt.timedelta(days=365) + HOUR)
    assert members() == ["p-back", "p-here"] and res["directory"] == 1
    assert counts(admin, "SELECT count(*) FROM person_group_gone") == [0]
    admin.execute("DELETE FROM person_group")


def test_dry_run_changes_nothing(admin, job):
    sqls = [seed(admin, cls, DAYS[cls], True) for cls in ("reports", "receipts", "audit", "reissue", "participation")]
    before = [counts(admin, s) for s in sqls]
    res = rp.run(job, DAYS, now=NOW, dry_run=True)
    assert [counts(admin, s) for s in sqls] == before
    assert counts(admin, "SELECT count(*) FROM retention_purge_record") == [0]
    assert all(res[c] > 0 for c in ("reports", "receipts", "audit", "reissue", "participation"))


def test_records_hold_no_personal_data_and_run_is_idempotent(admin, job):
    for cls in ("reports", "receipts", "audit", "reissue", "participation"):
        seed(admin, cls, DAYS[cls], True)
    first = rp.run(job, DAYS, now=NOW, mode="after_restore")
    second = rp.run(job, DAYS, now=NOW)
    assert sum(first[c] for c in rp.CLASS_ORDER) > 0
    assert sum(second[c] for c in rp.CLASS_ORDER) == 0
    cols = [r[0] for r in admin.execute("SELECT column_name FROM information_schema.columns "
                                        "WHERE table_name = 'retention_purge_record' ORDER BY ordinal_position")]
    assert cols == ["id", "class", "cycle_id", "rows_removed", "mode", "run_at"]
    dump = repr(admin.execute("SELECT * FROM retention_purge_record").fetchall())
    assert "example.test" not in dump and "after_restore" in dump


def test_raw_leftover_is_reported_not_deleted(admin, job):
    c = cycle(admin, aggregated_ago=HOUR)
    admin.execute("INSERT INTO submission (id, cycle_id, ciphertext, target_commit) VALUES (%s, %s, '\\x00', decode(repeat('cd', 32), 'hex'))",
                  (uuid.uuid4(), c))
    res = rp.run(job, DAYS, now=NOW)
    assert res["violations"] == [(c, "submission", 1)]
    assert counts(admin, "SELECT count(*) FROM submission") == [1]
    assert counts(admin, "SELECT rows_removed FROM retention_purge_record WHERE class = 'violation_raw_submission'") == [1]


def test_role_cannot_read_raw_data_and_target_check(admin, job, dbname):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        job.execute("SELECT count(*) FROM submission")
    rp.check_target(job, {rp.ENV_EXPECTED_DB: dbname})
    for env in ({}, {rp.ENV_EXPECTED_DB: dbname + "_other"}):
        with pytest.raises(rp.PurgeRefused):
            rp.check_target(job, env)
    admin.execute("RESET ROLE")
    with pytest.raises(rp.PurgeRefused):  # right database, wrong role
        rp.check_target(admin, {rp.ENV_EXPECTED_DB: dbname})


def test_days_from_env():
    assert rp.retention_days({"SURVEYS_RETENTION_REPORT_DAYS": "10"})["reports"] == 10
    with pytest.raises(rp.PurgeRefused):
        rp.retention_days({"SURVEYS_RETENTION_AUDIT_DAYS": "0"})


def test_audit_takes_the_change_journal_and_only_finished_cancel_requests(admin, job):  # migration 0079
    old, new = (NOW - dt.timedelta(days=DAYS["audit"]) + d for d in (-HOUR, HOUR))
    done, open_, fresh = cycle(admin), cycle(admin), cycle(admin)
    admin.execute("SET session_replication_role = replica")  # status is forward-only
    for cid, status in ((done, "abandoned"), (open_, "closed"), (fresh, "abandoned")):
        admin.execute("UPDATE cycle SET status = %s WHERE id = %s", (status, cid))
    admin.execute("RESET session_replication_role")
    for cid, at in ((done, old), (open_, old), (fresh, new)):
        admin.execute("INSERT INTO cycle_cancel_request (cycle_id, requested_by, reason, at) VALUES (%s, 'a', 'r', %s)",
                      (cid, at))
        admin.execute("INSERT INTO cycle_change (cycle_id, action, actor, at) VALUES (%s, 'rename', 'a', %s)", (cid, at))
    rp.run(job, DAYS, now=NOW)
    left = lambda t: {r[0] for r in admin.execute(f"SELECT cycle_id FROM {t}").fetchall()}  # noqa: E731
    assert left("cycle_cancel_request") == {open_, fresh}
    assert left("cycle_change") == {fresh}



def test_outside_reviewer_counts_stay_until_the_results_are_opened(admin, job):  # migration 0080
    """The job reads them when the results are opened: before that no age removes them."""
    old, new = (dt.timedelta(days=DAYS["participation"]) + d for d in (HOUR, -HOUR))
    gone, kept, never = cycle(admin, old), cycle(admin, new), cycle(admin)
    for cid in (gone, kept, never):
        admin.execute("INSERT INTO outside_reviewer_count (cycle_id, reviewee, n) VALUES (%s, 'r@example.test', 1)", (cid,))
    rp.run(job, DAYS, now=NOW)
    assert {r[0] for r in admin.execute("SELECT cycle_id FROM outside_reviewer_count").fetchall()} == {kept, never}
