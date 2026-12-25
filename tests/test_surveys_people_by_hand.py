"""Migration 0151: a manager corrected by hand, a person added by hand, people who left. Neither change gives a right to
sign in, and a correction opens no earlier report. Needs VEILBACK_TEST_PG_ADMIN_URL (skipped without it)."""
import uuid
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from older_cycle import older_rules
from sealed import sealed
from test_pulse_migrations import ADMIN_URL, admin, dbname  # noqa: F401  (fixtures)
from test_surveys_guards import web_conn
from test_surveys_people import app_on, post, signed
from veilback.core.directory import hand_conflicts, with_hand_changes
from veilback.jobs import retention_purge
from veilback.jobs.directory_sync import sync_directory, sync_grants
from veilback.web import repo_directory, repo_report, repo_team, repo_web, web as web_module

pg = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")
ANN, BOB, MIA, ZED, HR = (f"{n}@firm.test" for n in ("ann", "bob", "mia", "zed", "hana"))


def record(email, name, manager=None, status="Active"):
    return {"Zoho_ID": "z-" + email.split("@")[0], "EmailID": email, "Full_Name_EN": name, "Reporting_To.MailID": manager,
            "Employeestatus": status, "Department": "Dev"}


STAFF = [record(ANN, "Ann", MIA), record(BOB, "Bob", MIA), record(MIA, "Mia"), record(ZED, "Zed"), record(HR, "Hana")]


# --- the pure part
def test_hand_changes_go_on_top_of_each_new_copy():
    rows = [("ann@x", "Ann", "mia@x", "D", "k-ann"), ("mia@x", "Mia", None, "D", "k-mia"), ("zed@x", "Zed", None, "D", "k-zed")]
    manual = [("hand:1", "new@x", "New", "k-mia"), ("hand:2", "zed@x", "Zed by hand", None)]
    out, source, arrived = with_hand_changes(rows, manual, {"k-ann": "k-zed", "hand:1": "k-ann"})
    assert out == [("ann@x", "Ann", "zed@x", "D", "k-ann"), rows[1], rows[2], ("new@x", "New", "ann@x", None, "hand:1")]
    assert source == {"k-ann": "mia@x", "hand:1": "mia@x"} and arrived == []
    assert hand_conflicts(rows, manual) == [("zed@x", "Zed", "hand_conflict")]  # Zed's record is another person's
    rows[2] = (*rows[2][:4], "hand:2")
    assert with_hand_changes(rows, manual, {})[2] == ["hand:2"] and hand_conflicts(rows, manual) == []
    # the chosen manager left: the source's manager counts; «no manager» is a choice too
    assert with_hand_changes(rows, [], {"k-ann": "k-gone"})[0][0][2] == "mia@x"
    assert with_hand_changes(rows, [], {"k-ann": None})[0][0][2] is None


# --- the database
@pytest.fixture
def world(admin, dbname):  # noqa: F811
    """The directory of a small firm, replaced by the real sync job; the tables of 0151 are empty."""
    for table in ("manager_correction", "manual_person", "directory_left", "person_identity", "person_source",
                  "directory_grant", "directory_mismatch", "directory_signin", "directory"):
        admin.execute(f"DELETE FROM {table}")

    def sync(records=STAFF):
        with web_conn(dbname, role="surveys_sync") as conn:
            return sync_directory(conn, records)
    sync()
    admin.execute("INSERT INTO directory_grant (email, scope, person_key) SELECT %s, 'surveys_admin', person_key "
                  "FROM directory WHERE work_email = %s", (HR, HR))
    with web_conn(dbname) as conn:
        conn.sync = sync
        yield conn


def boss(conn, email):
    return conn.execute("SELECT manager_email AS m FROM directory WHERE work_email = %s", (email,)).fetchone()["m"]


def row(conn, email):
    return next(p for p in repo_directory.people(conn) if p["work_email"] == email)


@pg
def test_a_corrected_manager_outlives_the_sync_is_marked_and_can_be_undone(world):
    assert repo_directory.correct_manager(world, ANN, ZED, HR) == "ok" and boss(world, ANN) == ZED
    world.sync()
    assert boss(world, ANN) == ZED and boss(world, BOB) == MIA
    mine = row(world, ANN)
    assert mine["corrected"] and mine["source_manager"] == "Mia" and not row(world, BOB)["corrected"]
    # the source system moves on meanwhile: the correction stays, undo gives today's value
    world.sync([record(ANN, "Ann", BOB), *STAFF[1:]])
    assert boss(world, ANN) == ZED and row(world, ANN)["source_manager"] == "Bob"
    # the chosen manager leaves: the source's manager counts and the page says so
    world.sync([record(ANN, "Ann", BOB), *[r for r in STAFF[1:] if r["EmailID"] != ZED]])
    assert boss(world, ANN) == BOB and row(world, ANN)["chosen_left"]
    assert repo_directory.undo_correction(world, ANN, HR) and boss(world, ANN) == BOB
    assert not repo_directory.undo_correction(world, ANN, HR)
    world.sync()
    assert boss(world, ANN) == MIA


