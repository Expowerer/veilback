"""Small gaps of the real-cycle work: reminders wait for the code announcement, a seat is matched by person, a holder key
belongs to the person who registered it, signing keys are made outside the transition lock, and two page texts. The database
tests need VEILBACK_TEST_PG_ADMIN_URL (as in test_surveys_testkeys.py)."""
import hashlib
import types
import uuid
from older_cycle import decided, older_rules
from datetime import datetime, time, timezone

import psycopg
import pytest
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row

from veilback.core import db_guard, notify as n, protocol, role_keys
from veilback.jobs import apply_migrations, notify_sender
from veilback.web import holders, repo_calibrate, repo_cycles, repo_pulse, repo_web, testkeys, web as web_app
from veilback.web.screens import results
from test_surveys_holder_code import app_for, notify_conn, signed_in
from test_surveys_real_run import Launch, holder, person
from test_surveys_real_steps import HR, aggregated, make_app
from test_surveys_testkeys import ADMIN_URL, MASTER, close, conns, db, dbname, draft  # noqa: F401  (fixtures)


def tag():
    return uuid.uuid4().hex[:8]


@db
def test_reminders_of_a_real_cycle_wait_for_the_announcement(conns, dbname):  # noqa: F811
    admin, web, _ = conns
    x = Launch(admin)
    with older_rules(admin):  # the new rules add their own letter about lists (0204, test_surveys_020_waiting)
        cid = x.run(web)
    closes = datetime(2027, 3, 11, 15, tzinfo=timezone.utc)
    slot = n.reminder_slots(closes)[0]
    now = datetime.combine(datetime.fromisoformat(slot).date(), time(12), tzinfo=timezone.utc)
    with admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("UPDATE cycle SET closes_at = %s WHERE id = %s", (closes, cid))
    admin.execute("INSERT INTO notify_request (cycle_id, requested_day, slot, requested_by) VALUES (%s, %s, %s, 'hr@x.test')",
                  (cid, slot, slot))

    def kinds():
        return {r[0] for r in admin.execute("SELECT kind FROM notify_outbox WHERE cycle_id = %s", (cid,)).fetchall()}

    with notify_conn(dbname) as nc:
        notify_sender.queue_events(nc, now)
        assert kinds() == set()
        assert admin.execute("SELECT processed_at FROM notify_request WHERE cycle_id = %s", (cid,)).fetchone()[0] is None
        admin.execute("INSERT INTO cycle_code_announced (cycle_id, idx, holder_email, announced_at) VALUES (%s, 1, %s, %s)",
                      (cid, x.emails[0], now))
        notify_sender.queue_events(nc, now)
    assert kinds() == {n.LAUNCHED, n.DEADLINE_NEAR}  # HR's own reminder of the same day is the same mail: one a day


@db
def test_a_seat_is_matched_by_person_not_by_address(conns):  # noqa: F811
    admin, web, _ = conns
    x = Launch(admin)
    cid = x.run(web)
    admin.execute("UPDATE directory SET work_email = %s, display_name = 'Renamed' WHERE person_key = %s", ("new-" + x.emails[0], x.keys[0]))
    admin.execute("DELETE FROM directory WHERE person_key = %s", (x.keys[1],))
    admin.execute("DELETE FROM directory_grant WHERE person_key = %s", (x.keys[1],))
    person(admin, x.emails[1], "other-" + x.keys[1])  # the departed holder's address, given to somebody new
    seats = holders.list_cycle_holders(web, cid)
    assert [(s["name"], s["left"]) for s in seats] == [("Renamed", False), (x.emails[1], True), (x.emails[2], False)]


