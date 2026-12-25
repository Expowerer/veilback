"""A real 360 run, core slice: who may launch and act (mode x setting), the deployment setting, and the database checks of
migration 0059. The database tests need VEILBACK_TEST_PG_ADMIN_URL (as in test_surveys_testkeys.py)."""
import dataclasses
import hashlib
import importlib.machinery
import sys
import types
import uuid

import psycopg
import pytest

from older_cycle import no_access_rule
from veilback.core import cycle_kind, run_mode
from veilback.web import repo_calibrate, repo_cycles, web as web_app
from veilback.web.screens import system
from veilback.web.settings import load_settings
from test_surveys_testkeys import close, conns, db, dbname  # noqa: F401  (fixtures)
from test_surveys_web_shell import SETTINGS, FakeMsal, FakeRepo


# --- the two predicates
def cyc(name="Q3 360", real_run=False, kind="360", test_keys=False):
    return {"name": name, "real_run": real_run, "kind": kind, "test_keys": test_keys}


@pytest.mark.parametrize("mode,setting,cycle,refusal", [
    ("real", True, cyc(), None),
    ("real", True, cyc("TEST x"), None),  # a name decides nothing in real mode
    ("real", True, cyc(kind="pulse"), cycle_kind.REAL_360_ONLY),
    ("real", True, cyc(test_keys=True), cycle_kind.REAL_360_ONLY),
    ("real", False, cyc(), cycle_kind.REAL_CYCLES_OFF),
    ("real", False, cyc("TEST x"), cycle_kind.REAL_CYCLES_OFF),
    ("test", False, cyc("TEST x"), None),
    ("test", False, cyc(), cycle_kind.TEST_ONLY),
    ("test", True, cyc(), cycle_kind.TEST_ONLY),  # the setting never widens test / dev
    ("test", False, cyc("TEST x", real_run=True), cycle_kind.REAL_CYCLE_HERE),
    ("dev", False, cyc(), None),
    ("dev", True, cyc(real_run=True), cycle_kind.REAL_CYCLE_HERE),
])
def test_launch_admission(mode, setting, cycle, refusal):
    assert cycle_kind.launch_refusal(cycle, mode, setting) == refusal


@pytest.mark.parametrize("mode,cycle,refusal", [
    ("real", cyc(real_run=True), None),
    ("real", cyc("TEST x"), cycle_kind.NOT_A_REAL_CYCLE),
    ("test", cyc("TEST x"), None),
    ("test", cyc(), cycle_kind.TEST_ONLY),
    ("test", cyc("TEST x", real_run=True), cycle_kind.REAL_CYCLE_HERE),
    ("dev", cyc(), None),
    ("dev", cyc(real_run=True), cycle_kind.REAL_CYCLE_HERE),
])
def test_later_step_admission(mode, cycle, refusal):
    assert cycle_kind.step_refusal(cycle, mode) == refusal


def test_a_row_without_the_flag_or_an_unknown_mode_is_an_error_not_an_admission():
    with pytest.raises(KeyError):
        cycle_kind.step_refusal({"name": "TEST x"}, "test")
    for fn in (cycle_kind.step_refusal, cycle_kind.launch_refusal):
        with pytest.raises(ValueError):
            fn(cyc("TEST x"), "prod")


# --- the deployment setting
REAL = {"SURVEYS_WEB_DATABASE_URL": "postgresql://w@h/surveys", "SURVEYS_SESSION_SECRET": "s" * 32, "SURVEYS_BASE_URL": "https://x",
        "SURVEYS_ENTRA_TENANT_ID": str(uuid.uuid4()), "SURVEYS_ENTRA_CLIENT_ID": "c", "SURVEYS_ENTRA_CLIENT_SECRET": "s",
        "SURVEYS_MASTER_KEY": "k", "SURVEYS_REAL_CYCLES": "1"}
TEST = {"SURVEYS_RUN_MODE": "test", "SURVEYS_WEB_DATABASE_URL": "postgresql://w@h/surveys_dev", "SURVEYS_BASE_URL": "http://localhost:1",
        "SURVEYS_ENTRA_CLIENT_SECRET": ""}
