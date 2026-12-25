"""Migration 0085: the list of reviewers is fixed at launch, in the database too. Real Postgres only: set
VEILBACK_TEST_PG_ADMIN_URL (skipped without it)."""
import threading
import time

import psycopg
import pytest

from test_pulse_migrations import ADMIN_URL, admin, cycle, dbname, refused  # noqa: F401  (fixtures and seeds)
from test_surveys_guards import web_conn
from older_cycle import decided
from veilback.web import repo_copy, repo_cycles, repo_guest, repo_nominate, repo_people

pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")

FIXED = "fixed at launch"
INSERT = "INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, %s, %s)"


def move(admin, cid, *statuses):  # noqa: F811
    with admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")  # the launch guards are not what is tested here
        for status in statuses:
            admin.execute("UPDATE cycle SET status = %s WHERE id = %s", (status, cid))


def seed(admin):  # noqa: F811
    """A draft with a reviewed person, one approved and one pending peer, and one outside reviewer."""
    cid = cycle(admin, kind="360")
    tag = str(cid)[:8]
    a, m, c = (f"{n}-{tag}@x.test" for n in ("a", "m", "c"))
    admin.execute("INSERT INTO directory (work_email, display_name, manager_email) VALUES (%s, 'A', %s), (%s, 'M', NULL), "
                  "(%s, 'C', NULL)", (a, m, m, c))
    for reviewer, role, approved in ((a, "self", True), (m, "manager", True), ("p1@x.test", "peer", True),
                                     ("p2@x.test", "peer", False)):
        admin.execute(INSERT, (cid, a, reviewer, role, approved))
    admin.execute("INSERT INTO external_reviewer (cycle_id, email, display_name, invited_by, token_hash, token_expires_at) "
                  "VALUES (%s, 'guest@other.test', 'G', 'adm@x.test', %s, now() + interval '1 day')", (cid, cid.bytes))
    admin.execute(INSERT, (cid, a, "guest@other.test", "peer", True))
    return cid, a, m, c


def rows(admin, cid):  # noqa: F811
    return sorted(admin.execute("SELECT reviewee, reviewer, role, approved FROM participant WHERE cycle_id = %s",
                                (cid,)).fetchall())


@pytest.mark.parametrize("path", [("launched",), ("launched", "closed"), ("launched", "closed", "released"),
                                  ("launched", "abandoned")])
def test_outside_a_draft_no_role_adds_moves_or_approves_a_reviewer(admin, dbname, path):  # noqa: F811
    cid, a, m, c = seed(admin)
    other = seed(admin)[0]  # a draft to move rows out of and into
    move(admin, cid, *path)
    before = rows(admin, cid)
    with web_conn(dbname) as web:
        for conn in (web, admin):  # the web role and the owner of the tables
            for role in ("self", "manager", "peer", "report"):
                refused(conn, INSERT, (cid, a, c, role, True))
            refused(conn, INSERT, (cid, a, c, "peer", False))
            refused(conn, "UPDATE participant SET approved = true WHERE cycle_id = %s AND reviewer = 'p2@x.test'", (cid,))
            refused(conn, "UPDATE participant SET approved = false WHERE cycle_id = %s AND reviewer = 'p1@x.test'", (cid,))
            refused(conn, "UPDATE participant SET reviewer = %s WHERE cycle_id = %s AND reviewer = 'p1@x.test'", (c, cid))
            refused(conn, "UPDATE participant SET role = 'report' WHERE cycle_id = %s AND reviewer = 'p1@x.test'", (cid,))
            refused(conn, "UPDATE participant SET cycle_id = %s WHERE cycle_id = %s", (other, cid))
            refused(conn, "UPDATE participant SET cycle_id = %s, reviewer = 'n@x.test' "
                          "WHERE cycle_id = %s AND reviewer = 'p1@x.test'", (cid, other))
        assert rows(admin, cid) == before
        web.execute("UPDATE participant SET done = true WHERE cycle_id = %s AND reviewer = 'p1@x.test'", (cid,))


