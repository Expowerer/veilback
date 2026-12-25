"""Opening REAL results with the unlock service and a signed window key (migration 0102): the real app in real mode, the
real service code against the real database, the holder's browser code under node. Needs VEILBACK_TEST_PG_ADMIN_URL and node."""
import base64
import contextlib
import dataclasses
import hashlib
import json
import random
import re
import time
from older_cycle import before_owner_rules
from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.parse import quote, urlsplit, urlunsplit

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from fastapi.testclient import TestClient

from veilback.core import protocol, window_sign, wiring
from veilback.jobs import ai_paraphrase, notify_sender, unlock_service, unlock_worker
from veilback.web import dev_fake_fill
from veilback.web.screens import launch as launch_screen
from veilback.web.web import create_app
from test_surveys_holder_code import csrf, node, notify_conn, run_node, signed_in  # noqa: F401
from older_cycle import decided
from test_surveys_real_walk import ADMIN, ASSIGNED, HOLDERS, draft_cycle, make_holder, respond, seed_people, token
from test_surveys_testkeys import ADMIN_URL, MASTER, conns, db, dbname  # noqa: F401  (fixtures)
from test_surveys_testkeys_walk import relay_for
from test_surveys_web_shell import SETTINGS, FakeMsal

REAL_ENV = {"SURVEYS_AGGREGATE_DATABASE_URL": "postgresql://surveys_aggregate@h/surveys", "SURVEYS_UNLOCK_REAL": "1",
            "SURVEYS_REAL_CYCLES": "1", "SURVEYS_UNLOCK_SIGNING_KEY": "/k"}


# --- pure: the switch and the signature
@pytest.mark.parametrize("change, why", [
    ({"SURVEYS_UNLOCK_REAL": ""}, "refused in real mode"),
    ({"SURVEYS_REAL_CYCLES": ""}, "real cycles to be on"),
    ({"SURVEYS_RUN_MODE": "dev"}, "real mode only"),
    ({"SURVEYS_AGGREGATE_DATABASE_URL": "postgresql://a@h/surveys_dev"}, "names a database other than"),
    ({"SURVEYS_AGGREGATE_DATABASE_URL": "postgresql://a@h"}, "names a database other than"),
    ({"SURVEYS_UNLOCK_SIGNING_KEY": ""}, "SURVEYS_UNLOCK_SIGNING_KEY is not set"),
])
def test_real_windows_need_their_own_setting_and_real_cycles_on(change, why):
    with pytest.raises(unlock_service.Refused, match=why):
        unlock_service.check_environment({**REAL_ENV, **change})
    assert unlock_service.check_environment(REAL_ENV)


def test_a_signature_holds_for_one_window_of_one_cycle_until_its_expiry():
    key = ec.generate_private_key(window_sign.CURVE)
    public = window_sign.public_bytes(key)
    fields = ("c1", "w1", b"k" * 32, 1000, "v1")
    signature = window_sign.sign(key, window_sign.message(*fields))
    assert len(signature) == 64 and window_sign.verify(public, signature, window_sign.message(*fields))
    for i, other in enumerate(("c2", "w2", b"x" * 32, 1001, "v2")):
        changed = (*fields[:i], other, *fields[i + 1:])
        assert not window_sign.verify(public, signature, window_sign.message(*changed))
    stranger = window_sign.public_bytes(ec.generate_private_key(window_sign.CURVE))
    assert not window_sign.verify(stranger, signature, window_sign.message(*fields))


def test_the_key_file_is_made_once_and_never_overwritten(tmp_path, capsys):
    path = str(tmp_path / "service.pem")
    assert unlock_service.main(["--make-key", path]) == 0
    out = capsys.readouterr().out
    key = unlock_service.load_signing_key({"SURVEYS_UNLOCK_SIGNING_KEY": path})
    assert window_sign.fingerprint(window_sign.public_bytes(key)) in out and "PRIVATE" not in out
    assert unlock_service.main(["--make-key", path]) == 2
    assert unlock_service.load_signing_key({"SURVEYS_UNLOCK_SIGNING_KEY": path}).private_numbers() == key.private_numbers()


