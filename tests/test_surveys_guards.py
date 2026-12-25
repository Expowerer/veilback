"""Migrations 0060 (guards that only Python covered) and 0061 (the view-as view), plus two repo rules that need real rows:
nominations never go to a pulse wave, and a released report is never recalibrated without a reason. Real Postgres only: set
VEILBACK_TEST_PG_ADMIN_URL (skipped without it)."""
import threading
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from psycopg.rows import dict_row

from test_pulse_migrations import ADMIN_URL, admin, as_role, cycle, dbname, refused, wave  # noqa: F401  (fixtures and seeds)
from veilback.web import repo_calibrate, repo_cycles, repo_nominate, repo_pulse
from older_cycle import one_step
from sealed import sealed

pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")


def web_conn(dbname, role="surveys_web", options=""):  # noqa: F811
    conn = psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname, options=options), autocommit=True, row_factory=dict_row)
    conn.execute(f"SET ROLE {role}")
    return conn


def participant(conn, cid, reviewer="b@x.test"):
    conn.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role) VALUES (%s, 'a@x.test', %s, 'peer')", (cid, reviewer))


def question(conn, cid):
    conn.execute("INSERT INTO cycle_question (cycle_id, position, question_id) VALUES (%s, 1, 'q1')", (cid,))


# --- 0060
def test_a_frozen_question_cannot_be_moved_out_of_or_into_a_launched_cycle(admin, as_role):  # noqa: F811
    live, draft = wave(admin, status="launched"), wave(admin)
    admin.execute("INSERT INTO pulse_wave_question VALUES (%s, 2, 'voice', 'agree5')", (draft,))
    with as_role("surveys_web") as web:
        for src, dst in ((live, draft), (draft, live)):
            refused(web, "UPDATE pulse_wave_question SET cycle_id = %s, position = 9 WHERE cycle_id = %s AND question_code <> 'voice'", (dst, src))
        web.execute("UPDATE pulse_wave_question SET position = 3 WHERE cycle_id = %s AND position = 2", (draft,))  # a draft is still editable
        web.execute("INSERT INTO pulse_segment_frame VALUES (%s, 'team', 'x', 5)", (draft,))
        refused(web, "UPDATE pulse_segment_frame SET cycle_id = %s WHERE cycle_id = %s", (wave(admin), draft))
    assert admin.execute("SELECT count(*) FROM pulse_wave_question WHERE cycle_id = %s", (live,)).fetchone()[0] == 1


def test_a_360_question_cannot_be_moved_out_of_or_into_a_launched_cycle(admin, as_role):  # noqa: F811
    live, draft, other = (cycle(admin, kind="360") for _ in range(3))
    question(admin, live)
    question(admin, draft)
    admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (live,))
    with as_role("surveys_web") as web:
        refused(web, "UPDATE cycle_question SET cycle_id = %s WHERE cycle_id = %s", (other, live))
        refused(web, "UPDATE cycle_question SET cycle_id = %s, position = 2 WHERE cycle_id = %s", (live, draft))
        web.execute("UPDATE cycle_question SET text = 'x' WHERE cycle_id = %s", (draft,))
    assert admin.execute("SELECT count(*) FROM cycle_question WHERE cycle_id = %s", (live,)).fetchone()[0] == 1


def test_the_web_role_creates_a_cycle_only_as_a_draft(admin, as_role):  # noqa: F811
    with as_role("surveys_web") as web:
        for kind in ("360", "pulse"):
            for status in ("launched", "closed", "released", "abandoned"):
                with pytest.raises(psycopg.errors.RaiseException, match="created as a draft"):
                    web.execute("INSERT INTO cycle (name, kind, status) VALUES ('TEST s', %s, %s)", (kind, status))
            web.execute("INSERT INTO cycle (name, kind) VALUES ('TEST s', %s)", (kind,))
    admin.execute("INSERT INTO cycle (name, status) VALUES ('seed', 'released')")  # the owner's seeds still work


def test_a_360_row_cannot_be_moved_into_a_pulse_wave(admin, as_role):  # noqa: F811
    p, t, t2 = cycle(admin), cycle(admin, kind="360"), cycle(admin, kind="360")
    with as_role("surveys_web") as web:
        participant(web, t)
        refused(web, "UPDATE participant SET cycle_id = %s WHERE cycle_id = %s", (p, t))
        web.execute("UPDATE participant SET approved = true, done = true WHERE cycle_id = %s", (t,))
        web.execute("UPDATE participant SET cycle_id = %s WHERE cycle_id = %s", (t2, t))  # between 360 cycles: as before
    admin.execute("INSERT INTO issuance (cycle_id, reviewee, reviewer, role) VALUES (%s, 'a@x.test', 'b@x.test', 'peer')", (t2,))
    with pytest.raises(psycopg.errors.RaiseException, match="P13"):
        admin.execute("UPDATE issuance SET cycle_id = %s WHERE cycle_id = %s", (p, t2))


