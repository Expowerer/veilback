"""The SQL that picks the earlier report to compare with (repo_report.earlier_report), as surveys_web on a real Postgres
(VEILBACK_TEST_PG_ADMIN_URL)."""
from veilback.web import repo_report
from sealed import sealed
from test_surveys_testkeys import conns, db, dbname  # noqa: F401  (fixtures)


def test_only_an_earlier_report_of_the_same_person_that_the_viewer_may_open(conns):
    admin, web, _ = conns
    for who in ("ann", "bob", "boss", "new"):
        admin.execute("INSERT INTO directory (person_key, work_email, display_name) VALUES (%s, %s, %s)",
                      (who, who + "@x.test", who))
    ids = {}
    with admin.transaction():  # past the launch and release guards: only the rows matter here
        admin.execute("SET LOCAL session_replication_role = replica")
        for name, month, manager, real in (("old", 1, "boss", False), ("mid", 2, "boss", False),
                                           ("now", 3, "new", False), ("real", 2, "new", True),
                                           ("later", 4, "new", False)):
            ids[name] = admin.execute(
                "INSERT INTO cycle (name, status, launched_at, real_run) VALUES (%s, 'released', "
                "make_date(2026, %s, 1), %s) RETURNING id", (name, month, real)).fetchone()[0]
            admin.execute("INSERT INTO report (cycle_id, reviewee, reviewee_person, access_manager_person, payload, "
                          "released_at) VALUES (%s, 'ann@x.test', 'ann', %s, %s, now())",
                          (ids[name], manager, sealed(admin, ids[name], "ann@x.test", {})))

    def pick(email, is_hr=False, cycle="now"):
        row = repo_report.earlier_report(web, ids[cycle], "ann@x.test", email, is_hr)
        return row and row["cycle_name"]

    assert pick("ann@x.test") == "mid" and pick("hr@x.test", True) == "mid"
    assert pick("boss@x.test") == "mid"  # the manager of the earlier reports
    assert pick("new@x.test") is None and pick("bob@x.test") is None  # manager of this one only: sees no old figure
    assert pick("ann@x.test", cycle="old") is None