DEV = {"SURVEYS_RUN_MODE": "dev", "SURVEYS_WEB_DATABASE_URL": "postgresql://w@h/surveys_dev"}


def test_setting_is_off_by_default_and_on_only_in_real_mode():
    assert load_settings(REAL).real_cycles
    for env in (REAL, {**REAL, **TEST}, {**REAL, **DEV}):
        assert not load_settings({**env, "SURVEYS_REAL_CYCLES": ""}).real_cycles
    for mode in (TEST, DEV):
        with pytest.raises(run_mode.RunModeError, match="SURVEYS_REAL_CYCLES=1 is refused"):
            load_settings({**REAL, **mode})


@pytest.mark.parametrize("change,why", [
    ({"SURVEYS_MASTER_KEY": ""}, "SURVEYS_MASTER_KEY is not set"),
    ({"SURVEYS_WEB_DATABASE_URL": "postgresql://w@h/surveys_dev"}, "surveys_dev"),
    ({"SURVEYS_WEB_DATABASE_URL": "postgresql://w@h/surveys?dbname=surveys_dev"}, "surveys_dev"),
    ({"SURVEYS_WEB_DATABASE_URL": "host=dbhost user=w"}, "does not name its database"),
    ({"SURVEYS_WEB_DATABASE_URL": "not a dsn at dbhost"}, "does not name its database"),
])
def test_setting_refuses_to_start_without_the_key_or_on_the_dev_database(change, why):
    with pytest.raises(RuntimeError, match=why) as e:
        load_settings({**REAL, **change})
    assert "dbhost" not in str(e.value)  # no part of the DSN in the message
    load_settings({**REAL, **change, "SURVEYS_REAL_CYCLES": ""})  # only the setting makes it a refusal


def test_the_app_carries_the_setting_and_refuses_a_contradictory_one(caplog):
    on = dataclasses.replace(SETTINGS, real_cycles=True, announce_place="the all-staff channel")
    with caplog.at_level("INFO", logger="surveys.web"):
        app = web_app.create_app(on, repo=FakeRepo(), msal_app=FakeMsal(), master_key="k")
    assert app.state.run_mode == "real" and app.state.real_cycles and app.state.announce_place == "the all-staff channel"
    assert "real cycle launch: on" in caplog.text and "real cycle launch: off" in run_mode.startup_line("real")
    for bad, key in ((on, None), (dataclasses.replace(on, dev_test_launch=True), "k"), (dataclasses.replace(on, test_mode=True), "k")):
        with pytest.raises(run_mode.RunModeError):
            web_app.create_app(bad, repo=FakeRepo(), msal_app=FakeMsal(), master_key=key)


def test_the_holder_code_screen_registers_only_when_its_module_exists(monkeypatch):
    seen = []
    mod = types.ModuleType("fake_holder_code")
    mod.__spec__ = importlib.machinery.ModuleSpec("fake_holder_code", None)
    mod.register = lambda app, repo, get_conn, signed_in_email, *, cycles_repo, base_url: seen.append(base_url)
    monkeypatch.setitem(sys.modules, "fake_holder_code", mod)
    for name, calls in (("veilback.web.screens.no_such_screen", []), ("fake_holder_code", [SETTINGS.base_url])):
        monkeypatch.setattr(web_app, "HOLDER_CODE_SCREEN", name)
        web_app.create_app(SETTINGS, repo=FakeRepo(), msal_app=FakeMsal())
        assert seen == calls


def test_system_screen_row_says_whether_real_cycles_may_launch():
    assert [system.real_cycles_row(m, on)["chip"] for m, on in (("real", True), ("real", False), ("test", False), ("dev", False))] == [
        "увімкнено", "вимкнено", "вимкнено", "вимкнено"]


# --- the database checks: a complete real launch by raw SQL as surveys_web, then each precondition broken once
def person(admin, email, key, scopes=("surveys_key_holder",)):
    admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, %s, %s)", (email, email, key))
    for s in scopes:
        admin.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, %s, %s)", (email, s, key))


