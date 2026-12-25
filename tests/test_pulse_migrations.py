"""Pulse schema (migrations 0053-0055). Real throwaway Postgres only: set VEILBACK_TEST_PG_ADMIN_URL to a superuser DSN of a
scratch server (one fresh database per module). Without it the module is skipped; triggers, grants and the catalog are
only proven by a real database."""
import os
import uuid
from contextlib import contextmanager

import psycopg
import pytest

from older_cycle import any_creator
from veilback.core import protocol
from veilback.jobs import apply_migrations

ADMIN_URL = os.environ.get("VEILBACK_TEST_PG_ADMIN_URL")
pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")


@pytest.fixture(scope="module")
def dbname():
    name = "pulse_" + uuid.uuid4().hex[:10]
    with psycopg.connect(ADMIN_URL, autocommit=True) as c:
        c.execute(f'CREATE DATABASE "{name}"')
    try:
        yield name
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture(scope="module")
def admin(dbname):
    with psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname), autocommit=True) as conn:
        for f in sorted((f for f in apply_migrations.MIGRATIONS.iterdir() if f.name.endswith(".sql")), key=lambda f: f.name):
            with conn.transaction():
                conn.execute("SELECT set_config('surveys.protocol_namespace', %s, true)", (protocol.namespace(),))
                conn.execute(f.read_text(encoding="utf-8"))
        any_creator(conn)
        yield conn


@pytest.fixture
def as_role(dbname, admin):
    @contextmanager
    def go(role):
        with psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname), autocommit=True) as c:
            c.execute(f"SET ROLE {role}")
            yield c
    return go


def cycle(admin, kind="pulse", status="draft"):
    cid = uuid.uuid4()
    admin.execute("INSERT INTO cycle (id, name, kind) VALUES (%s, 'TEST c', %s)", (cid, kind))
    if status != "draft":
        if kind == "360" and admin.execute("SELECT 1 FROM information_schema.columns WHERE table_name = 'cycle' "
                                          "AND column_name = 'access_confirmed_at'").fetchone():
            admin.execute("UPDATE cycle SET access_confirmed_by = 'x', access_confirmed_at = now() WHERE id = %s", (cid,))
        for s in ("launched", "closed"):
            admin.execute("UPDATE cycle SET status = %s WHERE id = %s", (s, cid))
            if s == status:
                break
    return cid


def wave(admin, people=("p1", "p2", "p3"), status="draft"):
    """A pulse wave with questions and a counted audience; status launched/closed walks it through the launch."""
    cid = cycle(admin)
    sid = uuid.uuid4()
    admin.execute("INSERT INTO pulse_series (id, name, template_code, created_by) VALUES (%s, 's', 't', 'pk')", (sid,))
    admin.execute("INSERT INTO pulse_wave (cycle_id, series_id, wave_no, closes_on) VALUES (%s, %s, 1, '2030-01-01')", (cid, sid))
    admin.execute("INSERT INTO pulse_wave_question VALUES (%s, 1, 'enps', 'nps11')", (cid,))
    for p in people:
        admin.execute("INSERT INTO pulse_audience VALUES (%s, %s)", (cid, p))
    admin.execute("UPDATE pulse_wave SET audience_count = %s WHERE cycle_id = %s", (len(people), cid))
    for s in ("launched", "closed"):
        if status == "draft":
            break
        admin.execute("UPDATE cycle SET status = %s WHERE id = %s", (s, cid))
        if s == status:
            break
    return cid


def refused(conn, sql, args=()):
    with pytest.raises(psycopg.Error):
        conn.execute(sql, args)


def test_kind_default_360_and_locked_after_draft(admin):
    c360 = cycle(admin, kind="360")
    assert admin.execute("SELECT kind FROM cycle WHERE id = %s", (c360,)).fetchone()[0] == "360"
    refused(admin, "INSERT INTO cycle (name, kind) VALUES ('x', 'bogus')")
    admin.execute("UPDATE cycle SET kind = 'pulse' WHERE id = %s", (c360,))  # still a draft
    admin.execute("UPDATE cycle SET kind = '360' WHERE id = %s", (c360,))
    admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (c360,))
    refused(admin, "UPDATE cycle SET kind = 'pulse' WHERE id = %s", (c360,))


def test_role_pulse_only_on_pulse_cycles_and_360_roles_unchanged(admin):
    def key(cid, role):
        admin.execute("INSERT INTO cycle_role_key VALUES (%s, %s, '\\x01', 'f', '\\x02')", (cid, role))
    p, t = cycle(admin), cycle(admin, kind="360")
    key(p, "pulse")
    key(t, "peer")
    refused(admin, "INSERT INTO cycle_role_key VALUES (%s, 'pulse', '\\x01', 'f', '\\x02')", (t,))
    refused(admin, "INSERT INTO cycle_role_key VALUES (%s, 'self', '\\x01', 'f', '\\x02')", (p,))
    refused(admin, "INSERT INTO cycle_role_key VALUES (%s, 'bogus', '\\x01', 'f', '\\x02')", (cycle(admin),))
    refused(admin, "INSERT INTO participant (cycle_id, reviewee, reviewer, role) VALUES (%s, 'a', 'b', 'pulse')", (t,))
    refused(admin, "INSERT INTO participant (cycle_id, reviewee, reviewer, role) VALUES (%s, 'a', 'b', 'self')", (p,))