@db
def test_a_reused_address_never_gets_the_departed_persons_holder_key(conns):  # noqa: F811
    admin, web, _ = conns
    t = tag()
    email, stays = f"seat-{t}@x.test", f"stays-{t}@x.test"
    for e, k in ((email, "old-" + t), (stays, "stays-" + t)):
        person(admin, e, k)
        holder(admin, e)
    old = holders.get_my_keys(web, email)[0]["fingerprint"]

    def offered():
        return {c["email"]: c["fingerprint"] for c in holders.list_candidates(web) if c["email"] in (email, stays)}

    assert set(offered()) == {email, stays}
    admin.execute("DELETE FROM directory WHERE person_key = %s", ("old-" + t,))
    admin.execute("DELETE FROM directory_grant WHERE person_key = %s", ("old-" + t,))
    person(admin, email, "new-" + t)
    assert set(offered()) == {stays} and holders.get_my_keys(web, email) == []
    assert holders.revoke_keys(web, email, MASTER) == 0  # not theirs to report either
    # the new person registers an own key through the normal path; it replaces the old one as the address's active key
    pub = uuid.uuid4().bytes * 2
    fp = hashlib.sha256(pub).hexdigest()
    admin.execute("UPDATE holder_key SET retire_hash = %s WHERE email = %s AND fingerprint = %s",
                  (hashlib.sha256(holders.retire_proof(MASTER, email, old)).digest(), email, old))
    holders.register_pending(web, email, pub, fp)
    assert holders.verify_key(web, email, fp, MASTER)
    assert offered()[email] == fp and [k["fingerprint"] for k in holders.get_my_keys(web, email)] == [fp]
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        web.execute("UPDATE holder_key SET person_key = 'x' WHERE email = %s", (email,))


@db
def test_migration_0063_keeps_the_keys_of_people_who_did_not_change():
    name = "hk_" + tag()
    with psycopg.connect(ADMIN_URL, autocommit=True) as c:
        c.execute(f'CREATE DATABASE "{name}"')
    try:
        files = sorted((f for f in apply_migrations.MIGRATIONS.iterdir() if f.name.endswith(".sql")), key=lambda f: f.name)
        with psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=name), autocommit=True) as admin:
            for f in files:
                if f.name.startswith("0063"):
                    person(admin, "a@x.test", "pk-a")
                    holder(admin, "a@x.test")
                with admin.transaction():
                    admin.execute("SELECT set_config('surveys.protocol_namespace', %s, true)", (protocol.namespace(),))
                    admin.execute(f.read_text(encoding="utf-8"))
                if f.name.startswith("0063"):
                    break
            assert admin.execute("SELECT person_key FROM holder_key").fetchall() == [("pk-a",)]
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def watched_keygen(monkeypatch, conn, during=None):
    """Records the connection's transaction state while a signing key is made; `during()` runs then."""
    seen, real = [], role_keys.generate_role_key

    def generate(master_key, bits):
        seen.append(conn.info.transaction_status)
        if during:
            during()
        return real(master_key, bits)

    monkeypatch.setattr(role_keys, "generate_role_key", generate)
    return seen


@db
def test_the_seed_launch_makes_its_keys_outside_the_transaction(conns, monkeypatch):  # noqa: F811
    admin, web, _ = conns
    monkeypatch.setenv("SURVEYS_TEST_MODE", "1")
    monkeypatch.delenv("SURVEYS_RUN_MODE", raising=False)
    cid = draft(admin, "TEST seed")
    seen = watched_keygen(monkeypatch, web)
    decided(admin, cid)
    web_app.launch_test_cycle(web, cid, MASTER, repo=repo_web, cycles_repo=repo_cycles, bits=1024)
    assert seen == [TransactionStatus.IDLE] * 4
    assert admin.execute("SELECT status FROM cycle WHERE id = %s", (cid,)).fetchone()[0] == "launched"


def pulse_draft(admin, web):
    for i in range(12):
        person(admin, f"w{i}-{tag()}@x.test", "w-" + tag(), scopes=())
    sid = repo_pulse.create_series(web, "S " + tag(), "enps", "a@x.test")
    return repo_pulse.draft_wave(web, sid, "TEST wave", datetime(2099, 1, 5).date())


KEYS = types.SimpleNamespace(hpke_public_key=b"\x01" * 32, hpke_fingerprint="f" * 64, wrapped=[])


@db
@pytest.mark.parametrize("system_keys", [False, True])
def test_a_pulse_wave_makes_its_key_without_the_transition_lock(conns, monkeypatch, system_keys):  # noqa: F811
    admin, web, _ = conns
    cid = pulse_draft(admin, web)

    def other_transition():  # would time out if the launch held the lock
        with psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=web.info.dbname)) as c:
            c.execute("SET lock_timeout = '1s'")
            db_guard.take_transition_lock(c)

    seen = watched_keygen(monkeypatch, web, other_transition)
    if system_keys:
        testkeys.launch_wave(web, cid, "a@x.test", MASTER, 1024, repo_pulse.launch_wave)
    else:
        repo_pulse.launch_wave(web, cid, "a@x.test", [], MASTER, 1024, KEYS)
    assert seen == [TransactionStatus.IDLE]
    assert admin.execute("SELECT status FROM cycle WHERE id = %s", (cid,)).fetchone()[0] == "launched"