@pg
def test_what_a_correction_refuses(world):
    ask = lambda who, manager: repo_directory.correct_manager(world, who, manager, HR)  # noqa: E731
    assert (ask("no@firm.test", ZED), ask(ANN, "no@firm.test"), ask(ANN, ANN)) == ("person", "manager", "self")
    assert ask(MIA, ANN) == "loop"  # Ann reports to Mia
    assert ask(ANN, "") == "ok" and boss(world, ANN) is None  # nobody above
    for sql in ("INSERT INTO manager_correction (person_key, set_by) VALUES ('k', 'x')", "UPDATE directory SET manager_email = 'x'",
                "DELETE FROM manual_person", "INSERT INTO directory_left (person_key, work_email, display_name) VALUES ('k','a','b')",
                "INSERT INTO person_source (source_id, person_key) VALUES ('s', 'hand:x')"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            world.execute(sql)


def report(admin, person, reader, fixed=True, released=True, launched=timedelta(days=30)):  # noqa: F811
    """A finished cycle of `person` whose report `reader` may open as the manager of that time."""
    cid, now = uuid.uuid4(), datetime.now(timezone.utc)
    admin.execute("INSERT INTO cycle (id, name, kind) VALUES (%s, 'TEST r', '360')", (cid,))
    admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, 'self', true)",
                  (cid, person, person))
    key = admin.execute("SELECT person_key FROM directory WHERE work_email = %s", (reader,)).fetchone()[0]
    with admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("UPDATE cycle SET status = 'closed', launched_at = %s, recipients_fixed = %s WHERE id = %s",
                      (now - launched, fixed, cid))
        if fixed:
            admin.execute("INSERT INTO report_recipient (cycle_id, reviewee, role, person_key) VALUES (%s, %s, 'manager', %s)",
                          (cid, person, key))
        admin.execute("INSERT INTO report (cycle_id, reviewee, payload) VALUES (%s, %s, %s)", (cid, person, sealed(admin, cid, person, {})))
    if released:
        admin.execute("UPDATE report SET released_at = now() WHERE cycle_id = %s", (cid,))
    return cid


@pg
def test_a_corrected_manager_opens_no_earlier_report_and_the_earlier_one_loses_none(world, admin):  # noqa: F811
    with older_rules(admin):  # what a cycle launched before 0190 does
        published = report(admin, ANN, MIA)
        old_kind = report(admin, ANN, MIA, fixed=False)  # launched before 0104, published
        waiting = report(admin, ANN, MIA, fixed=False, released=False)  # launched before 0104, not published yet
        fixed_waiting = report(admin, ANN, MIA, released=False)
        assert repo_directory.correct_manager(world, ANN, ZED, HR) == "ok"
        world.sync()
        for cid in (waiting, fixed_waiting):  # published only after the correction: still the manager of that time
            admin.execute("UPDATE report SET released_at = now() WHERE cycle_id = %s", (cid,))
        for cid in (published, old_kind, waiting, fixed_waiting):
            assert not repo_report.is_manager_of(world, ZED, cid, ANN) and repo_report.is_manager_of(world, MIA, cid, ANN)
        assert repo_report.list_visible(world, ZED, False) == []
        mine = {p["email"]: p for p in repo_team.direct_reports(world, ZED)}
        assert set(mine) == {ANN} and mine[ANN]["cycle_id"] is None and mine[ANN]["payload"] is None
        # a cycle launched after the correction follows it
        cid = uuid.uuid4()
        admin.execute("INSERT INTO cycle (id, name, kind) VALUES (%s, 'TEST n', '360')", (cid,))
        admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, 'self', true)",
                      (cid, ANN, ANN))
        admin.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
        assert admin.execute("SELECT d.work_email FROM report_recipient x JOIN directory d USING (person_key) WHERE cycle_id = %s",
                             (cid,)).fetchall() == [(ZED,)]