def test_a_360_draft_with_rows_cannot_become_a_pulse_wave(admin, as_role):  # noqa: F811
    for fill in (participant, question):
        cid = cycle(admin, kind="360")
        with as_role("surveys_web") as web:
            fill(web, cid)
            with pytest.raises(psycopg.errors.RaiseException, match="cannot become a pulse wave"):
                web.execute("UPDATE cycle SET kind = 'pulse' WHERE id = %s", (cid,))
            web.execute("UPDATE cycle SET name = 'TEST renamed' WHERE id = %s", (cid,))


# --- 0061
def test_the_view_as_cycle_view_has_every_column_of_the_table_and_the_rights_of_0040(admin):  # noqa: F811
    cols = "SELECT column_name, data_type FROM information_schema.columns WHERE table_schema = %s AND table_name = 'cycle' ORDER BY ordinal_position"
    assert admin.execute(cols, ("view_as",)).fetchall() == admin.execute(cols, ("public",)).fetchall()
    meta = "SELECT relowner, reloptions FROM pg_class WHERE oid = %s::regclass"
    owner, options = admin.execute(meta, ("view_as.cycle",)).fetchone()
    assert options is None and owner == admin.execute(meta, ("public.cycle",)).fetchone()[0]
    grants = admin.execute("SELECT grantee, privilege_type FROM information_schema.role_table_grants WHERE table_schema = 'view_as' "
                           "AND grantee <> (SELECT pg_get_userbyid(%s))", (owner,)).fetchall()
    assert set(grants) == {("surveys_web", "SELECT")}  # also the forms of 0180, read only


def test_the_cycle_queries_run_under_the_view_as_search_path(admin, dbname):  # noqa: F811
    cid = cycle(admin, kind="360")
    with web_conn(dbname, options="-c search_path=view_as,public") as web:
        assert str(cid) in {str(r["id"]) for r in repo_cycles.list_cycles(web)}
        assert repo_cycles.get_cycle(web, cid)["test_keys"] is False
        assert repo_pulse.my_waves(web, "nobody@x.test") == []
        assert repo_nominate.pick_cycle(web, cid)["id"] == cid


# --- repo rules
def test_nominations_never_go_to_a_pulse_wave(admin, dbname):  # noqa: F811
    live = wave(admin, status="launched")
    draft = cycle(admin, kind="360")
    with web_conn(dbname) as web:
        assert repo_nominate.pick_cycle(web, live) is None and repo_nominate.pick_cycle(web, draft)["id"] == draft
        picked = repo_nominate.pick_cycle(web)["id"]
    assert admin.execute("SELECT kind FROM cycle WHERE id = %s", (picked,)).fetchone()[0] == "360"


def test_a_release_during_a_calibration_refuses_the_item_without_a_reason(admin, dbname):  # noqa: F811
    cid = cycle(admin, kind="360", status="closed")
    one_step(admin, cid)
    for who in ("a@x.test", "b@x.test"):
        admin.execute("INSERT INTO report (cycle_id, reviewee, payload, calibrated, calibration_reason) VALUES (%s, %s, %s, %s, %s)",
                      (cid, who, sealed(admin, cid, who, {}), sealed(admin, cid, who, 3.5, "calibrated"),
                       sealed(admin, cid, who, "why", "calibration_reason")))
    started = threading.Event()

    def clear():  # HR 1 read the form before the release: a blank cell is (None, None)
        with web_conn(dbname) as c:
            started.set()
            repo_calibrate.save_calibration(c, cid, "hr1@x.test", [("b@x.test", 2.0, "x"), ("a@x.test", None, None)])

    with ThreadPoolExecutor(1) as ex, web_conn(dbname) as hr2:
        with hr2.transaction():
            repo_calibrate.release(hr2, cid, "hr2@x.test", "a@x.test")  # holds the cycle lock until the commit
            saving = ex.submit(clear)
            started.wait(10)
        with pytest.raises(repo_calibrate.ReasonNeeded):
            saving.result(timeout=20)
        state = {k: (str(v["calibrated"]), v["calibration_reason"]) for k, v in repo_calibrate.list_state(hr2, cid).items()}
        assert state == {"a@x.test": ("3.5", "why"), "b@x.test": ("3.5", "why")}  # nothing saved, not even the other item
        # with a reason, and for an unreleased report without one, a save works as before
        assert repo_calibrate.save_calibration(hr2, cid, "hr1@x.test", [("a@x.test", None, "повернули"), ("b@x.test", None, None)]) == 2
    assert issubclass(repo_calibrate.ReasonNeeded, repo_calibrate.NotClosed)  # the screen answers 409