# --- the database
@pytest.fixture(scope="module")
def world(conns, dbname, tmp_path_factory):  # noqa: F811
    admin, web, agg = conns
    tmp = tmp_path_factory.mktemp("real")
    seed_people(admin)
    app = create_app(dataclasses.replace(SETTINGS, real_cycles=True), connect=lambda: contextlib.nullcontext(web),
                     msal_app=(msal := FakeMsal()), master_key=MASTER)
    app.state.fake_msal = msal
    who = {h: signed_in(app, h) for h in HOLDERS}
    files = {h: make_holder(who[h], h, f"correct horse battery {i}", tmp) for i, h in enumerate(HOLDERS)}
    key_path = str(tmp / "service.pem")
    pin = unlock_service.make_key(key_path)
    dsn = psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname)
    owner = {"SURVEYS_OWNER_DATABASE_URL": dsn, "SURVEYS_EXPECTED_DB": dbname}
    assert unlock_service.register_key(owner, key_path) == pin
    parts = urlsplit(ADMIN_URL)
    env = {**REAL_ENV, "SURVEYS_UNLOCK_SIGNING_KEY": key_path, "SURVEYS_EXPECTED_DB": dbname, "DEPLOYED_IMAGE_SHA": "v-test",
           "SURVEYS_AGGREGATE_DATABASE_URL": urlunsplit(
               (parts.scheme, parts.netloc, "/" + dbname, "options=" + quote("-c role=surveys_aggregate"), ""))}
    return SimpleNamespace(admin=admin, web=web, app=app, who=who, files=files, pin=pin[:32], env=env, key_path=key_path,
                           dbname=dbname, dsn=dsn, tmp=tmp, boss=signed_in(app, ADMIN))


PATIENCE = {"seconds": 60}


@pytest.fixture()
def services(world, monkeypatch):
    """The service takes the cleanup up again on its next pass; a busy test server (autovacuum) needs that now and then."""
    made, vacuum = [], unlock_service.vacuum_answers

    def patient(conn, cycle_id):
        end = time.monotonic() + PATIENCE["seconds"]
        while (done := vacuum(conn, cycle_id)) is False and time.monotonic() < end:
            time.sleep(0.5)
        return done

    monkeypatch.setattr(unlock_service, "vacuum_answers", patient)

    def make():
        service = unlock_service.Service(unlock_service.connect(world.env), world.env, third_wait=0.0)
        made.append(service)
        return service

    yield make
    for service in made:
        if not service.conn.closed:
            service.shutdown()
            service.conn.close()
    world.admin.execute("UPDATE unlock_window SET status = 'cancelled' WHERE status = 'open'")


@pytest.fixture()
def other_database_writes():
    """From the call to the end of the test: an open writing transaction in another database of the same server."""
    with psycopg.connect(ADMIN_URL) as other:
        yield lambda: other.execute("SELECT pg_current_xact_id()").fetchone()
        other.rollback()


def real_cycle(world, monkeypatch, *, close=True, comments=False):
    """A launched (and by default closed and flushed) real cycle with every assigned answer in."""
    admin, boss = world.admin, world.boss
    monkeypatch.setattr(launch_screen, "signer_key_bits", lambda mode, env=None: 1024)
    if comments:
        plain = dev_fake_fill.make_answers
        monkeypatch.setattr(dev_fake_fill, "make_answers", lambda rng, questions, bias: [
            {**a, "comment": "добре пояснює"} for a in plain(rng, questions, bias)])
    cid = draft_cycle(admin, "Q3 360")
    decided(admin, cid)
    r = boss.post(f"/app/admin/cycles/{cid}/launch",
                  data={"csrf": csrf(boss), **{f"holder{i}": h for i, h in enumerate(HOLDERS, 1)}})
    assert r.status_code == 303, r.text
    for _ in range(600):  # the launch job may outlive the request: making signing keys takes a random time
        if admin.execute("SELECT status, real_run FROM cycle WHERE id = %s", (cid,)).fetchone() == ("launched", True):
            break
        time.sleep(0.2)
    else:
        pytest.fail("the cycle did not launch")
    if comments:  # the launch refuses comments in a real cycle while AI is refused there: switched on underneath
        with admin.transaction():
            admin.execute("SET LOCAL session_replication_role = replica")
            admin.execute("UPDATE cycle SET free_text = true WHERE id = %s", (cid,))
        before_owner_rules(admin, cid)  # single comments are rewritten only in a cycle from before the summaries
    holder = world.who[HOLDERS[0]]
    keys = holder.get(f"/app/holder/code/{cid}/keys")
    assert keys.status_code == 200, keys.text
    announced = run_node(world.tmp, "console.log(await hc.codeOf(input.answer));",
                         answer=keys.json())
    assert holder.post(f"/app/holder/code/{cid}/announced", data={"csrf": csrf(holder)}).status_code == 303
    rng = random.Random(7)
    relay_app, batcher, pool = relay_for(world.dbname, monkeypatch)
    with TestClient(relay_app) as rc:
        for reviewer, role in ASSIGNED:
            respond(world.app, rc, cid, reviewer, role, announced, rng)
        if close:
            assert boss.post(f"/app/admin/cycles/{cid}/close", data={"csrf": csrf(boss)}).status_code == 303
            batcher.flush_cycle(str(cid))
    pool.close()
    return str(cid)


