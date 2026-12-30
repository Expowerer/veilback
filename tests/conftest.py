import os
import re

import psycopg
import pytest
from starlette.testclient import TestClient

import report_addresses
from veilback.core import report_crypto, schema_check
from veilback.jobs import apply_migrations
from veilback.web import cycle_access, launch_jobs, repo_act_as, repo_report, report_seal, repo_scores, repo_viewlog

# 0095: a throwaway report key pair for this run only (generated here, stored nowhere)
os.environ[report_seal.ENV_PRIVATE], os.environ[report_seal.ENV_PUBLIC] = report_crypto.new_key_pair()
REAL_RECORD = repo_viewlog.record
REAL_ACTED_NOTE = repo_act_as.note
REAL_SCORE_RULES = repo_scores.for_launch
REAL_VERIFIED_BY_WEB = report_seal.verified_by_web
REAL_ADMINISTERS, REAL_ADMINISTERED = cycle_access.administers, cycle_access.administered
REAL_WITHOUT_ADMINISTRATOR = cycle_access.without_administrator
REAL_TRIAL_OWNERS = cycle_access.trial_owners
REAL_CREATOR = cycle_access.creator_key
REAL_REPORT_BY_KEY = repo_report.by_key
REAL_SCHEMA_CHECK = schema_check.check


def pytest_configure(config):
    """Roles belong to the whole server, and the migrations make them with «if not there, create»: parallel workers that
    meet a new server at once collide on that. Make them once, before the workers start."""
    url = os.environ.get("VEILBACK_TEST_PG_ADMIN_URL") or os.environ.get("VEILBACK_TEST_PG_DSN")
    if not url or hasattr(config, "workerinput"):
        return
    made = {name for f in apply_migrations.MIGRATIONS.iterdir() if f.name.endswith(".sql")
            for name in re.findall(r"^\s*CREATE ROLE (\w+) NOLOGIN;", f.read_text(encoding="utf-8"), re.M)}
    with psycopg.connect(url, autocommit=True) as server:
        for name in sorted(made):
            if not server.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (name,)).fetchone():
                server.execute(f"CREATE ROLE {name} NOLOGIN")


@pytest.fixture(autouse=True)
def _report_key_proven(monkeypatch):
    """The aggregate job wants the web app's proof that it holds the key; most tests start no web app. The proof itself
    is tested in test_surveys_report_crypto.py with the real function."""
    monkeypatch.setattr(report_seal, "verified_by_web", lambda conn, kid: True)


@pytest.fixture(autouse=True)
def _no_schema_check_without_a_database(monkeypatch):
    """The job tests with a fake connection have no schema to compare."""
    monkeypatch.setattr(schema_check, "check",
                        lambda conn: REAL_SCHEMA_CHECK(conn) if isinstance(conn, psycopg.Connection) else None)


@pytest.fixture(autouse=True)
def _neutral_adapters(monkeypatch):
    """The package tests run against the neutral default adapters, whatever the host environment sets."""
    monkeypatch.delenv("SURVEYS_ADAPTERS_MODULE", raising=False)


@pytest.fixture(autouse=True)
def _no_view_log_without_a_database(monkeypatch):
    """The unit tests of the screens use fake repositories and no connection (`conn` is None): nothing to write to."""
    monkeypatch.setattr(repo_viewlog, "record", lambda conn, *a: None if conn is None else REAL_RECORD(conn, *a))


@pytest.fixture(autouse=True)
def _no_acted_note_without_a_database(monkeypatch):
    """The same for the mark of a cycle filled in while acting as somebody else (0216)."""
    monkeypatch.setattr(repo_act_as, "note", lambda conn, *a: REAL_ACTED_NOTE(conn, *a) if isinstance(conn, psycopg.Connection) else None)


@pytest.fixture(autouse=True)
def _a_report_is_named_by_its_person(monkeypatch):
    """0250: see report_addresses.py. With a fake connection the last part of the address is the person itself."""
    report_addresses.install(monkeypatch, TestClient)
    monkeypatch.setattr(repo_report, "by_key", lambda conn, cid, key: REAL_REPORT_BY_KEY(conn, cid, key)
                        if isinstance(conn, psycopg.Connection) else key)


@pytest.fixture(autouse=True)
def _no_score_rules_without_a_database(monkeypatch):
    """The same for the launch page: with a fake connection it has no weights to show."""
    monkeypatch.setattr(repo_scores, "for_launch", lambda conn, *a: None if conn is None else REAL_SCORE_RULES(conn, *a))


class _Every:
    """Every cycle: what the screen tests with fake repositories expect of their one administrator."""
    def __contains__(self, _):
        return True


@pytest.fixture(autouse=True)
def _a_creator_without_a_database(monkeypatch):
    """The same for the creator of a new cycle (0207): with no connection the administrator is somebody of the
    directory."""
    monkeypatch.setattr(cycle_access, "creator_key", lambda conn, *a: "k" if conn is None else REAL_CREATOR(conn, *a))


@pytest.fixture(autouse=True)
def _no_cycle_administrators_without_a_database(monkeypatch):
    """The same for 0207: with no connection every cycle is the administrator's own. The rule itself is tested on the
    database in test_surveys_cycle_administrators.py."""
    monkeypatch.setattr(cycle_access, "administers", lambda conn, *a: True if conn is None else REAL_ADMINISTERS(conn, *a))
    monkeypatch.setattr(cycle_access, "administered", lambda conn, *a: _Every() if conn is None else REAL_ADMINISTERED(conn, *a))
    monkeypatch.setattr(cycle_access, "without_administrator",
                        lambda conn: [] if conn is None else REAL_WITHOUT_ADMINISTRATOR(conn))
    monkeypatch.setattr(cycle_access, "trial_owners",  # 0231: only a real database holds a trial
                        lambda conn, *a: REAL_TRIAL_OWNERS(conn, *a) if isinstance(conn, psycopg.Connection) else [])


@pytest.fixture(autouse=True)
def _launch_answers_when_it_is_done(monkeypatch):
    """Making the keys takes a random time, on a busy machine more than the 10 s after which a launch goes on in the
    background: a test that posts the launch needs its end. The background mode has its own tests, which set the limit."""
    monkeypatch.setattr(launch_jobs, "WAIT_SECONDS", 60.0)