def holder(admin, email, pub=None, **cols):
    """A verified holder key; `cols` override what makes it active."""
    pub = pub or uuid.uuid4().bytes * 2
    row = {"mac": b"m" * 32, "verified_at": "now", "revoked_at": None, "superseded_at": None, **cols}
    admin.execute("INSERT INTO holder_key (email, public_key, fingerprint, mac, verified_at, revoked_at, superseded_at) "
                  "VALUES (%s, %s, %s, %s, %s, %s, %s)", (email, pub, hashlib.sha256(pub).hexdigest(), *row.values()))
    return pub


def seat(conn, cid, idx, email, pub):
    conn.execute("INSERT INTO cycle_holder (cycle_id, idx, email, public_key, fingerprint) VALUES (%s, %s, %s, %s, %s)",
                 (cid, idx, email, pub, hashlib.sha256(pub).hexdigest()))


class Launch:
    """The state a launch writes. A test changes one part, then runs it."""

    def __init__(self, admin):
        self.cid, self.admin = uuid.uuid4(), admin
        tag = self.cid.hex[:8]
        self.emails = [f"{i}-{tag}@x.test" for i in "abc"]
        self.keys = [f"pk-{i}-{tag}" for i in "abc"]
        for e, k in zip(self.emails, self.keys):
            person(admin, e, k)
        self.pubs = [holder(admin, e) for e in self.emails]
        self.roles, self.answer_key, self.shares = ["self", "manager", "peer", "report"], True, [1, 2, 3]
        self.question = self.approved = True
        self.outside_ai = False
        self.also = None  # run in the launch transaction, after everything else
        no_access_rule(admin)

    def run(self, web):
        cid = self.cid
        with web.transaction():
            web.execute("INSERT INTO cycle (id, name, ai_paraphrase, closes_at, forms_together) VALUES (%s, 'Q3 360', %s, now() + interval '30 days', false)", (cid, self.outside_ai))
            if self.question:
                web.execute("INSERT INTO cycle_question (cycle_id, position, question_id) VALUES (%s, 1, 'q1')", (cid,))
            web.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, 'self', %s)",
                        (cid, self.emails[0], self.emails[0], self.approved))
            for r in self.roles:
                web.execute("INSERT INTO cycle_role_key (cycle_id, role, sign_public_key, sign_fingerprint, sign_private_key_enc) "
                            "VALUES (%s, %s, 'p', %s, 'c')", (cid, r, "f-" + r))
            if self.answer_key:
                web.execute("INSERT INTO cycle_key (cycle_id, hpke_public_key, hpke_fingerprint) VALUES (%s, %s, 'f')", (cid, b"k" * 32))
            # the order of holders._launch: the flip comes before the seats
            web.execute("UPDATE cycle SET status = 'launched', launched_at = now(), real_run = true WHERE id = %s", (cid,))
            for i, (e, pub) in enumerate(zip(self.emails, self.pubs), 1):
                seat(web, cid, i, e, pub)
            for i in self.shares:
                web.execute("INSERT INTO wrapped_share (cycle_id, idx, ciphertext) VALUES (%s, %s, 'c')", (cid, i))
            if self.also:
                self.also(web)
        return cid


@db
def test_a_complete_real_launch_commits_and_the_flag_is_then_fixed(conns):
    admin, web, agg = conns
    cid = Launch(admin).run(web)
    row = repo_cycles.get_cycle(web, cid)
    assert (row["status"], row["real_run"], row["kind"]) == ("launched", True, "360")
    assert {"real_run": True, "kind": "360"}.items() <= repo_calibrate.get_cycle(web, cid).items()
    assert agg.execute("SELECT real_run FROM cycle WHERE id = %s", (cid,)).fetchone() == (True,)
    test_cycle = uuid.uuid4()
    admin.execute("INSERT INTO cycle (id, name) VALUES (%s, 'TEST x')", (test_cycle,))
    admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (test_cycle,))
    for value, cycle in ((False, cid), (True, test_cycle)):
        with pytest.raises(psycopg.Error, match="real-run flag"):
            web.execute("UPDATE cycle SET real_run = %s WHERE id = %s", (value, cycle))
    assert repo_cycles.close_cycle(web, cid)  # later steps are not re-checked: the private keys are gone by now