@db
@pytest.mark.parametrize("change,refusal", [("status = 'launched'", "не чернетка"), ("name = 'renamed'", "змінилася")])
def test_a_pulse_wave_changed_while_the_key_was_made_is_refused(conns, monkeypatch, change, refusal):  # noqa: F811
    admin, web, _ = conns
    cid = pulse_draft(admin, web)

    def meanwhile():  # written past the launch guards, as another completed launch or a rename would leave the row
        with admin.transaction():
            admin.execute("SET LOCAL session_replication_role = replica")
            admin.execute(f"UPDATE cycle SET {change} WHERE id = %s", (cid,))

    watched_keygen(monkeypatch, web, meanwhile)
    with pytest.raises(repo_pulse.Refused, match=refusal):
        repo_pulse.launch_wave(web, cid, "a@x.test", [], MASTER, 1024, KEYS)
    assert admin.execute("SELECT count(*) FROM cycle_role_key WHERE cycle_id = %s", (cid,)).fetchone()[0] == 0


@db
def test_a_recalibration_without_a_reason_says_so(conns, monkeypatch):  # noqa: F811
    admin, web, _ = conns
    x = Launch(admin)
    with older_rules(admin):  # a new cycle has no calibration table (0190)
        cid = x.run(web)
    close(admin, cid)
    aggregated(admin, cid, x.emails[0])

    def refuse(*a):
        raise repo_calibrate.ReasonNeeded()

    monkeypatch.setattr(repo_calibrate, "save_calibration", refuse)
    # a real cycle takes no changed score at all, so the message is reached on a test cycle in a dev process
    monkeypatch.setattr(repo_calibrate, "get_cycle",
                        lambda conn, cid: {"id": cid, "name": "TEST r", "status": "closed", "kind": "360", "real_run": False})
    latest = results.latest_cycle
    monkeypatch.setattr(results, "latest_cycle", lambda conn, cycle=None: {**latest(conn, cycle), "real_run": False})
    c = make_app(web, "dev")
    c.app.state.manual_scores = True  # SURVEYS_MANUAL_SCORES=1
    r = c.post("/app/results/calibrate", headers=HR,
                                   data={"cycle": str(cid), f"c:{x.emails[0]}": "", f"w:{x.emails[0]}": ""})
    assert r.status_code == 409 and results.REASON_NEEDED in r.text and "not closed" not in r.text


@db
def test_a_cycle_of_the_new_rules_takes_no_score_changed_by_hand(conns, monkeypatch):  # noqa: F811
    admin, web, _ = conns
    x = Launch(admin)
    cid = x.run(web)
    close(admin, cid)
    aggregated(admin, cid, x.emails[0])
    stored = repo_calibrate.get_cycle(web, cid)
    assert stored["owner_rules"]
    monkeypatch.setattr(repo_calibrate, "get_cycle", lambda conn, c: {**stored, "real_run": False})
    saved = []
    monkeypatch.setattr(repo_calibrate, "save_calibration", lambda *a: saved.append(a))
    c = make_app(web, "dev")
    c.app.state.manual_scores = True
    r = c.post("/app/results/calibrate", headers=HR, data={"cycle": str(cid), f"c:{x.emails[0]}": "4.0",
                                                          f"w:{x.emails[0]}": "zz"})
    assert r.status_code == 403 and not saved


@db
@pytest.mark.parametrize("mode,settings", [("real", {}), ("dev", {"dev_test_launch": True})])
def test_draft_and_key_pages_say_test_only_outside_real_mode(conns, mode, settings):  # noqa: F811
    admin, web, _ = conns
    t = tag()
    boss, keeper = f"adm-{t}@x.test", f"key-{t}@x.test"
    person(admin, boss, "adm-" + t, scopes=("surveys_admin",))
    person(admin, keeper, "key-" + t)
    cid = draft(admin, "Q3 " + t)
    app = app_for(web, **settings)
    setup = signed_in(app, boss).get(f"/app/admin/cycles/{cid}").text
    key_page = signed_in(app, keeper).get("/app/holder/key").text
    assert "є точкою довіри" in key_page
    if mode == "real":
        for text in (setup, key_page):
            assert not [s for s in ("лише тестові", "тестових циклів", "тест ·", "аудит безпеки") if s in text]
    else:
        assert "На dev відповіді тестові" in setup
        assert "тест · аудит безпеки ще не пройдено" in key_page and "Лише для тестових циклів." in key_page