def open_window(world, cid):
    r = world.boss.post(f"/app/unlock/{cid}/open", data={"csrf": csrf(world.boss)})
    assert r.status_code == 303, r.text
    return window(world, cid)[0]


def window(world, cid):
    return world.admin.execute(
        "SELECT id::text, status, worker_public_key, worker_signature, result_message FROM unlock_window WHERE cycle_id = %s "
        "ORDER BY opened_at DESC LIMIT 1", (cid,)).fetchone()


def marked(world, table, cid):
    return world.admin.execute(f"SELECT 1 FROM {table} WHERE cycle_id = %s", (cid,)).fetchone() is not None


def answers(world, cid):
    return world.admin.execute("SELECT count(*) FROM submission WHERE cycle_id = %s", (cid,)).fetchone()[0]


BROWSER = r"""
const u = await import(at("js/unlock.js"));
try { console.log(JSON.stringify(await u.prepareConfirmation(input))); }
catch (e) { console.log(JSON.stringify({ error: e.message })); }
"""


def browser(world, cid, holder, *, pin, win=None, **over):
    """What the holder's page does with the served window data: the same module, no typed window code."""
    shown = shown_window(world, cid, holder)
    win = win or world.who[holder].get(f"/app/unlock/{cid}/window").json()
    args = {"file": world.files[holder], "passphrase": f"correct horse battery {HOLDERS.index(holder)}", "typedCode": "",
            "win": win, "ns": protocol.namespace(), "pin": pin, "cycle": cid, "shownWindow": shown,
            "serviceRegistered": True, **over}
    return json.loads(run_node(world.tmp, BROWSER, **args)), win


def shown_window(world, cid, holder):
    """The open window id the holder's page carries for this cycle, None when the page offers no form."""
    page = world.who[holder].get("/app/unlock").text
    found = re.search(f'class="unlock-form" data-cycle="{cid}" data-window="([^"]+)"', page)
    return found and found.group(1)


def confirm(world, cid, holder):
    out, _ = browser(world, cid, holder, pin=world.pin)
    c = world.who[holder]
    r = c.post(f"/app/unlock/{cid}/share", headers=token(c),
               json={"window_id": out["windowId"], "ciphertext_b64": out["ciphertextB64"]})
    assert r.status_code == 200, r.text


def admin_page(world):
    return world.boss.get("/app/unlock").text


def card(world, cid, page):
    return page.split(f'data-cycle="{cid}"', 1)[1].split('class="card unlock-cycle"', 1)[0]