def two_holders(x):
    x.emails, x.pubs, x.shares = x.emails[:2], x.pubs[:2], [1, 2]


def departed(x):
    x.admin.execute("DELETE FROM directory WHERE person_key = %s", (x.keys[2],))


def new_third(x, pub=None, **cols):
    x.emails[2] = "d" + x.emails[2]
    person(x.admin, x.emails[2], "d" + x.keys[2])
    x.pubs[2] = holder(x.admin, x.emails[2], pub, **cols)


def admin_holder(x):  # granted to the person under another address, so the 0024 address check does not see it
    x.admin.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_admin', %s)", ("old-" + x.emails[2], x.keys[2]))


def no_scope(x):
    x.admin.execute("DELETE FROM directory_grant WHERE person_key = %s", (x.keys[2],))


def foreign_key(x):
    x.pubs[2] = b"z" * 32  # a verified holder, but the seat carries a key that person never registered


def close_too(x):
    x.also = lambda web: web.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (x.cid,))


def put(name, value):
    return lambda x: setattr(x, name, value)


BROKEN = {
    "two holders": (two_holders, "holder_count"),
    "a departed holder": (departed, "holder_directory"),
    "one key file twice": (lambda x: new_third(x, x.pubs[1]), "holder_distinct"),
    "an admin": (admin_holder, "holder_admin"),
    "no key-holder right": (no_scope, "holder_scope"),
    "an unverified key": (lambda x: new_third(x, verified_at=None), "holder_key"),
    "a revoked key": (lambda x: new_third(x, revoked_at="now"), "holder_key"),
    "a superseded key": (lambda x: new_third(x, superseded_at="now"), "holder_key"),
    "a key without its integrity code": (lambda x: new_third(x, mac=None), "holder_key"),
    "a key the holder never registered": (foreign_key, "holder_key"),
    "a missing share": (put("shares", [1, 2]), "shares"),
    "a missing role key": (put("roles", ["self", "manager", "peer"]), "role_keys"),
    "no answer key": (put("answer_key", False), "answer_key"),
    "no question": (put("question", False), "questions"),
    "nobody approved": (put("approved", False), "participants"),
    "outside AI on": (put("outside_ai", True), "outside_ai"),
    "launched and closed in one go": (close_too, "status"),
}


@db
@pytest.mark.parametrize("case", BROKEN)
def test_each_missing_precondition_rolls_the_whole_launch_back(conns, case):
    admin, web, _ = conns
    change, code = BROKEN[case]
    x = Launch(admin)
    change(x)
    with pytest.raises(psycopg.Error) as e:
        x.run(web)
    assert (e.value.sqlstate, e.value.diag.message_detail) == ("SV301", code)
    assert admin.execute("SELECT count(*) FROM cycle WHERE id = %s", (x.cid,)).fetchone()[0] == 0


@db
def test_one_person_cannot_take_two_seats_and_an_admin_address_is_refused_at_once(conns):
    admin, web, _ = conns
    x = Launch(admin)
    two_holders(x)

    def rename_and_sit_again(conn):  # the person of seat 2 gets a new address and takes seat 3 with it
        new = "new-" + x.emails[1]
        admin.execute("UPDATE directory SET work_email = %s WHERE person_key = %s", (new, x.keys[1]))
        seat(conn, x.cid, 3, new, holder(admin, new))
        conn.execute("INSERT INTO wrapped_share (cycle_id, idx, ciphertext) VALUES (%s, 3, 'c')", (x.cid,))
    x.also = rename_and_sit_again
    with pytest.raises(psycopg.Error) as e:
        x.run(web)
    assert e.value.diag.message_detail == "holder_distinct"
    y = Launch(admin)
    admin.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_admin', %s)", (y.emails[2], y.keys[2]))
    with pytest.raises(psycopg.errors.CheckViolation, match="rule U3"):
        y.run(web)