def test_roster_has_no_time_or_address_column(admin):
    cols = admin.execute(
        "SELECT table_name, column_name, data_type FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name IN ('pulse_audience', 'pulse_issuance')").fetchall()
    assert {c[1] for c in cols} == {"cycle_id", "person_key", "blinded_hash", "seg_label"}  # the hash (0058): issuance only
    assert [c[0] for c in cols if c[1] == "seg_label"] == ["pulse_audience"]  # the department (0066)
    assert [c[0] for c in cols if c[1] == "blinded_hash"] == ["pulse_issuance"]
    assert not [c for c in cols if "time" in c[2] or c[2] in ("date", "interval")]
    assert not [c for c in cols if "mail" in c[1] or "address" in c[1]]


def test_roster_privileges_keep_the_anonymity_split(admin):
    def priv(role, table, p):
        return admin.execute("SELECT has_table_privilege(%s, %s, %s)", (role, table, p)).fetchone()[0]
    for t in ("pulse_audience", "pulse_issuance"):
        assert priv("surveys_web", t, "SELECT") and priv("surveys_web", t, "INSERT")
        assert not priv("surveys_web", t, "UPDATE") and not priv("surveys_web", t, "DELETE")
        assert not priv("surveys_aggregate", t, "SELECT")
        for p in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            assert not priv("surveys_submit", t, p)
    for t in ("pulse_series", "pulse_wave", "pulse_wave_question", "pulse_segment_frame", "pulse_result"):
        assert not priv("surveys_submit", t, "SELECT") and not priv("surveys_submit", t, "INSERT")
    for t in ("submission", "spent_token"):
        assert not priv("surveys_web", t, "SELECT") and not priv("surveys_web", t, "INSERT")


def test_audience_frozen_at_launch_and_one_issuance_per_person(admin):
    cid = wave(admin, status="launched")
    refused(admin, "INSERT INTO pulse_audience VALUES (%s, 'late')", (cid,))
    refused(admin, "DELETE FROM pulse_audience WHERE cycle_id = %s", (cid,))
    refused(admin, "UPDATE pulse_audience SET person_key = 'x' WHERE cycle_id = %s", (cid,))
    refused(admin, "UPDATE pulse_wave SET audience_count = 99 WHERE cycle_id = %s", (cid,))
    refused(admin, "INSERT INTO pulse_wave_question VALUES (%s, 2, 'q', 'agree5')", (cid,))
    admin.execute("INSERT INTO pulse_issuance VALUES (%s, 'p1')", (cid,))
    refused(admin, "INSERT INTO pulse_issuance VALUES (%s, 'p1')", (cid,))  # P21
    refused(admin, "INSERT INTO pulse_issuance VALUES (%s, 'stranger')", (cid,))  # not in the audience
    refused(admin, "DELETE FROM pulse_issuance WHERE cycle_id = %s", (cid,))  # wave still launched


def test_blinded_hash_is_fixed_while_launched_and_cleared_by_the_close(admin, as_role):
    cid, other = wave(admin, status="launched"), wave(admin, status="launched")
    for c in (cid, other):
        admin.execute("INSERT INTO pulse_issuance VALUES (%s, 'p1', %s)", (c, b"\x01" * 32))
    refused(admin, "INSERT INTO pulse_issuance VALUES (%s, 'p2', '\\x01')", (cid,))  # 32 bytes or nothing
    for value in (None, b"\x02" * 32):
        refused(admin, "UPDATE pulse_issuance SET blinded_hash = %s WHERE cycle_id = %s", (value, cid))
    with as_role("surveys_web") as web:  # the web role has no UPDATE on the roster; the trigger does the clearing
        web.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
    rows = "SELECT person_key, blinded_hash FROM pulse_issuance WHERE cycle_id = %s"
    assert admin.execute(rows, (cid,)).fetchall() == [("p1", None)]  # the row stays, for the issued count
    assert bytes(admin.execute(rows, (other,)).fetchone()[1]) == b"\x01" * 32  # another wave is not touched
    refused(admin, "UPDATE pulse_issuance SET blinded_hash = %s WHERE cycle_id = %s", (b"\x02" * 32, cid))
    refused(admin, "UPDATE pulse_issuance SET person_key = 'p2' WHERE cycle_id = %s", (cid,))