@pg
def test_a_person_added_by_hand_cannot_sign_in_until_the_hr_system_has_them(world, admin):  # noqa: F811
    new = "new.person@firm.test"
    assert repo_directory.add_person(world, " New.Person@firm.test ", "New  Person", MIA, HR) == "ok"
    mine = row(world, new)
    assert (mine["display_name"], mine["manager"], mine["by_hand"], mine["access"]) == ("New Person", "Mia", True, "new")

    def enters():
        return repo_web.bind_identity(world, "tid", "oid-new", new)
    assert enters() is None and repo_web.identity_email(world, "tid", "oid-new") is None
    assert repo_web.get_scopes(world, new) == set()
    assert new not in {u["work_email"] for u in web_module.list_test_users(world)}  # nor in the test sign-in
    world.sync()  # the copy is replaced: the person stays, still without a way in
    assert row(world, new)["by_hand"] and enters() is None
    # the record arrives with the same address: one person, the source's name and manager, and now they can sign in
    key = world.execute("SELECT person_key AS k FROM directory WHERE work_email = %s", (new,)).fetchone()["k"]
    world.sync([*STAFF, record(new, "Newton Person", ZED)])
    joined = row(world, new)
    assert (joined["display_name"], joined["manager"], joined["by_hand"], joined["was_by_hand"]) == ("Newton Person", "Zed", False, True)
    assert world.execute("SELECT person_key AS k FROM directory WHERE work_email = %s", (new,)).fetchone()["k"] == key
    assert enters()["work_email"] == new


@pg
def test_what_adding_a_person_refuses_and_a_mistake_can_be_removed(world, admin):  # noqa: F811
    add = lambda email, manager="": repo_directory.add_person(world, email, "", manager, HR)  # noqa: E731
    assert [add(e) for e in ("", "no address", "a@b@firm.test", ANN.upper(), "x@elsewhere.test")] == [
        "address", "address", "address", "exists", "domain"]
    assert add("new@firm.test", "nobody@firm.test") == "manager"
    assert add("new@firm.test") == "ok" and row(world, "new@firm.test")["display_name"] == "new"
    assert add("new@firm.test") == "exists"
    cid = uuid.uuid4()
    admin.execute("INSERT INTO cycle (id, name, kind) VALUES (%s, 'TEST u', '360')", (cid,))
    admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role) VALUES (%s, %s, 'new@firm.test', 'peer')", (cid, ANN))
    assert repo_directory.remove_person(world, "new@firm.test", HR) == "used"
    admin.execute("DELETE FROM participant WHERE cycle_id = %s", (cid,))
    assert repo_directory.remove_person(world, ANN, HR) == "none"  # only people added by hand
    assert repo_directory.remove_person(world, "new@firm.test", HR) == "ok"
    world.sync()
    assert "new@firm.test" not in {p["work_email"] for p in repo_directory.people(world)}


@pg
def test_a_grant_for_a_person_added_by_hand_opens_no_door(world, dbname):  # noqa: F811
    assert repo_directory.add_person(world, "new@firm.test", "", "", HR) == "ok"

    class Source:
        def rows(self):
            return [{"email": "new@firm.test", "scope": "surveys_admin"}, {"email": HR, "scope": "surveys_admin"}]
    with web_conn(dbname, role="surveys_sync") as conn:
        sync_grants(Source(), conn)
    assert repo_web.bind_identity(world, "tid", "oid-x", "new@firm.test") is None


@pg
def test_people_who_left_keep_a_record_until_the_retention_period(world, admin, dbname):  # noqa: F811
    repo_directory.correct_manager(world, BOB, ZED, HR)
    world.sync([r for r in STAFF if r["EmailID"] != BOB])
    assert [p["work_email"] for p in repo_directory.left(world)] == [BOB]
    world.sync()  # back: no longer «left», and the correction is still there
    assert repo_directory.left(world) == [] and boss(world, BOB) == ZED
    world.sync([r for r in STAFF if r["EmailID"] != BOB])
    with web_conn(dbname, role="surveys_retention") as conn:
        now = datetime.now(timezone.utc)
        with conn.transaction():
            retention_purge.purge_class(conn, "directory", 365, mode="scheduled", now=now)
        assert repo_directory.left(world)
        with conn.transaction():
            retention_purge.purge_class(conn, "directory", 365, mode="scheduled", now=now + timedelta(days=366))
    assert repo_directory.left(world) == []
    assert admin.execute("SELECT count(*) FROM manager_correction").fetchone()[0] == 0