@db
@pytest.mark.parametrize("sql,constraint", [
    ("UPDATE cycle SET real_run = true, test_keys = true WHERE id = %s", "cycle_real_run_not_test_keys"),
    ("UPDATE cycle SET real_run = true, kind = 'pulse' WHERE id = %s", "cycle_real_run_not_pulse"),
])
def test_test_keys_and_pulse_can_never_be_real(conns, sql, constraint):
    _, web, _ = conns
    cid = web.execute("INSERT INTO cycle (name, closes_at) VALUES ('Q3', now() + interval '30 days') RETURNING id").fetchone()["id"]
    with pytest.raises(psycopg.errors.CheckViolation) as e:
        web.execute(sql, (cid,))
    assert e.value.diag.constraint_name == constraint


@db
def test_a_cycle_inserted_as_launched_or_checked_early_cannot_skip_the_check(conns):
    admin, web, _ = conns
    born_launched = "INSERT INTO cycle (name, status, real_run) VALUES ('Q3', 'launched', true)"
    with pytest.raises(psycopg.Error, match="created as a draft"):  # an application role: 0060 stops it first
        web.execute(born_launched)
    with pytest.raises(psycopg.Error, match="cannot launch"):  # the table owner is exempt from 0060, never from 0059
        admin.execute(born_launched)
    x = Launch(admin)
    x.shares = [1, 2]
    x.also = lambda conn: conn.execute("SET CONSTRAINTS ALL IMMEDIATE")
    with pytest.raises(psycopg.Error) as e:
        x.run(web)
    assert e.value.diag.message_detail == "shares"


@db
def test_only_a_seated_holder_announces_the_code_once(conns):
    admin, web, _ = conns
    x = Launch(admin)
    cid = x.run(web)
    ins = "INSERT INTO cycle_code_announced (cycle_id, idx, holder_email) VALUES (%s, %s, %s)"
    for idx, who in ((1, x.emails[1]), (1, "stranger@x.test")):  # another seat's address, nobody's address
        with pytest.raises(psycopg.Error, match="only a seated holder"):
            web.execute(ins, (cid, idx, who))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):  # the time is the database's
        web.execute("INSERT INTO cycle_code_announced (cycle_id, idx, holder_email, announced_at) VALUES (%s, 1, %s, now())", (cid, x.emails[0]))
    web.execute(ins, (cid, 1, x.emails[0]))
    web.execute("INSERT INTO cycle_audit (cycle_id, action, actor) VALUES (%s, 'announce_code', %s)", (cid, x.emails[0]))
    with pytest.raises(psycopg.errors.UniqueViolation):
        web.execute(ins, (cid, 2, x.emails[1]))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        web.execute("DELETE FROM cycle_code_announced WHERE cycle_id = %s", (cid,))
    with admin.transaction():
        admin.execute("SET LOCAL ROLE surveys_notify")
        assert admin.execute("SELECT c.real_run, a.announced_at IS NOT NULL FROM cycle c JOIN cycle_code_announced a ON a.cycle_id = c.id "
                             "WHERE c.id = %s", (cid,)).fetchone() == (True, True)
    with pytest.raises(psycopg.errors.InsufficientPrivilege), admin.transaction():  # when, not by whom
        admin.execute("SET LOCAL ROLE surveys_notify")
        admin.execute("SELECT holder_email FROM cycle_code_announced")


@db
def test_two_renamed_holders_do_not_make_a_cycle_unopenable_but_two_departed_ones_do(conns):
    admin, web, agg = conns
    renamed, gone = Launch(admin), Launch(admin)
    for x in (renamed, gone):
        x.run(web)
        close(admin, x.cid)
    admin.execute("UPDATE directory SET work_email = 'new-' || work_email WHERE person_key = ANY(%s)", (renamed.keys[:2],))
    admin.execute("DELETE FROM directory WHERE person_key = ANY(%s)", (gone.keys[:2],))
    # someone else now has a departed holder's old address: that does not bring the holder back
    person(admin, gone.emails[0], "new-person-" + gone.keys[0], scopes=())
    listed = {r[0]: r[1] for r in agg.execute("SELECT cycle_id, reason FROM unopenable_cycles()").fetchall()}
    assert renamed.cid not in listed and listed.get(gone.cid) == "holders_left"
