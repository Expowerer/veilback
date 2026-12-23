import os

import pytest

from veilback.core import report_crypto
from veilback.web import launch_jobs, report_seal, repo_viewlog

# 0095: a throwaway report key pair for this run only (generated here, stored nowhere)
os.environ[report_seal.ENV_PRIVATE], os.environ[report_seal.ENV_PUBLIC] = report_crypto.new_key_pair()
REAL_RECORD = repo_viewlog.record
REAL_VERIFIED_BY_WEB = report_seal.verified_by_web


@pytest.fixture(autouse=True)
def _report_key_proven(monkeypatch):
    """The aggregate job wants the web app's proof that it holds the key; most tests start no web app. The proof itself
    is tested in test_surveys_report_crypto.py with the real function."""
    monkeypatch.setattr(report_seal, "verified_by_web", lambda conn, kid: True)


@pytest.fixture(autouse=True)
def _neutral_adapters(monkeypatch):
    """The package tests run against the neutral default adapters, whatever the host environment sets."""
    monkeypatch.delenv("SURVEYS_ADAPTERS_MODULE", raising=False)


@pytest.fixture(autouse=True)
def _no_view_log_without_a_database(monkeypatch):
    """The unit tests of the screens use fake repositories and no connection (`conn` is None): nothing to write to."""
    monkeypatch.setattr(repo_viewlog, "record", lambda conn, *a: None if conn is None else REAL_RECORD(conn, *a))


@pytest.fixture(autouse=True)
def _launch_answers_when_it_is_done(monkeypatch):
    """Making the keys takes a random time, on a busy machine more than the 10 s after which a launch goes on in the
    background: a test that posts the launch needs its end. The background mode has its own tests, which set the limit."""
    monkeypatch.setattr(launch_jobs, "WAIT_SECONDS", 60.0)
