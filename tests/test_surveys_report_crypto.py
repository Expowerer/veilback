"""Finished reports are encrypted in the database (0095) and every opening of someone else's report is audited (0096)."""
import json
import os
import re
import shutil
import uuid
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest

from conftest import REAL_RECORD, REAL_VERIFIED_BY_WEB
from older_cycle import one_step
from older_cycle import older_rules
from sealed import sealed
from veilback.core import report_crypto as rc
from veilback.core.report_crypto import ReportKeyError
from veilback.jobs import aggregate_destroy as job
from veilback.jobs import apply_migrations
from veilback.web import repo_calibrate, repo_report, report_seal
from veilback.web.web import check_report_key
from test_surveys_cycle_manage import answers, conns, cycle, dbname  # noqa: F401 (fixtures)

PG = os.environ.get("VEILBACK_TEST_PG_DSN")
needs_db = pytest.mark.skipif(not PG, reason="VEILBACK_TEST_PG_DSN not set")
SECRET = "СЕКРЕТНИЙ-КОМЕНТАР"


def test_a_value_opens_only_with_its_key_cycle_person_and_field():
    key, cid = rc.new_data_key(), str(uuid.uuid4())
    env = rc.seal(key, cid, "ann@x.test", rc.PAYLOAD, SECRET)
    assert SECRET not in json.dumps(env, ensure_ascii=False)
    assert rc.open_sealed(key, cid, "ann@x.test", rc.PAYLOAD, env) == SECRET
    for wrong in ((rc.new_data_key(), cid, "ann@x.test", rc.PAYLOAD, env),
                  (key, str(uuid.uuid4()), "ann@x.test", rc.PAYLOAD, env),
                  (key, cid, "bob@x.test", rc.PAYLOAD, env),
                  (key, cid, "ann@x.test", rc.REASON, env),
                  (key, cid, "ann@x.test", rc.PAYLOAD, {"total": 4}),  # plain text is never shown
                  (key, cid, "ann@x.test", rc.PAYLOAD, SECRET)):
        with pytest.raises(ReportKeyError) as err:
            rc.open_sealed(*wrong)
        assert SECRET not in str(err.value)
    sizes = {len(rc.seal(key, cid, "p", rc.POTENTIAL, v)["ct"]) for v in ("low", "mid", "high")}
    assert len(sizes) == 1  # the length does not tell the potential


def test_a_data_key_opens_only_with_the_private_half_and_for_its_cycle():
    private, public = (rc.parse_private(k, "k") for k in rc.new_key_pair())
    other = rc.parse_private(rc.new_key_pair()[0], "k")
    data_key = rc.new_data_key()
    wrapped = rc.wrap_data_key(public, "c1", data_key)
    assert rc.unwrap_data_key(private, "c1", wrapped) == data_key
    for bad in ((other, "c1"), (private, "c2")):
        with pytest.raises(ReportKeyError):
            rc.unwrap_data_key(*bad, wrapped)


@pytest.mark.parametrize("value", [None, "", "not base64!", "c2hvcnQ="])
def test_start_refuses_a_missing_or_malformed_key_in_real_mode(value):
    env = {} if value is None else {report_seal.ENV_PRIVATE: value}
    settings = SimpleNamespace(test_mode=False, dev_test_launch=False, database_url="x")

    def no_database(url):
        raise AssertionError("must refuse before connecting")

    with pytest.raises(ReportKeyError, match=report_seal.ENV_PRIVATE):
        check_report_key(settings, env, connect=no_database)


def test_every_reader_of_stored_report_values_goes_through_the_seal():
    """A new SQL read of an encrypted column must open it (or be added here as one that never returns it)."""
    root = Path(report_seal.__file__).resolve().parents[1]
    reads = re.compile(r"(SELECT|select)[^;]*?\b(r\.|x\.|p\.)?(payload|calibrated|calibration_reason|potential)\b"
                       r"[^;]*?\bFROM (report|report_version|report_potential)\b", re.S)
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if reads.search(text) and "pulse" not in path.name:
            assert "report_seal" in text, path.name


def _closed_cycle(admin):
    cid, _ = cycle(admin, "closed", flushed=True)
    admin.execute("INSERT INTO cycle_reshuffled (cycle_id) VALUES (%s)", (cid,))
    return cid