def test_every_app_path_is_closed_after_the_launch_and_removal_cannot_make_room_for_a_swap(admin, dbname):  # noqa: F811
    cid, a, m, c = seed(admin)
    guest_id = admin.execute("SELECT id FROM external_reviewer WHERE cycle_id = %s", (cid,)).fetchone()[0]
    move(admin, cid, "launched")
    with web_conn(dbname) as web:
        assert not repo_nominate.add_peer(web, cid, a, c, "adm@x.test", True, 6)
        assert not repo_nominate.approve(web, cid, a, "p2@x.test", "adm@x.test", True)
        assert repo_cycles.add_extra_reviewer(web, cid, a, c, "adm@x.test", 6) == "not_draft"
        assert repo_cycles.set_manager(web, cid, a, c, "adm@x.test") == "not_draft"
        assert repo_people.remove_reviewer(web, cid, a, "p1@x.test", "peer", "adm@x.test") == "not_draft"
        with pytest.raises(repo_guest.Refused):
            repo_guest.invite(web, cid, a, "new@other.test", "N", "adm@x.test", b"h", b"p", "t", 6)
        # an approved peer row does not go, even past the app's own SQL
        with pytest.raises(psycopg.errors.RaiseException, match="unapproved proposal"):
            web.execute("DELETE FROM participant WHERE cycle_id = %s AND reviewer = 'p1@x.test'", (cid,))
        assert repo_nominate.remove(web, cid, a, "p2@x.test", "adm@x.test", True)  # a pending proposal may
        # the outside reviewer's seat: withdraw yes, hand over no
        for column, value in (("token_hash", b"new"), ("pass_hash", b"new"), ("display_name", "Somebody Else")):
            with pytest.raises(psycopg.errors.RaiseException, match=FIXED):
                web.execute(f"UPDATE external_reviewer SET {column} = %s WHERE id = %s", (value, guest_id))
        assert repo_guest.revoke(web, cid, guest_id, "adm@x.test")
        with pytest.raises(psycopg.errors.RaiseException):
            web.execute("UPDATE external_reviewer SET revoked_at = NULL WHERE id = %s", (guest_id,))
    assert {r[1] for r in rows(admin, cid)} == {a, m, "p1@x.test", "guest@other.test"}


def test_a_draft_still_takes_reviewers_and_a_copy_of_a_launched_cycle_is_a_draft(admin, dbname):  # noqa: F811
    cid, a, m, c = seed(admin)
    with web_conn(dbname) as web:
        assert repo_nominate.add_peer(web, cid, a, c, "adm@x.test", True, 6)
        assert repo_nominate.approve(web, cid, a, "p2@x.test", "adm@x.test", True)
        move(admin, cid, "launched")
        before = rows(admin, cid)
        copy = repo_copy.copy_cycle(web, cid, "TEST copy " + str(cid)[:8], "peers", "adm@x.test", 6, False)
    assert admin.execute("SELECT status FROM cycle WHERE id = %s", (copy["id"],)).fetchone()[0] == "draft"
    assert copy["peers"] and rows(admin, cid) == before


@pytest.mark.parametrize("first", ["launch", "add"])
def test_a_reviewer_added_while_the_launch_runs_is_in_before_it_or_refused(admin, dbname, first):  # noqa: F811
    cid, a, m, c = seed(admin)
    decided(admin, cid)
    result = []
    with web_conn(dbname) as one, web_conn(dbname) as two:
        def launch():
            two.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
            result.append("launched")

        def add():
            result.append(repo_nominate.add_peer(two, cid, a, c, "adm@x.test", True, 6))

        with one.transaction():
            if first == "launch":
                one.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
                other = threading.Thread(target=lambda: result.append(_refusal(two, cid, a, c)))
            else:
                assert repo_nominate.add_peer(one, cid, a, "p3@x.test", "adm@x.test", True, 6)
                other = threading.Thread(target=launch)
            other.start()
            time.sleep(0.5)
            assert not result  # it waits for the first transaction
        other.join(10)
    if first == "launch":
        assert result == ["refused"] and c not in {r[1] for r in rows(admin, cid)}
    else:
        assert result == ["launched"] and "p3@x.test" in {r[1] for r in rows(admin, cid)}


def _refusal(conn, cid, reviewee, reviewer):
    try:  # not add_peer: its own status condition would answer before the trigger does
        conn.execute(INSERT, (cid, reviewee, reviewer, "peer", True))
    except psycopg.errors.RaiseException:
        return "refused"
    return "added"