def test_launch_needs_counted_audience_and_questions(admin):
    cid = wave(admin, people=("p1", "p2"))
    admin.execute("UPDATE pulse_wave SET audience_count = 5 WHERE cycle_id = %s", (cid,))
    refused(admin, "UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
    bare = cycle(admin)
    refused(admin, "UPDATE cycle SET status = 'launched' WHERE id = %s", (bare,))
    refused(admin, "INSERT INTO pulse_wave (cycle_id, series_id, wave_no, closes_on) "
                   "SELECT %s, id, 2, '2030-01-01' FROM pulse_series LIMIT 1", (cycle(admin, kind="360"),))


def test_ballot_issuance_by_web_only_while_launched(admin, as_role):
    cid = wave(admin, status="launched")
    with as_role("surveys_web") as web:
        web.execute("INSERT INTO pulse_issuance VALUES (%s, 'p2')", (cid,))
        assert web.execute("SELECT count(*) FROM pulse_issuance WHERE cycle_id = %s", (cid,)).fetchone()[0] == 1
        refused(web, "SELECT count(*) FROM submission")
    with as_role("surveys_submit") as relay:
        refused(relay, "SELECT count(*) FROM pulse_issuance")


def test_result_insert_only_for_aggregate_and_read_only_after(admin, as_role):
    cid = wave(admin, status="closed")
    cell = "INSERT INTO pulse_result VALUES (%s, 'total', 'total', true, '{\"v\": 1}')"
    with as_role("surveys_web") as web:
        refused(web, cell, (cid,))
    with as_role("surveys_aggregate") as agg:
        agg.execute(cell, (cid,))
        refused(agg, "UPDATE pulse_result SET shown = false")
        refused(agg, "DELETE FROM pulse_result")
        refused(agg, "INSERT INTO pulse_result VALUES (%s, 'team', 'x', false, '{}')", (cid,))  # hidden cell has no payload
    with as_role("surveys_web") as web:
        assert web.execute("SELECT count(*) FROM pulse_result WHERE cycle_id = %s", (cid,)).fetchone()[0] == 1
        refused(web, "UPDATE pulse_result SET shown = false")
    refused(admin, "UPDATE pulse_result SET shown = false WHERE cycle_id = %s", (cid,))
    refused(admin, "DELETE FROM pulse_result WHERE cycle_id = %s", (cid,))
    refused(admin, "TRUNCATE pulse_result")
    admin.execute("INSERT INTO published_counts (cycle_id, destroyed) VALUES (%s, 3)", (cid,))
    refused(admin, "INSERT INTO pulse_result VALUES (%s, 'total', 'total2', true, '{}')", (cid,))  # aggregated once


def test_result_refused_before_close(admin):
    cid = wave(admin, status="launched")
    refused(admin, "INSERT INTO pulse_result VALUES (%s, 'total', 'total', true, '{}')", (cid,))


def test_aggregation_destroys_roster_and_purge_role_deletes_results(admin, as_role):
    cid = wave(admin, status="launched")
    admin.execute("INSERT INTO pulse_issuance VALUES (%s, 'p1')", (cid,))
    admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
    admin.execute("INSERT INTO published_counts (cycle_id) VALUES (%s)", (cid,))
    with as_role("surveys_aggregate") as agg:
        assert agg.execute("SELECT pulse_issued_count(%s)", (cid,)).fetchone()[0] == 1
        agg.execute("INSERT INTO pulse_result VALUES (%s, 'total', 'total', true, '{}')", (cid,))
        agg.execute("UPDATE published_counts SET received = 1, destroyed = 1 WHERE cycle_id = %s", (cid,))
        # the stamp trigger put the wave into the leftover check: roster rows still there = a violation
    with as_role("surveys_retention") as purge:
        left = purge.execute("SELECT class, n FROM retention_raw_leftovers() WHERE cycle_id = %s ORDER BY 1", (cid,)).fetchall()
        assert left == [("pulse_audience", 3), ("pulse_issuance", 1)]
    with as_role("surveys_aggregate") as agg:
        assert agg.execute("SELECT pulse_destroy_roster(%s)", (cid,)).fetchone()[0] == 4
    with as_role("surveys_retention") as purge:
        assert purge.execute("SELECT count(*) FROM retention_raw_leftovers() WHERE cycle_id = %s", (cid,)).fetchone()[0] == 0
        assert len(purge.execute("DELETE FROM pulse_result WHERE cycle_id IN (SELECT cycle_id FROM cycle_aggregation_time) "
                                 "AND cycle_id = %s RETURNING 1", (cid,)).fetchall()) == 1
    live = wave(admin, status="launched")
    with as_role("surveys_aggregate") as agg:
        refused(agg, "SELECT pulse_destroy_roster(%s)", (live,))  # not closed


def test_audit_actions_extended_and_old_ones_kept(admin):
    cid = cycle(admin)
    for a in ("pulse_launch", "pulse_remind", "pulse_export", "launch", "dev_fake_fill"):
        admin.execute("INSERT INTO cycle_audit (cycle_id, action, actor) VALUES (%s, %s, 'a')", (cid, a))
    refused(admin, "INSERT INTO cycle_audit (cycle_id, action, actor) VALUES (%s, 'bogus', 'a')", (cid,))
