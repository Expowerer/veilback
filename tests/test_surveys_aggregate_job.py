"""aggregate_destroy without a DB: the refusal paths and the stdin/argv contract (J1, J2)."""
import contextlib
import io
import uuid

import pytest

from veilback.core.shamir import new_secret, split_secret
from veilback.jobs import aggregate_destroy as job


class _Conn:
    """Answers only the reads the job makes before it touches any data."""

    def __init__(self, user, status, flushed=True, reshuffled=True, aggregated=False):
        self.user, self.status, self.flushed, self.reshuffled = user, status, flushed, reshuffled
        self.aggregated = aggregated
        self.writes = []

    def transaction(self):
        return contextlib.nullcontext()

    def execute(self, sql, params=None):
        if "current_user" in sql:
            row = (self.user,)
        elif "cycle_flushed" in sql:
            row = (1,) if self.flushed else None
        elif "cycle_reshuffled" in sql:
            row = (1,) if self.reshuffled else None
        elif "published_counts" in sql:
            row = (1,) if self.aggregated else None
        else:
            row = (self.status,)
        return type("R", (), {"fetchone": lambda s: row})()


def _shares():
    return split_secret(new_secret())[:2]


# rule: J1
def test_j1_refuses_a_cycle_that_is_not_closed():
    for status in ("draft", "launched", "released"):
        with pytest.raises(job.AggregateError, match="not closed"):
            job.run(_Conn("surveys_aggregate", status), str(uuid.uuid4()), _shares(), k=3)


# rule: J1
def test_j1_refuses_any_role_but_surveys_aggregate():
    with pytest.raises(job.AggregateError, match="must run as surveys_aggregate"):
        job.run(_Conn("surveys_web", "closed"), str(uuid.uuid4()), _shares(), k=3)


# rule: J1
def test_j1_refuses_a_closed_cycle_without_the_g7_flush_marker():
    with pytest.raises(job.AggregateError, match="G7"):
        job.run(_Conn("surveys_aggregate", "closed", flushed=False), str(uuid.uuid4()), _shares(), k=3)


# rule: J1
def test_j1_refuses_a_cycle_that_is_not_reshuffled_u1a():
    with pytest.raises(job.AggregateError, match="U1a"):
        job.run(_Conn("surveys_aggregate", "closed", reshuffled=False), str(uuid.uuid4()), _shares(), k=3)


# rule: J1
def test_j1_refuses_an_already_aggregated_cycle_before_touching_anything():
    conn = _Conn("surveys_aggregate", "closed", aggregated=True)
    with pytest.raises(job.AggregateError, match="already aggregated"):
        job.run(conn, str(uuid.uuid4()), _shares(), k=3)


# rule: J2
def test_j2_shares_come_from_stdin_text_and_cli_has_no_share_argument(monkeypatch, capsys):
    shares = _shares()
    got = job.read_shares(io.StringIO("\n".join(s.encode() for s in shares) + "\n\n"))
    assert got == shares
    with pytest.raises(SystemExit):  # shares are never an argv option
        job.main(["--cycle", str(uuid.uuid4()), "--k", "3", "--share", shares[0].encode()])
    monkeypatch.delenv(job.ENV_DSN, raising=False)
    assert job.main(["--cycle", str(uuid.uuid4()), "--k", "3"]) == 2


# rule: J7
def test_j7_cutoff_is_more_than_max_2_or_5_percent():
    assert not job.too_many_rejected(10, 2) and job.too_many_rejected(10, 3)  # floor of 2 dominates
    assert not job.too_many_rejected(100, 5) and job.too_many_rejected(100, 6)  # 5 % dominates
    assert not job.too_many_rejected(0, 0)


# rule: J7
def test_j7_cutoff_exits_with_its_own_code_and_a_fixed_message(monkeypatch, capsys):
    def boom(*a, **k):
        raise job.SchemaCutoffError(job.SCHEMA_CUTOFF_MESSAGE)

    monkeypatch.setenv("SURVEYS_TEST_MODE", "1")  # the fake connection cannot answer current_database()
    monkeypatch.setenv(job.ENV_DSN, "unused")
    monkeypatch.setattr(job.psycopg, "connect", lambda dsn: contextlib.nullcontext())
    monkeypatch.setattr(job.protocol, "check_db", lambda conn: None)  # the fake connection has no protocol_config
    monkeypatch.setattr(job, "run", boom)
    monkeypatch.setattr(job.sys, "stdin", io.StringIO(""))
    assert job.main(["--cycle", str(uuid.uuid4()), "--k", "3"]) == job.EXIT_SCHEMA_CUTOFF == 4
    assert capsys.readouterr().err.strip() == job.SCHEMA_CUTOFF_MESSAGE


# rule: J6
def test_j6_conflict_exits_with_its_own_code_and_a_fixed_message(monkeypatch, capsys):
    def boom(*a, **k):
        raise job.ConflictError(job.CONFLICT_MESSAGE)

    monkeypatch.setenv("SURVEYS_TEST_MODE", "1")  # the fake connection cannot answer current_database()
    monkeypatch.setenv(job.ENV_DSN, "unused")
    monkeypatch.setattr(job.psycopg, "connect", lambda dsn: contextlib.nullcontext())
    monkeypatch.setattr(job.protocol, "check_db", lambda conn: None)  # the fake connection has no protocol_config
    monkeypatch.setattr(job, "run", boom)
    monkeypatch.setattr(job.sys, "stdin", io.StringIO(""))
    assert job.main(["--cycle", str(uuid.uuid4()), "--k", "3"]) == job.EXIT_CONFLICT == 3
    assert capsys.readouterr().err.strip() == "conflicting answers: possible tampering, nothing changed"


def test_the_job_refuses_to_run_when_the_database_namespace_differs(monkeypatch, capsys):  # rule: T2
    def mismatch(conn):
        raise job.protocol.ProtocolNamespaceError("differs")

    monkeypatch.setenv("SURVEYS_TEST_MODE", "1")  # the fake connection cannot answer current_database()
    monkeypatch.setenv(job.ENV_DSN, "unused")
    monkeypatch.setattr(job.psycopg, "connect", lambda dsn: contextlib.nullcontext())
    monkeypatch.setattr(job.protocol, "check_db", mismatch)
    monkeypatch.setattr(job, "run", lambda *a, **k: pytest.fail("ran with a mismatched namespace"))
    monkeypatch.setattr(job.sys, "stdin", io.StringIO(""))
    assert job.main(["--cycle", str(uuid.uuid4()), "--k", "3"]) == 1
    assert "ProtocolNamespaceError" in capsys.readouterr().err
