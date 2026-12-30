"""The weights and levels of the installation (migration 0130): who changes them, what a cycle keeps from its launch and
what never changes any more. Needs a scratch Postgres (VEILBACK_TEST_PG_ADMIN_URL)."""
import random

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

from older_cycle import older_rules
from test_surveys_testkeys import close, conns, db, dbname, draft  # noqa: F401  (fixtures)
from veilback.core import scoring
from veilback.jobs import aggregate_destroy as job
from veilback.web import repo_scores
from veilback.web.screens import system

PEOPLE = {"adm@x.test": {"surveys_admin", "surveys_scores"}, "hr@x.test": {"surveys_hr"}, "exec@x.test": {"surveys_exec"},
          "key@x.test": {"surveys_key_holder"}, "ann@x.test": set(), "run@x.test": {"surveys_admin"}}
GOOD = {"manager": "2", "peer": "1", "report": "0", "medium": "2,5", "high": "4.25"}


def client_for(web, who):
    class Repo:
        def get_scopes(self, conn, email):
            return PEOPLE[email]

        def sync_ages(self, conn):
            return {}

    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="s" * 32)
    system.register(app, Repo(), lambda: web, lambda: who, True)
    return TestClient(app, follow_redirects=False)


def stored(admin, cid):
    return admin.execute("SELECT score_rules FROM cycle WHERE id = %s", (cid,)).fetchone()[0]


@db
def test_only_the_admin_with_the_separate_right_changes_the_setting_and_a_bad_value_changes_nothing(conns):  # noqa: F811
    admin, web, _ = conns
    count = lambda: admin.execute("SELECT count(*) FROM score_rule").fetchone()[0]  # noqa: E731
    before = count()
    for who in ("hr@x.test", "exec@x.test", "key@x.test", "ann@x.test"):
        c = client_for(web, who)
        assert c.get("/app/admin/scoring").status_code == 403 and c.post("/app/system/scores", data=GOOD).status_code == 403
    runs = client_for(web, "run@x.test")  # runs cycles, without the separate right: reads, never writes
    assert runs.get("/app/admin/scoring").status_code == 200 and runs.post("/app/system/scores", data=GOOD).status_code == 403
    c = client_for(web, "adm@x.test")
    for bad in ({"manager": "11"}, {"manager": "-1"}, {"manager": "1.5"}, {"manager": ""}, {"manager": "0", "peer": "0"},
                {"medium": "4.25"}, {"medium": "1"}, {"high": "5.01"}, {"high": "nan"}, {"medium": "3.001"}, {"high": ""}):
        got = c.post("/app/system/scores", data={**GOOD, **bad})
        assert got.status_code == 400 and 'id="scores-error"' in got.text, bad
    assert count() == before and 'value="1.5"' in c.post("/app/system/scores", data={**GOOD, "manager": "1.5"}).text
    assert c.post("/app/system/scores", data=GOOD).headers["location"] == "/app/admin/scoring?scores=saved#scores"
    assert repo_scores.latest(web)["rules"] == scoring.Rules(2, 1, 0, 2.5, 4.25)
    page = c.get("/app/admin/scoring?scores=saved").text
    assert 'id="scores-saved"' in page and "adm@x.test" in page and 'value="4.25"' in page
    assert c.post("/app/system/scores", data=GOOD).headers["location"].endswith("scores=same#scores") and count() == before + 1