@pytest.mark.parametrize("broken", ["no key", "key the web app never started with"])
def test_the_job_refuses_before_anything_is_destroyed(conns, monkeypatch, broken):  # noqa: F811
    admin, _, agg = conns
    cid = _closed_cycle(admin)
    monkeypatch.setattr(report_seal, "verified_by_web", REAL_VERIFIED_BY_WEB)
    if broken == "no key":
        monkeypatch.delenv(report_seal.ENV_PUBLIC)
    with pytest.raises(job.AggregateError, match=report_seal.ENV_PUBLIC):
        job.run(agg, str(cid), [], k=3)
    assert answers(admin, cid) == 2
    assert admin.execute("SELECT count(*) FROM report").fetchone()[0] == 0


def test_the_job_accepts_only_the_key_the_web_app_last_started_with(conns, monkeypatch):  # noqa: F811
    admin, web, agg = conns
    monkeypatch.setattr(report_seal, "verified_by_web", REAL_VERIFIED_BY_WEB)
    report_seal.register_web_key(web)
    assert report_seal.job_public_key(agg) == rc.public_of(report_seal.private_key())
    report_seal.register_web_key(web, {report_seal.ENV_PRIVATE: rc.new_key_pair()[0]})  # the web key changed
    with pytest.raises(ReportKeyError):
        report_seal.job_public_key(agg)


def _released(admin, reviewee="ann@x.test"):
    cid, _ = cycle(admin, "closed", flushed=True)
    one_step(admin, cid)
    payload = {"total": {}, "questions": [], "comment": SECRET}
    admin.execute("INSERT INTO report (cycle_id, reviewee, payload) VALUES (%s, %s, %s)",
                  (cid, reviewee, sealed(admin, cid, reviewee, payload)))
    return cid


def _stored(admin):
    return " ".join(str(v) for row in admin.execute(
        "SELECT payload::text, calibrated::text, calibration_reason::text FROM report") for v in row)


def test_the_database_holds_no_plain_text_and_a_wrong_key_shows_nothing(conns, monkeypatch):  # noqa: F811
    from psycopg.rows import dict_row
    admin, web, _ = conns
    cid = _released(admin)
    web.row_factory = dict_row
    assert repo_calibrate.save_calibration(web, cid, "hr@x.test", [("ann@x.test", 3.5, SECRET)]) == 1
    assert repo_calibrate.save_calibration(web, cid, "hr@x.test", [("ann@x.test", 3.5, SECRET)]) == 0  # unchanged
    with pytest.raises(ValueError):
        repo_calibrate.save_calibration(web, cid, "hr@x.test", [("ann@x.test", 9, "r")])
    assert SECRET not in _stored(admin) and "3.5" not in _stored(admin)
    state = repo_calibrate.list_state(web, cid)["ann@x.test"]
    assert str(state["calibrated"]) == "3.5" and state["calibration_reason"] == SECRET
    assert state["payload"]["comment"] == SECRET

    admin.execute("UPDATE report SET released_at = now()")
    assert repo_report.get_report(web, cid, "ann@x.test")["payload"]["comment"] == SECRET
    for key in (rc.new_key_pair()[0], ""):
        monkeypatch.setenv(report_seal.ENV_PRIVATE, key)
        with pytest.raises(ReportKeyError):
            repo_report.get_report(web, cid, "ann@x.test")
    with pytest.raises(ReportKeyError):  # and the web app does not start with another key
        report_seal.register_web_key(web, {report_seal.ENV_PRIVATE: rc.new_key_pair()[0]})


def test_the_database_refuses_plain_text(conns):  # noqa: F811
    admin, _, _ = conns
    cid = _released(admin)
    for sql in ("INSERT INTO report (cycle_id, reviewee, payload) VALUES (%s, 'b@x.test', '{\"total\": 4}')",
                "INSERT INTO report (cycle_id, reviewee, payload) VALUES (%s, 'b@x.test', '{}')",
                "INSERT INTO report_version (cycle_id, reviewee, version, payload, released_at) "
                "VALUES (%s, 'ann@x.test', 1, '{\"v\": 1, \"n\": \"x\", \"ct\": \"plain\"}', now())",
                "UPDATE report SET calibrated = '3.5', calibration_reason = '\"why\"' WHERE cycle_id = %s"):
        with pytest.raises(psycopg.errors.CheckViolation):
            admin.execute(sql, (cid,))