@db
@node
def test_a_real_window_from_close_to_reports_with_no_operator(world, services, monkeypatch, capsys):
    cid = real_cycle(world, monkeypatch, close=False)
    service = services()
    service.run_once()  # still launched: nothing is touched, and no window can be opened
    assert not marked(world, "cycle_reshuffled", cid)
    with pytest.raises(psycopg.errors.RaiseException):
        world.web.execute("INSERT INTO unlock_window (cycle_id, opened_by) VALUES (%s, %s)", (cid, ADMIN))
    assert world.boss.post(f"/app/admin/cycles/{cid}/close", data={"csrf": csrf(world.boss)}).status_code == 303
    service.run_once()  # closed, not flushed
    assert not marked(world, "cycle_reshuffled", cid)
    _, batcher, pool = relay_for(world.dbname, monkeypatch)
    batcher.flush_cycle(cid)
    pool.close()
    service.run_once()
    assert marked(world, "cycle_reshuffled", cid) and marked(world, "cycle_vacuumed", cid)
    wid = open_window(world, cid)
    service.run_once()
    _, status, public, signature, _ = window(world, cid)
    assert status == "open" and public is not None and signature is not None
    page = card(world, cid, admin_page(world))
    assert "service-alarm" not in page and "Очікуємо на тримачів ключа" in page and "window-code" not in page

    # the holder's page never shows the fingerprint and asks for no code; the key page asks existing holders to pin
    holder_page = world.who[HOLDERS[0]].get("/app/unlock").text
    assert "signed-window" in holder_page and 'class="u-code"' not in holder_page and "service-pin" in holder_page
    for text in (holder_page, world.who[HOLDERS[0]].get("/app/holder/key").text):
        assert "data-service-key=" in text and world.pin[:16] not in text and window_sign.display(world.pin)[:9] not in text

    # everything that is not the service's signature over THIS window: nothing leaves the browser
    good, win = browser(world, cid, HOLDERS[0], pin=world.pin)
    assert good["windowId"] == wid and good["ciphertextB64"]
    attacker = ec.generate_private_key(window_sign.CURVE)
    planted = X25519PrivateKey.generate().public_key().public_bytes_raw()

    def signed_by(key, window_id, cycle_id, public_key):
        return base64.b64encode(window_sign.sign(key, window_sign.message(
            cycle_id, window_id, public_key, win["expires"], "v-test"))).decode()

    real_key = unlock_service.load_signing_key(world.env)
    other = "00000000-0000-0000-0000-000000000001"
    planted_b64 = base64.b64encode(planted).decode()
    for reason, bad, kwargs in (
            ("no pin", win, {"pin": None}),
            ("changed service key", win, {"pin": "0" * 32}),
            ("planted window key", {**win, "worker_public_key_b64": planted_b64}, {}),
            ("wrong signer", {**win, "worker_public_key_b64": planted_b64,
                              "signature_b64": signed_by(attacker, wid, cid, planted)}, {}),
            ("attacker's service key", {**win, "worker_public_key_b64": planted_b64,
                                        "service_key_b64": base64.b64encode(window_sign.public_bytes(attacker)).decode(),
                                        "signature_b64": signed_by(attacker, wid, cid, planted)}, {}),
            ("replay of another window", {**win, "signature_b64": signed_by(real_key, other, cid, base64.b64decode(
                win["worker_public_key_b64"]))}, {}),
            ("replay of another cycle", {**win, "signature_b64": signed_by(real_key, wid, other, base64.b64decode(
                win["worker_public_key_b64"]))}, {}),
            ("another cycle's window", win, {"cycle": other}),
            ("expired", win, {"now": (win["expires"] + 1) * 1000}),
            ("no window on the page", win, {"shownWindow": None}),
            ("signature removed", {k: v for k, v in win.items() if k != "signature_b64"}, {})):
        out, _ = browser(world, cid, HOLDERS[0], win=bad, **{"pin": world.pin, **kwargs})
        assert set(out) == {"error"}, reason

    confirm(world, cid, HOLDERS[0])
    service.run_once()
    assert window(world, cid)[1] == "open" and answers(world, cid) == len(ASSIGNED)  # one holder is not enough
    confirm(world, cid, HOLDERS[1])
    service.run_once()  # two: the 3rd holder's short wait
    service.run_once()
    assert window(world, cid)[1] == "done" and answers(world, cid) == 0
    assert world.admin.execute("SELECT count(*) FROM report WHERE cycle_id = %s", (cid,)).fetchone()[0] == 1
    out = capsys.readouterr().out
    assert "fps1:" not in out and HOLDERS[0] not in out


