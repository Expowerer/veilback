"""Migration 0190: the flag a cycle gets at its launch, the settings around it and who counts as a protected person.
Needs VEILBACK_TEST_PG_ADMIN_URL (skipped without it)."""
import psycopg
import pytest

from older_cycle import before_owner_rules, older_rules
from test_pulse_migrations import ADMIN_URL, admin, cycle, dbname, wave  # noqa: F401  (fixtures and seeds)
from test_surveys_guards import web_conn
from veilback.web import repo_cycles

pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")
CONFIRM = ("UPDATE cycle SET access_confirmed_by = %s, access_confirmed_person = 'k-own', access_confirmed_actor = 'a@x.test', "
           "access_confirmed_at = now() WHERE id = %s")


@pytest.fixture
def web(admin, dbname):  # noqa: F811
    with web_conn(dbname) as conn:
        yield conn


def flag(conn, cid):
    return conn.execute("SELECT owner_rules FROM cycle WHERE id = %s", (cid,)).fetchone()[0]


def refused(conn, sql, *args):
    with pytest.raises(psycopg.errors.RaiseException):
        conn.execute(sql, args)


def test_the_launch_of_a_360_cycle_sets_the_flag_and_nothing_else_does(admin, web):  # noqa: F811
    draft = cycle(admin, kind="360")
    got = repo_cycles.get_cycle(web, draft)
    assert {k: got[k] for k in ("owner_rules", "forms_together", "low_letter", "extended_from")} == {
        "owner_rules": False, "forms_together": True, "low_letter": True, "extended_from": None}
    web.execute("UPDATE cycle SET owner_rules = true, extended_from = now() WHERE id = %s", (draft,))  # not by hand in a draft
    got = repo_cycles.get_cycle(web, draft)
    assert got["owner_rules"] is False and got["extended_from"] is None
    assert flag(admin, cycle(admin, kind="360", status="closed")) and not flag(admin, wave(admin, status="launched"))
    assert not web.execute("INSERT INTO cycle (name, owner_rules, created_by) VALUES ('TEST x', true, 'k-own') "
                           "RETURNING owner_rules").fetchone()["owner_rules"]
    admin.execute("ALTER TABLE cycle ENABLE TRIGGER cycle_has_creator")
    refused(web, "INSERT INTO cycle (name) VALUES ('TEST no creator')")  # 0207


def test_the_settings_change_only_in_the_draft_and_an_extension_only_by_its_functions(admin, web):  # noqa: F811
    cid = cycle(admin, kind="360")
    web.execute("UPDATE cycle SET forms_together = false, low_letter = false WHERE id = %s", (cid,))
    admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES ('o@x.test', 'Own', 'k-own')")
    admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES ('a@x.test', 'Adm', 'k-a')")
    admin.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES ('a@x.test', 'surveys_admin', 'k-a')")
    web.execute(CONFIRM, ("Own", cid))
    with pytest.raises(psycopg.errors.CheckViolation):
        web.execute("UPDATE cycle SET access_confirmed_at = NULL WHERE id = %s", (cid,))
    admin.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
    for change in ("owner_rules = false", "forms_together = true", "low_letter = true",
                   "access_confirmed_by = NULL, access_confirmed_at = NULL"):
        refused(web, f"UPDATE cycle SET {change} WHERE id = %s", cid)
        refused(admin, f"UPDATE cycle SET {change} WHERE id = %s", cid)
    refused(web, "UPDATE cycle SET extended_from = now() WHERE id = %s", cid)
    admin.execute("UPDATE cycle SET extended_from = now() WHERE id = %s", (cid,))  # as a definer function does
    admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
    refused(admin, "UPDATE cycle SET extended_from = NULL WHERE id = %s", cid)


def test_the_flag_is_there_for_the_other_triggers_of_the_launch(admin):  # noqa: F811
    first = admin.execute("SELECT min(tgname COLLATE \"C\") FROM pg_trigger WHERE tgrelid = 'cycle'::regclass AND NOT tgisinternal "
                          "AND tgtype & 2 = 2").fetchone()[0]
    assert first == "cycle_a_owner_rules"


def test_a_cycle_launched_before_and_a_protected_person(admin, web):  # noqa: F811
    with older_rules(admin):
        old = cycle(admin, kind="360", status="launched")
    new, late = cycle(admin, kind="360", status="launched"), cycle(admin, kind="360", status="launched")
    before_owner_rules(admin, late)
    assert (flag(admin, old), flag(admin, new), flag(admin, late)) == (False, True, False)
    refused(admin, "UPDATE cycle SET owner_rules = true WHERE id = %s", old)
    for cid in (old, new):
        admin.execute("INSERT INTO cycle_protected_person VALUES (%s, 'k-hr')", (cid,))
    ask = "SELECT report_is_protected(%s, %s) AS yes"
    assert [web.execute(ask, (cid, who)).fetchone()["yes"] for cid in (old, new) for who in ("k-hr", "k-other", None)] == [
        False, False, False, True, False, True]
    refused(web, "DELETE FROM cycle_protected_person")  # 0191: the application takes rows back in a draft only