def test_an_opening_of_someone_elses_report_is_one_audit_row(conns):  # noqa: F811
    with older_rules(conns[0]):  # what a cycle launched before 0190 does
        admin, web, _ = conns
        cid = _released(admin)
        for who, key in (("ann@x.test", "k-ann"), ("mgr@x.test", "k-mgr")):
            admin.execute("INSERT INTO directory (person_key, work_email, display_name) VALUES (%s, %s, %s)",
                          (key, who, who))
        admin.execute("UPDATE report SET reviewee_person = 'k-ann'")
        plain = SimpleNamespace(session={})

        def opened_by(who, request=plain, via="page"):
            REAL_RECORD(web, request, who, cid, ["ANN@x.test"], via)

        def rows():
            return admin.execute("SELECT actor, detail FROM cycle_audit WHERE action = 'report_view' AND cycle_id = %s ORDER BY id",
                                 (cid,)).fetchall()

        opened_by("ann@x.test")  # the person's own report
        assert rows() == []
        opened_by("Mgr@x.test")
        opened_by("mgr@x.test")  # a reload
        ref = admin.execute("SELECT audit_ref FROM report WHERE cycle_id = %s", (cid,)).fetchone()[0]
        assert rows() == [("mgr@x.test", f"report 360 page; report {ref}")]
        opened_by("mgr@x.test", via="team list")  # another screen
        opened_by("hr@x.test")  # another person
        assert len(rows()) == 3
        admin.execute("UPDATE cycle_audit SET at = now() - interval '11 minutes' WHERE action = 'report_view'")
        opened_by("mgr@x.test")
        assert len(rows()) == 4
        opened_by("x@x.test", SimpleNamespace(session={"view_as": "ann@x.test", "email": "adm@x.test"}))
        assert rows()[-1][0] == "adm@x.test"  # view-as: the real person
        assert not any("ann@" in detail and "view-as" not in detail for _, detail in rows())


@needs_db
def test_0095_deletes_test_reports_but_refuses_when_a_real_cycle_has_one(monkeypatch, tmp_path):
    from psycopg.conninfo import make_conninfo
    name = "vb_enc_" + uuid.uuid4().hex[:8]
    with psycopg.connect(PG, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    try:
        dsn = make_conninfo(PG, dbname=name)
        monkeypatch.setenv("SURVEYS_OWNER_DATABASE_URL", dsn)
        monkeypatch.setenv("SURVEYS_EXPECTED_DB", name)
        monkeypatch.delenv("SURVEYS_OWNER_ROLE", raising=False)
        monkeypatch.setattr("sys.argv", ["apply_migrations"])
        full = apply_migrations.MIGRATIONS
        for f in full.iterdir():
            if f.name.endswith(".sql") and f.name < "0095":
                shutil.copy(str(f), tmp_path / f.name)
        monkeypatch.setattr(apply_migrations, "MIGRATIONS", tmp_path)
        assert apply_migrations.main() == 0
        monkeypatch.setattr(apply_migrations, "MIGRATIONS", full)
        with psycopg.connect(dsn, autocommit=True) as db:
            cid = db.execute("INSERT INTO cycle (name, status) VALUES ('c', 'closed') RETURNING id").fetchone()[0]
            db.execute("INSERT INTO report (cycle_id, reviewee, payload) VALUES (%s, 'a@x.test', '{}')", (cid,))
            db.execute("SET session_replication_role = replica")
            db.execute("UPDATE cycle SET real_run = true")
            db.execute("SET session_replication_role = origin")
            with pytest.raises(psycopg.errors.RaiseException, match="real cycle"):
                apply_migrations.main()
            assert db.execute("SELECT count(*) FROM report").fetchone()[0] == 1
            db.execute("SET session_replication_role = replica")
            db.execute("UPDATE cycle SET real_run = false")
            db.execute("SET session_replication_role = origin")
            assert apply_migrations.main() == 0
            assert db.execute("SELECT count(*) FROM report").fetchone()[0] == 0
    finally:
        with psycopg.connect(PG, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')