@db
@node
def test_the_window_waits_until_the_old_row_versions_are_really_gone(world, services, monkeypatch, other_database_writes):
    """A transaction in this database keeps them. One in another database of the server does not hold the opening up."""
    cid = real_cycle(world, monkeypatch)
    other_database_writes()
    with psycopg.connect(world.dsn) as dump:  # a running dump: its snapshot keeps the pre-reshuffle versions
        dump.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        dump.execute("SELECT count(*) FROM submission").fetchone()
        monkeypatch.setitem(PATIENCE, "seconds", 0)  # here the old versions must stay
        service = services()
        service.run_once()
        assert marked(world, "cycle_reshuffled", cid) and not marked(world, "cycle_vacuumed", cid)
        open_window(world, cid)
        service.run_once()
        assert window(world, cid)[2] is None
        assert "прибирає старі копії" in card(world, cid, admin_page(world))
    monkeypatch.setitem(PATIENCE, "seconds", 60)
    service.run_once()
    assert marked(world, "cycle_vacuumed", cid) and window(world, cid)[2] is not None


@db
@node
def test_a_replaced_or_unsigned_window_key_is_an_alarm_and_the_window_closes(world, services, monkeypatch):
    cid = real_cycle(world, monkeypatch)
    service = services()
    service.run_once()
    planted = X25519PrivateKey.generate().public_key().public_bytes_raw()
    for change, value in (("worker_public_key = %s", (planted,)), ("worker_signature = %s", (None,))):
        open_window(world, cid)
        service.run_once()
        confirm(world, cid, HOLDERS[0])
        world.admin.execute(f"UPDATE unlock_window SET {change} WHERE cycle_id = %s AND status = 'open'", (*value, cid))
        page = card(world, cid, admin_page(world))  # before the service looks: the page checks the signature itself
        assert "service-alarm" in page and "не підписаний службовою програмою" in page
        service.run_once()
        wid, status, _, _, message = window(world, cid)
        assert status == "refused" and message == unlock_service.REPLACED_MESSAGE
        assert world.admin.execute("SELECT count(*) FROM unlock_share WHERE window_id = %s", (wid,)).fetchone()[0] == 0
        assert answers(world, cid) == len(ASSIGNED)
        page = card(world, cid, admin_page(world))
        assert "service-alarm" in page and "ключ вікна підмінили" in page
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        world.web.execute("UPDATE unlock_window SET worker_signature = NULL WHERE cycle_id = %s", (cid,))
    for statement in ("UPDATE unlock_service_key SET registered_at = now()", "DELETE FROM unlock_service_key"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            service.conn.execute(statement)


@db
@node
def test_a_killed_service_a_second_one_and_a_silent_one(world, services, monkeypatch):
    cid = real_cycle(world, monkeypatch)
    first, second = services(), services()
    first.run_once()
    open_window(world, cid)
    first.run_once()
    held = window(world, cid)
    confirm(world, cid, HOLDERS[0])
    second.run_once()
    assert window(world, cid)[2] == held[2]  # the lock keeps the second one off
    assert world.admin.execute("SELECT count(*) FROM unlock_share WHERE window_id = %s", (held[0],)).fetchone()[0] == 1
    first.conn.close()  # killed: nothing is withdrawn
    for _ in range(50):
        second.run_once()
        if window(world, cid)[2] != held[2]:
            break
        time.sleep(0.1)
    _, status, public, signature, _ = window(world, cid)
    assert status == "open" and public != held[2] and signature != held[3]
    assert world.admin.execute("SELECT count(*) FROM unlock_share WHERE window_id = %s", (held[0],)).fetchone()[0] == 0
    assert "service-alarm" not in card(world, cid, admin_page(world))
    second.shutdown()  # a clean stop withdraws the key; later the page says nobody answers
    second.conn.close()
    assert window(world, cid)[2] is None and window(world, cid)[3] is None
    world.admin.execute("UPDATE unlock_window SET opened_at = now() - interval '3 minutes' WHERE cycle_id = %s", (cid,))
    assert "не відповідає" in card(world, cid, admin_page(world))


@db
@node
def test_a_changed_registry_stops_the_service_and_the_old_pin_refuses_the_new_key(world, services, monkeypatch, tmp_path):
    cid = real_cycle(world, monkeypatch)
    service = services()
    service.run_once()
    other = str(tmp_path / "other.pem")
    unlock_service.make_key(other)
    with pytest.raises(unlock_service.Refused, match="not the registered one"):
        unlock_service.Service(service.conn, {**world.env, "SURVEYS_UNLOCK_SIGNING_KEY": other})
    owner = {"SURVEYS_OWNER_DATABASE_URL": world.dsn, "SURVEYS_EXPECTED_DB": world.dbname}
    unlock_service.register_key(owner, other)
    try:
        with pytest.raises(unlock_service.Refused):
            service.run_once()
        changed = unlock_service.Service(service.conn, {**world.env, "SURVEYS_UNLOCK_SIGNING_KEY": other})
        open_window(world, cid)
        changed.run_once()
        out, _ = browser(world, cid, HOLDERS[0], pin=world.pin)
        assert "does not match" in out["error"] or "не збігається" in out["error"]
        changed.shutdown()
    finally:
        unlock_service.register_key(owner, world.key_path)


@db
@node
def test_a_comment_the_ai_cannot_rewrite_stops_the_run_and_nothing_is_lost(world, services, monkeypatch):
    cid = real_cycle(world, monkeypatch, comments=True)
    # the launch refuses outside AI for a real cycle today (rule R4 locks the setting), so it is switched on underneath
    with world.admin.transaction():
        world.admin.execute("SET LOCAL session_replication_role = replica")
        world.admin.execute("UPDATE cycle SET ai_paraphrase = true WHERE id = %s", (cid,))

    class Client:
        fail = True

        def complete(self, system, text, max_tokens=200):
            if self.fail:
                raise OSError("down")
            if system == ai_paraphrase.STEP1_PROMPT:
                return '{"hide": false, "risky": [], "scale": [], "strength": "нейтральний"}', 1
            return "переписано", 1

    client = Client()
    monkeypatch.setattr(unlock_worker, "paraphraser_from_env",
                        lambda env, real_data=None: ai_paraphrase.make_paraphraser(None, client=client, real_data=real_data))
    service = services()
    service.run_once()
    for attempt in ("refused", "done"):
        client.fail = attempt == "refused"
        open_window(world, cid)
        service.run_once()
        confirm(world, cid, HOLDERS[0])
        confirm(world, cid, HOLDERS[2])
        service.run_once()
        service.run_once()
        assert window(world, cid)[1] == attempt, window(world, cid)[4]
        if attempt == "refused":
            assert "the AI service failed" in window(world, cid)[4] and answers(world, cid) == len(ASSIGNED)
            assert world.admin.execute("SELECT count(*) FROM report WHERE cycle_id = %s", (cid,)).fetchone()[0] == 0
    assert answers(world, cid) == 0


@db
@node
def test_a_window_mail_goes_to_the_holders_and_the_admin_once(world, services, monkeypatch):
    port = SimpleNamespace(modes=("off", "allowlist", "live"), blocked_errors=(), send_errors=(), dev_env=lambda: False,
                           send=None)
    monkeypatch.setattr(wiring, "notifier", lambda: port)
    cid = real_cycle(world, monkeypatch)
    services().run_once()
    open_window(world, cid)
    cfg = {"mode": "live", "webhook_url": "u", "secret": None, "link": "https://surveys.test/app/", "allowlist": frozenset(),
           "dev_env": False, "announce_place": ""}
    sent = []

    def send(url, payload, **kw):
        sent.append(payload)
        return SimpleNamespace(status="sent")

    with notify_conn(world.dbname) as nc:
        for _ in range(2):
            notify_sender.run_pass(nc, datetime.now(timezone.utc), cfg, send)
    rows = world.admin.execute("SELECT recipient FROM notify_outbox WHERE cycle_id = %s AND kind = 'unlock_window'",
                               (cid,)).fetchall()
    assert sorted(r[0] for r in rows) == sorted([ADMIN, *HOLDERS])
    assert world.pin[:16] not in str(sent)


@db
@node
def test_an_older_signed_and_unexpired_window_replayed_is_refused(world, services, monkeypatch):
    cid = real_cycle(world, monkeypatch)
    service = services()
    service.run_once()
    old_id = open_window(world, cid)
    service.run_once()
    _, old = browser(world, cid, HOLDERS[0], pin=world.pin)
    assert world.boss.post(f"/app/unlock/{cid}/cancel", data={"csrf": csrf(world.boss)}).status_code == 303
    service.run_once()
    new_id = open_window(world, cid)
    service.run_once()
    assert new_id != old_id and shown_window(world, cid, HOLDERS[0]) == new_id
    out, _ = browser(world, cid, HOLDERS[0], pin=world.pin, win=old)
    assert set(out) == {"error"} and ("other" in out["error"] or "another window" in out["error"]
                                      or "не те відкрите вікно" in out["error"])
    # the same old window passes every other check: correctly signed and not expired
    alone, _ = browser(world, cid, HOLDERS[0], pin=world.pin, win=old, shownWindow=old_id)
    assert alone["windowId"] == old_id and old["expires"] > time.time()


@db
@node
def test_with_a_service_key_an_unsigned_or_wrongly_signed_window_takes_no_typed_code(world, services, monkeypatch):
    cid = real_cycle(world, monkeypatch)
    service = services()
    service.run_once()
    open_window(world, cid)
    service.run_once()
    confirm(world, cid, HOLDERS[1])  # the good window works before it is tampered with
    _, good = browser(world, cid, HOLDERS[0], pin=world.pin)
    shown = shown_window(world, cid, HOLDERS[0])
    planted = X25519PrivateKey.generate().public_key().public_bytes_raw()
    code = hashlib.sha256(planted).hexdigest()[:16]
    world.admin.execute("UPDATE unlock_window SET worker_public_key = %s, worker_signature = NULL "
                        "WHERE cycle_id = %s AND status = 'open'", (planted, cid))
    served = world.who[HOLDERS[0]].get(f"/app/unlock/{cid}/window").json()
    assert served["service_registered"] is True and "signature_b64" not in served
    for win, registered in ((served, False), ({k: v for k, v in served.items() if k != "service_registered"}, True),
                            ({**good, "signature_b64": base64.b64encode(b"\0" * 64).decode()}, True)):
        out, _ = browser(world, cid, HOLDERS[0], pin=world.pin, win=win, typedCode=code, shownWindow=shown,
                         serviceRegistered=registered)
        assert set(out) == {"error"} and ("not trusted" in out["error"] or "не можна довіряти" in out["error"])
    for lang, words in (("uk", "Цьому вікну не можна довіряти"), ("en", "This window is not trusted")):
        holder = world.who[HOLDERS[0]]
        holder.cookies.set("sv-lang", lang, path="/app")
        page = card(world, cid, holder.get("/app/unlock").text)
        holder.cookies.delete("sv-lang")
        assert words in page and "u-code" not in page and "u-file" not in page


@db
@node
def test_the_opening_page_renders_in_both_languages_with_and_without_a_service_key(world, services, monkeypatch):
    cid = real_cycle(world, monkeypatch)
    service = services()
    service.run_once()
    open_window(world, cid)
    service.run_once()

    def pages(who):
        out = {}
        for lang in ("uk", "en"):
            who.cookies.set("sv-lang", lang, path="/app")
            r = who.get("/app/unlock")
            who.cookies.delete("sv-lang")
            assert r.status_code == 200 and f'<html lang="{lang}">' in r.text
            out[lang] = card(world, cid, r.text)
        return out

    holder, boss = pages(world.who[HOLDERS[0]]), pages(world.boss)
    assert "Вікно підписане службовою програмою" in holder["uk"] and "The window is signed by the service" in holder["en"]
    assert "прибирає реєстрацію її ключа" in boss["uk"] and "removes the registration of its key" in boss["en"]
    key = world.admin.execute("SELECT public_key FROM unlock_service_key").fetchone()[0]
    service.shutdown()  # the manual way: service stopped, registration removed, a worker's unsigned key in the window
    world.admin.execute("UPDATE unlock_window SET worker_public_key = %s, worker_signature = NULL "
                        "WHERE cycle_id = %s AND status = 'open'", (X25519PrivateKey.generate().public_key().public_bytes_raw(), cid))
    world.admin.execute("DELETE FROM unlock_service_key")
    try:  # the typed code, and the operator's texts
        holder, boss = pages(world.who[HOLDERS[0]]), pages(world.boss)
        assert 'class="u-code"' in holder["uk"] and "Введіть відбиток вікна, який вам передав оператор" in holder["uk"]
        assert 'class="u-code"' in holder["en"] and "Enter the window fingerprint you got from the operator" in holder["en"]
        assert "Він друкує" not in boss["uk"] and "Службову програму розблокування запускає оператор" in boss["uk"]
        assert "The operator starts the unlock service" in boss["en"]
    finally:
        world.admin.execute("INSERT INTO unlock_service_key (public_key) VALUES (%s)", (key,))


def test_a_vacuum_report_that_cannot_be_read_marks_nothing():
    class Conn:
        broken = False

        def __init__(self, primary, detail):
            self.primary, self.detail, self.sql, self.node = primary, detail, [], 1

        def add_notice_handler(self, handler):
            self.handler = handler

        def remove_notice_handler(self, handler):
            pass

        def execute(self, sql, params=None):
            self.sql.append(sql)
            if sql.startswith("SET lc_messages"):
                raise psycopg.errors.InsufficientPrivilege("no")
            if sql.startswith("VACUUM"):
                self.node = 2
                self.handler(SimpleNamespace(message_primary=self.primary, message_detail=self.detail))
            return SimpleNamespace(fetchone=lambda: (self.node,))

    for primary, detail, result in (
            ("\u201epublic.submission\u201c: 3 entfernbare", "3 tote Zeilenversionen k\u00f6nnen noch nicht entfernt werden.", None),
            ("", None, None),
            ("x", "2 dead row versions cannot be removed yet.", False),
            ("x", "0 dead row versions cannot be removed yet.", True)):
        conn = Conn(primary, detail)
        assert unlock_service.vacuum_answers(conn, "c") is result
        assert any(s.startswith("INSERT INTO cycle_vacuumed") for s in conn.sql) is (result is True)


@db
def test_vacuum_with_messages_in_another_language(world):
    """Needs a server locale other than English (CI images often have none): skipped then."""
    admin = world.admin
    for locale in ("de_DE.UTF-8", "de_DE.utf8", "fr_FR.UTF-8", "uk_UA.UTF-8", "ru_RU.UTF-8"):
        try:
            admin.execute(f"SET lc_messages = '{locale}'")
            break
        except psycopg.errors.InvalidParameterValue:
            continue
    else:
        pytest.skip("the server has no other message language")
    admin.execute("RESET lc_messages")
    cid = admin.execute("INSERT INTO cycle (name, status) VALUES ('TEST lang', 'closed') RETURNING id::text").fetchone()[0]
    marked_row = "SELECT 1 FROM cycle_vacuumed WHERE cycle_id = %s"
    # the server speaks that language when the session starts; then the login drops to the service's role
    dsn = psycopg.conninfo.make_conninfo(world.dsn, options=f"-c lc_messages={locale} -c role=surveys_aggregate")
    with psycopg.connect(dsn, autocommit=True) as conn:
        assert unlock_service.vacuum_answers(conn, cid) is True  # the right from 0102: the report is asked in English
    assert admin.execute(marked_row, (cid,)).fetchone() is not None
    admin.execute("DELETE FROM cycle_vacuumed WHERE cycle_id = %s", (cid,))
    admin.execute("REVOKE SET ON PARAMETER lc_messages FROM surveys_aggregate")
    try:  # without the right the report stays in that language: unknown, nothing marked
        with psycopg.connect(dsn, autocommit=True) as conn:
            assert unlock_service.vacuum_answers(conn, cid) is None
        assert admin.execute(marked_row, (cid,)).fetchone() is None
    finally:
        admin.execute("GRANT SET ON PARAMETER lc_messages TO surveys_aggregate")


@db
@node
def test_the_service_leaves_test_cycles_and_unopenable_real_ones_alone(world, services, monkeypatch):
    """Last: it removes two holders from the directory copy."""
    cid = real_cycle(world, monkeypatch)
    test_cycle = world.admin.execute("INSERT INTO cycle (name, status) VALUES ('TEST x', 'closed') RETURNING id").fetchone()[0]
    world.admin.execute("INSERT INTO cycle_flushed (cycle_id) VALUES (%s)", (test_cycle,))
    service = services()
    world.admin.execute("DELETE FROM directory WHERE work_email = ANY(%s)", (HOLDERS[:2],))
    service.run_once()
    assert not marked(world, "cycle_reshuffled", test_cycle) and not marked(world, "cycle_reshuffled", cid)
    assert answers(world, cid) == len(ASSIGNED)
    assert world.admin.execute("SELECT status FROM cycle WHERE id = %s", (cid,)).fetchone()[0] == "closed"
