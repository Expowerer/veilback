"""aggregate_destroy without a DB: the refusal paths and the stdin/argv contract (J1, J2)."""
import contextlib
import io
import uuid

import pytest

from veilback.core.run_mode import RunModeError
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


class _CycleRow:
    """A connection that answers the one query of `real_data_for` (real_run)."""

    def __init__(self, real_run):
        self.real_run = real_run

    def execute(self, sql, params=None):
        return type("R", (), {"fetchone": lambda s: (self.real_run,)})()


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
    monkeypatch.setattr(job.psycopg, "connect", lambda dsn: contextlib.nullcontext(_CycleRow(False)))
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
    monkeypatch.setattr(job.psycopg, "connect", lambda dsn: contextlib.nullcontext(_CycleRow(False)))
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



class _Result:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows

    def __iter__(self):
        return iter(self.rows)


class _FreeTextConn(_Conn):
    """A closed, flushed, reshuffled cycle whose free_text setting is `free_text`; the test stops at the report build."""

    def __init__(self, free_text):
        super().__init__("surveys_aggregate", "closed")
        self.free_text = free_text

    def execute(self, sql, params=None):
        for marker, rows in (("SELECT free_text", [(self.free_text,)]), ("SELECT score_rules", [(None,)]),
                             ("SELECT owner_rules", [(False,)]), ("hpke_fingerprint", [("fp",)]),
                             ("FROM cycle_question", [("q1", ["self", "peer"], True, None)]), ("FROM assigned_", []),
                             ("SELECT rule_on", [(False,)])):  # every rule switch off
            if marker in sql:
                return _Result(rows)
        return super().execute(sql, params)


class _StopBuild(Exception):
    pass


@pytest.mark.parametrize("free_text", [False, True])
def test_the_cycle_free_text_setting_reaches_the_report_build(monkeypatch, free_text):
    seen = {}

    def fake_build(*args, **kwargs):
        seen.update(kwargs)
        raise _StopBuild

    monkeypatch.setattr(job, "reconstruct_secret", lambda shares: b"s")
    monkeypatch.setattr(job, "public_key_fingerprint", lambda secret: "fp")
    monkeypatch.setattr(job.db_guard, "take_transition_lock", lambda conn: None)
    monkeypatch.setattr(job, "reissue_counts", lambda conn, cycle_id: {})
    monkeypatch.setattr(job, "late_counts", lambda conn, cycle_id: {})
    monkeypatch.setattr(job, "outside_counts", lambda conn, cycle_id: {})
    monkeypatch.setattr(job, "build_reports", fake_build)
    with pytest.raises(_StopBuild):
        job.run(_FreeTextConn(free_text), str(uuid.uuid4()), _shares(), k=3)
    assert seen["free_text"] is free_text
    assert seen["questions"] == ["q1"] and seen["question_roles"] == {"q1": ("self", "peer")}


def test_real_data_follows_the_one_run_mode():
    cycle = str(uuid.uuid4())
    assert job.real_data_for(None, cycle, {}) is True
    for env in ({"SURVEYS_RUN_MODE": "test"}, {"SURVEYS_TEST_MODE": "1"}):  # the second is the legacy alias
        assert job.real_data_for(_CycleRow(False), cycle, env) is False
        assert job.real_data_for(_CycleRow(True), cycle, env) is True  # a real cycle stays real data in a test job
    with pytest.raises(RunModeError):
        job.real_data_for(None, cycle, {"SURVEYS_RUN_MODE": "bogus"})


def test_signer_key_size_follows_the_run_mode_and_the_env_override():
    from veilback.web.screens.launch import signer_key_bits
    assert signer_key_bits("real", {}) == signer_key_bits("test", {}) == signer_key_bits("dev", {}) == 2048
    assert signer_key_bits("real", {"SURVEYS_SIGNER_KEY_BITS": "4096"}) == 4096  # a deployment may ask for more
    assert signer_key_bits("real", {"SURVEYS_SIGNER_KEY_BITS": "3072"}) == 3072
    for bad in ("abc", "1024", "3000", "16384"):
        with pytest.raises(RuntimeError):
            signer_key_bits("real", {"SURVEYS_SIGNER_KEY_BITS": bad})