@pg
def test_a_running_cycle_never_shows_who_was_invited_and_has_not_come(world, admin):  # noqa: F811
    def states():
        return {p["work_email"]: p["access"] for p in repo_directory.people(world)}

    def never():
        return {m["work_email"] for m in repo_directory.mismatches(world) if m["reason"] == "never_signed_in"}
    with admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("UPDATE cycle SET status = 'released' WHERE status = 'launched'")  # of the tests before
    admin.execute("INSERT INTO directory_signin (work_email) VALUES (%s)", (MIA,))
    world.sync()
    cid = uuid.uuid4()
    admin.execute("INSERT INTO cycle (id, name, kind) VALUES (%s, 'TEST i', '360')", (cid,))
    for who in (BOB, MIA):
        admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, 'self', true)",
                      (cid, who, who))
    assert states()[MIA] == "joined" and states()[BOB] == "new" and BOB in never()  # a draft: nobody was asked yet
    with older_rules(admin):  # launched before 0190: every form goes out at the launch
        admin.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
    assert set(states().values()) == {"listed"} and never() == set()  # nobody's state, also not of who is not in the cycle
    admin.execute("INSERT INTO directory_signin (work_email) VALUES (%s)", (BOB,))  # BOB comes to answer
    world.sync()
    assert set(states().values()) == {"listed"} and never() == set()
    admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
    assert states()[BOB] == states()[MIA] == "listed" and states()[ZED] == "new"  # asked once: never said again
    assert BOB not in never() and ZED in never()


@pg
def test_the_page_and_its_rights(world, admin, dbname):  # noqa: F811
    admin.execute("INSERT INTO directory_grant (email, scope, person_key) SELECT %s, 'surveys_hr', person_key "
                  "FROM directory WHERE work_email = %s", (ZED, ZED))
    app = app_on(dbname)
    hr, viewer, plain = (signed(app, e) for e in (HR, ZED, ANN))
    base = "/app/admin/employees"
    assert plain.get(base).status_code == 403
    seen = viewer.get(base + f"?edit={BOB}").text  # an address names nobody
    assert "add-person" not in seen and "edit-manager" not in seen and "Змінити</a>" not in seen
    forms = (("/manager", {"person": BOB, "manager": ZED}), ("/manager/undo", {"person": BOB}),
             ("/add", {"email": "new@firm.test"}), ("/remove", {"person": "new@firm.test"}))
    for path, form in forms:  # the read-only role and everybody else, by a direct request
        assert post(viewer, base + path, **form).status_code == 403 and post(plain, base + path, **form).status_code == 403
        assert hr.post(base + path, data=form).status_code == 403  # no form token
    assert post(hr, base + "/manager", person=BOB, manager=ZED).status_code == 303
    page = post(hr, base + "/edit", person=BOB).text
    assert "виправлено вручну" in page and "/manager/undo" in page and 'id="add-person"' in page
    refused = post(hr, base + "/add", email="x@elsewhere.test", name="<b>X</b>")
    assert refused.status_code == 409 and "не робоча пошта" in refused.text and "<b>X</b>" not in refused.text
    assert post(hr, base + "/add", email="new@firm.test", name="New").status_code == 303
    assert "додано вручну" in hr.get(base).text
    assert post(hr, base + "/remove", person="new@firm.test").status_code == 303
    assert post(hr, base + "/manager/undo", person=BOB).status_code == 303 and boss(world, BOB) == MIA
    actions = admin.execute("SELECT action, actor FROM cycle_audit WHERE cycle_id IS NULL AND actor = %s", (HR,)).fetchall()
    assert len(actions) >= 4 and {a[0] for a in actions} == {"directory_change"}


@pg
def test_the_record_of_a_former_employee_is_not_joined_with_a_person_added_by_hand(world, admin):  # noqa: F811
    old, address = record(ZED, "Zed Former"), "zed.new@firm.test"
    world.sync([r for r in STAFF if r["EmailID"] != ZED])  # Zed left, HR adds "a new person" by hand
    assert repo_directory.add_person(world, address, "Zed New", MIA, HR) == "ok"
    hand = world.execute("SELECT person_key AS k FROM directory WHERE work_email = %s", (address,)).fetchone()["k"]
    back = [*[r for r in STAFF if r["EmailID"] != ZED], {**old, "EmailID": address}]
    listed = lambda: [r["work_email"] for r in world.execute(  # noqa: E731
        "SELECT work_email FROM directory_mismatch WHERE reason = 'hand_conflict'").fetchall()]
    for _ in range(2):  # it stays on the list until somebody looks
        world.sync(back)
        assert listed() == [address]
    now = world.execute("SELECT person_key AS k FROM directory WHERE work_email = %s", (address,)).fetchone()["k"]
    assert now != hand and world.execute("SELECT joined_at AS j FROM manual_person WHERE person_key = %s", (hand,)).fetchone()["j"] is None
    cid = uuid.uuid4()
    admin.execute("INSERT INTO cycle (id, name, kind) VALUES (%s, 'TEST f', '360')", (cid,))
    admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role) VALUES (%s, %s, %s, 'peer')", (cid, ANN, address))
    assert repo_directory.remove_person(world, address, HR) == "ok" and listed() == []
    world.sync(back)
    assert listed() == [] and world.execute("SELECT person_key AS k FROM directory WHERE work_email = %s", (address,)).fetchone()["k"] == now