@db
def test_a_launch_keeps_the_values_of_that_moment_for_good(conns):  # noqa: F811
    admin, web, _ = conns
    repo_scores.save(web, scoring.Rules(3, 2, 1), "adm@x.test")
    cid, waiting = draft(admin), draft(admin)
    assert stored(admin, cid) is None and repo_scores.for_launch(web, cid) == scoring.Rules(3, 2, 1)
    with older_rules(admin):
        web.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
    repo_scores.save(web, scoring.Rules(1, 1, 1), "adm@x.test")
    assert scoring.rules_of(stored(admin, cid)) == repo_scores.for_launch(web, cid) == scoring.Rules(3, 2, 1)
    assert repo_scores.for_launch(web, waiting) == scoring.Rules()
    admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
    assert scoring.rules_of(stored(admin, cid)) == scoring.Rules(3, 2, 1)
    for conn in (web, admin):  # not even past the application
        for target in (cid, waiting):
            with pytest.raises(psycopg.errors.RaiseException):
                conn.execute("UPDATE cycle SET score_rules = '{\"formula\": 2}' WHERE id = %s", (target,))
    with pytest.raises(psycopg.errors.RaiseException):
        web.execute("INSERT INTO cycle (name, score_rules) VALUES ('TEST own', '{}')")


@db
def test_the_database_keeps_the_history_and_the_limits(conns):  # noqa: F811
    _, web, agg = conns
    for sql in ("UPDATE score_rule SET weight_peer = 5", "DELETE FROM score_rule"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            web.execute(sql)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        agg.execute("SELECT * FROM score_rule")
    insert = ("INSERT INTO score_rule (weight_manager, weight_peer, weight_report, level_medium, level_high, set_by) "
              "VALUES (%s, %s, %s, %s, %s, 'x')")
    for bad in ((0, 0, 0, 3, 4), (11, 1, 1, 3, 4), (1, 1, -1, 3, 4), (1, 1, 1, 4, 4), (1, 1, 1, 1, 4), (1, 1, 1, 3, 6)):
        with pytest.raises(psycopg.errors.CheckViolation):
            web.execute(insert, bad)


@db
@pytest.mark.parametrize("older", [False, True])
def test_the_opening_uses_what_the_cycle_stored(conns, monkeypatch, older):  # noqa: F811
    """The job reads the rules and the competencies as its own database role and gives them to the report build. A cycle
    launched before the migration has none and keeps the older formula."""
    admin, web, agg = conns
    repo_scores.save(web, scoring.Rules(2, 1, 1), "adm@x.test")
    cid = draft(admin)
    admin.execute("UPDATE cycle_question SET competency = 'Work' WHERE cycle_id = %s", (cid,))
    admin.execute("INSERT INTO cycle_key (cycle_id, hpke_public_key, hpke_fingerprint) VALUES (%s, %s, 'fp')", (cid, b"k" * 32))
    with older_rules(admin):  # launched before 0190: formula 2
        close(admin, cid)
    if older:
        with admin.transaction():
            admin.execute("SET LOCAL session_replication_role = replica")
            admin.execute("UPDATE cycle SET score_rules = NULL WHERE id = %s", (cid,))
    seen = {}

    class Stop(Exception):
        pass

    def fake_build(*a, **kw):
        seen.update(kw)
        raise Stop

    monkeypatch.setattr(job, "reconstruct_secret", lambda shares: b"s")
    monkeypatch.setattr(job, "public_key_fingerprint", lambda secret: "fp")
    monkeypatch.setattr(job.report_seal, "job_public_key", lambda conn: b"p")
    monkeypatch.setattr(job, "build_reports", fake_build)
    with pytest.raises(Stop):
        job.run(agg, str(cid), [], k=3, rng=random.Random(1))
    assert seen["rules"] == (None if older else scoring.Rules(2, 1, 1)) and seen["competencies"] == {"q1": "Work"}


@db
def test_a_pulse_wave_gets_no_score_rules(conns):  # noqa: F811
    admin, _, _ = conns
    with admin.transaction():
        cid = admin.execute("INSERT INTO cycle (name, kind) VALUES ('TEST wave', 'pulse') RETURNING id").fetchone()[0]
        admin.execute("ALTER TABLE cycle DISABLE TRIGGER USER")
        admin.execute("ALTER TABLE cycle ENABLE TRIGGER cycle_score_rules")
        admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
        assert stored(admin, cid) is None
        raise psycopg.Rollback
