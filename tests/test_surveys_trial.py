"""The trial cycle on yourself (0231, 0232; docs/test-mode.md): the whole path on the real web app in REAL run mode (no
test or dev setting), the relay over HTTP and the real unlock service, then the refused paths. Needs
VEILBACK_TEST_PG_ADMIN_URL for everything but the first three tests."""
import base64
import difflib
import json
import random
import re
import uuid
import urllib.request

import psycopg
import pytest
from cryptography.hazmat.primitives import serialization

from test_pulse_migrations import ADMIN_URL, admin, dbname  # noqa: F401  (fixtures)
from test_surveys_people import app_on, post, relay_for, served, signed
from test_surveys_setup015 import released_report
from veilback.core import blind_ballot, notify, trial
from veilback.core.answer_schema import SALT_BYTES, SCHEMA_VERSION, pad_plaintext
from veilback.core.hpke import encrypt_answer
from veilback.jobs import notify_sender, unlock_service
from veilback.web import launch_jobs, repo_nominate
from veilback.web.screens import answer_form
from veilback.web.settings import load_settings

OWN, OTHER, HR = "trial-owner@x.test", "trial-other@x.test", "trial-hr@x.test"
BOSS = "trial-boss@x.test"  # the owner's manager in the directory: not even they see the trial
PEOPLE = ((OWN, "Ярина Приклад", "surveys_admin"), (OTHER, "Остап Приклад", "surveys_admin"),
          (HR, "Надія Приклад", "surveys_hr"), (BOSS, "Богдан Приклад", "surveys_exec"))
# every page that lists or counts cycles and people, as who reads it
LISTS = ((OWN, "/app/admin/cycles"), (OTHER, "/app/admin/cycles"), (OTHER, "/app/admin/progress"), (HR, "/app/admin/progress"),
         (HR, "/app/results"), (HR, "/app/heatmap"), (HR, "/app/reports"), (HR, "/app/admin/support"),
         (OWN, "/app/unlock"), (HR, "/app/trust"), (OWN, "/app/system"), (OWN, "/app/admin/employees"),
         (BOSS, "/app/team"), (BOSS, "/app/reports"), (BOSS, "/app/"), (OWN, "/app/nominate"),
         (HR, "/app/results?tab=rel"), (OWN, "/app/admin/groups"))


def test_a_made_up_person_is_an_address_of_the_reserved_domain():
    assert all(trial.made_up(a) for a in trial.NAMES) and not trial.made_up(OWN)
    assert len(trial.PEERS) >= trial.MIN_PEERS == 3


@pytest.mark.parametrize("path, allowed", [
    ("/app/admin/trial/{cycle_id}/{step}", True), ("/app/reports/{cycle_id}/{report_key}", True),
    ("/app/cycles/{cycle_id}/ballots", True), ("/app/reviews/{cycle_id}/hpke-key", True),
    ("/app/reports/{cycle_id}/{report_key}/share", False), ("/app/admin/cycles/{cycle_id}", False),
    ("/app/admin/manage/{cycle_id}/rename", False), ("/app/unlock/{cycle_id}/open", False), ("/app/results", False),
    ("/app/nominate/add", False)])
def test_a_trial_is_reached_through_its_own_pages_only(path, allowed):
    assert trial.route_allowed(path) is allowed


@pytest.mark.parametrize("args, stage", [
    (("draft", False, 0, 0, 0), "peers"), (("draft", True, 0, 0, 0), "launch"), (("launched", True, 0, 0, 0), "answer"),
    (("closed", True, 0, 0, 0), "open"), (("closed", True, 1, 1, 1), "check"), (("closed", True, 1, 0, 1), "publish"),
    (("released", True, 1, 0, 0), "read")])
def test_the_next_step(args, stage):
    assert trial.stage(*args) == stage


def test_the_trial_is_off_unless_its_own_setting_says_so():
    base = {"SURVEYS_WEB_DATABASE_URL": "postgresql://w@h/surveys", "SURVEYS_SESSION_SECRET": "s" * 32,
            "SURVEYS_BASE_URL": "https://x", "SURVEYS_ENTRA_TENANT_ID": str(uuid.uuid4()), "SURVEYS_ENTRA_CLIENT_ID": "c",
            "SURVEYS_ENTRA_CLIENT_SECRET": "s", "SURVEYS_MASTER_KEY": "m" * 32}
    assert not load_settings(base).trial and not load_settings({**base, "SURVEYS_TRIAL": "0"}).trial
    on = load_settings({**base, "SURVEYS_TRIAL": "1"})  # real run mode, and it switches nothing else on
    assert on.trial and not (on.test_keys or on.test_fill or on.test_mode or on.dev_test_launch or on.impersonation)
    with pytest.raises(RuntimeError, match="SURVEYS_MASTER_KEY"):
        load_settings({**base, "SURVEYS_TRIAL": "1", "SURVEYS_MASTER_KEY": ""})


@pytest.fixture(scope="module")
def company(admin):  # noqa: F811
    for n, (email, name, scope) in enumerate(PEOPLE):
        admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, %s, %s)", (email, name, f"k{n}"))
        admin.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, %s, %s)", (email, scope, f"k{n}"))
    admin.execute("UPDATE directory SET manager_email = %s WHERE work_email = %s", (BOSS, OWN))
    admin.execute("INSERT INTO sync_status (sync_type, last_success_at) VALUES ('directory', now()), ('grants', now()) "
                  "ON CONFLICT (sync_type) DO UPDATE SET last_success_at = now()")
    return admin


@pytest.fixture
def app(company, dbname, monkeypatch):  # noqa: F811
    monkeypatch.setattr(launch_jobs, "WAIT_SECONDS", 90.0)
    relay_app, batcher, _ = relay_for(dbname, monkeypatch)
    with served(relay_app) as url:
        monkeypatch.setenv("SURVEYS_RELAY_URL", url)
        application = app_on(dbname, trial=True)
        application.state.relay_url, application.state.batcher = url, batcher
        yield application


def scalar(conn, sql, *params):
    return conn.execute(sql, params).fetchone()[0]


def shown(clients) -> dict:
    """What the lists and figures say, without the parts that differ between any two requests."""
    out = {}
    for who, url in LISTS:
        r = clients[who].get(url)
        text = re.sub(r'name="csrf" value="[^"]*"|integrity="[^"]*"|bw-[0-9a-f]{6}', "", r.text)
        text = re.sub(r"\d+ хв тому", "", text)  # the age of the synced copies moves with the clock
        text = re.sub(r"час відповіді \d+ мс", "", text)
        out[(who, url)] = (r.status_code, re.sub(r"\s+", " ", r.headers.get("location", "") + text.split("<main", 1)[-1]))
    return out


def same(now, then, but=()) -> None:
    """Every page of `then` reads as it did; the failure names what changed."""
    for key in then:
        if key not in but:
            changed = [x for x in difflib.ndiff(then[key][1].split("<"), now[key][1].split("<")) if x[0] in "+-"]
            assert (now[key][0], changed) == (then[key][0], []), (key, changed[:8])


def letters(dbname):  # noqa: F811
    """One pass of the sender's queue as its own role; returns what is in the outbox."""
    dsn = psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname, options="-c role=surveys_notify")
    from psycopg.rows import dict_row
    from datetime import datetime, timezone
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as conn:
        notify_sender.queue_events(conn, datetime.now(timezone.utc))
        return conn.execute("SELECT kind, cycle_id, recipient FROM notify_outbox ORDER BY 1, 2, 3").fetchall()


def answer_own_form(client, admin, cid, relay_url):  # noqa: F811
    """What the browser does: the form page, the keys, a blind ballot, the encrypted answer to the relay, the done flag."""
    rng = random.Random(1)
    page = client.get(answer_form.form_href(cid, "self", OWN))
    assert page.status_code == 200 and 'id="trial-line"' in page.text
    assert 'data-code-link="1"' in page.text  # real mode, and yet: a trial has no holders to publish a code
    keys = client.get(f"/app/cycles/{cid}/keys").json()["keys"]
    hpke = base64.b64decode(client.get(f"/app/reviews/{cid}/hpke-key").json()["public_key"])
    pk = serialization.load_der_public_key(base64.b64decode(next(k["public_key"] for k in keys if k["role"] == "self")))
    ballot = blind_ballot.blind(pk, blind_ballot.prepare(blind_ballot.ballot_message(str(cid), OWN, "self")),
                                blind_ballot.ballot_info(str(cid), OWN, "self"))
    signed_ballot = client.post(f"/app/cycles/{cid}/ballots", headers={"x-csrf-token": client.token}, content=json.dumps(
        {"reviewee": OWN, "role": "self", "blinded": base64.b64encode(ballot.blinded_msg).decode()}))
    assert signed_ballot.status_code == 200, signed_ballot.text
    sig = blind_ballot.finalize(pk, ballot, base64.b64decode(signed_ballot.text))
    salt = base64.b64encode(rng.randbytes(SALT_BYTES)).decode()
    answers = [{"q": r[0], "score": 4} for r in admin.execute(
        "SELECT question_id FROM cycle_question WHERE cycle_id = %s ORDER BY position", (cid,)).fetchall()]
    plain = json.dumps({"v": SCHEMA_VERSION, "reviewee": OWN, "role": "self", "salt": salt, "attempt": 0, "answers": answers})
    body = json.dumps({"cycle_id": str(cid), "reviewee": OWN, "role": "self", "salt": salt,
                       "message": base64.b64encode(ballot.message).decode(), "signature": base64.b64encode(sig).decode(),
                       "ciphertext": base64.b64encode(encrypt_answer(hpke, str(cid), pad_plaintext(plain.encode()))).decode()})
    req = urllib.request.Request(relay_url, data=body.encode(), headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        assert json.loads(resp.read())["status"] == "stored"
    done = client.post(f"/app/cycles/{cid}/done", data={"csrf": client.token, "reviewee": OWN, "role": "self"})
    assert done.status_code == 303, done.text


@pytest.fixture
def unlock(company, dbname, tmp_path):  # noqa: F811
    """The unlock service of a REAL installation: signed window keys, real cycles, and trials."""
    key = tmp_path / "unlock.pem"
    unlock_service.make_key(str(key))
    public = unlock_service.window_sign.public_bytes(unlock_service.load_signing_key(
        {unlock_service.ENV_SIGNING_KEY: str(key)}))
    company.execute("INSERT INTO unlock_service_key (public_key) VALUES (%s) ON CONFLICT (one) DO UPDATE "
                    "SET public_key = excluded.public_key", (public,))
    conn = psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname, options="-c role=surveys_aggregate"),
                           autocommit=True)
    service = unlock_service.Service(conn, {"SURVEYS_RUN_MODE": "real", unlock_service.ENV_SIGNING_KEY: str(key),
                                            "SURVEYS_AGGREGATE_DATABASE_URL": "unused"}, third_wait=0)
    yield service
    service.shutdown()
    conn.close()


def test_the_whole_path_alone_and_nothing_else_moves(company, app, unlock, dbname):  # noqa: F811
    db = company
    assert app.state.run_mode == "real" and not app.state.test_keys
    y, other, hr, boss = (signed(app, who) for who in (OWN, OTHER, HR, BOSS))
    off_app = app_on(dbname)  # the setting at its default
    off, off_hr = signed(off_app, OWN), signed(off_app, HR)
    # a finished cycle of the company, with the owner's published report: the figures that must not move
    old = scalar(db, "INSERT INTO cycle (name, created_by, launched_at) VALUES ('Осінь', 'k0', now() - interval '90 days') "
                     "RETURNING id")
    db.execute("INSERT INTO cycle_question (cycle_id, position, question_id, text, has_comment, competency, scored) "
               "VALUES (%s, 1, 'q1', 'Старе питання', false, 'Співпраця', true)", (old,))
    db.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved, done) "
               "VALUES (%s, %s, %s, 'self', true, true)", (old, OWN, OWN))
    released_report(db, old, OWN, "k0", "k3")
    # an ordinary draft beside it, with the owner to be reviewed: its questions serve the trial, and its peers proposals
    draft = scalar(db, "INSERT INTO cycle (name, created_by) VALUES ('Весна', 'k0') RETURNING id")
    db.execute("INSERT INTO cycle_question (cycle_id, position, question_id, text, has_comment, competency, scored) "
               "VALUES (%s, 1, 'q1', 'Питання чернетки', true, 'Співпраця', true)", (draft,))
    db.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, 'self', true)",
               (draft, OWN, OWN))
    clients = {OWN: y, OTHER: other, HR: hr, BOSS: boss}
    mail = letters(dbname)  # first: the queue shows on «Система»
    before = shown(clients)
    assert {k for k, v in before.items() if v[0] not in (200, 303)} == set(), {k: v[0] for k, v in before.items()}

    assert 'id="to-trial"' not in off.get("/app/admin/cycles").text
    for client in (off, off_hr):
        assert client.get("/app/admin/trial").status_code == 404
        assert post(client, "/app/admin/trial", draft="").status_code == 404
        assert client.get(f"/app/admin/trial/{uuid.uuid4()}").status_code == 404
    assert scalar(db, "SELECT count(*) FROM cycle WHERE trial_owner IS NOT NULL") == 0

    assert 'id="to-trial"' in y.get("/app/admin/cycles").text
    assert hr.get("/app/admin/trial").status_code == 403  # the administrator right only
    assert 'id="trial-start"' in y.get("/app/admin/trial").text
    assert post(y, "/app/admin/trial", draft=str(uuid.uuid4())).status_code == 404
    r = post(y, "/app/admin/trial", draft=str(draft))
    assert r.status_code == 303, r.text
    cid = r.headers["location"].rsplit("/", 1)[1]
    url = f"/app/admin/trial/{cid}"
    assert post(y, "/app/admin/trial", draft="").headers["location"] == url  # one at a time

    assert post(y, f"{url}/launch").status_code == 409  # the list first
    two = [a for a, _, _ in trial.PEERS][:2]
    assert post(y, f"{url}/peers", peer=two).status_code == 400
    assert post(y, f"{url}/peers", peer=[a for a, _, _ in trial.PEERS][:3]).status_code == 303
    launched = post(y, f"{url}/launch")
    assert launched.status_code == 303, launched.text
    assert db.execute("SELECT status, test_keys, real_run FROM cycle WHERE id = %s", (cid,)).fetchone() == ("launched", True, False)
    # under the new rules, and yet: no approving owner, no HR list, no recipients were asked for
    assert db.execute("SELECT owner_rules, access_confirmed_at FROM cycle WHERE id = %s", (cid,)).fetchone() == (True, None)
    for table in ("cycle_hr_viewer", "manager_recipient_choice", "report_recipient"):
        assert scalar(db, f"SELECT count(*) FROM {table} WHERE cycle_id = %s", cid) == 0, table

    collecting = shown(clients)  # a launched trial is nobody's collecting cycle: the same pages, the owner's home aside
    same(collecting, before, but=((OWN, "/app/admin/cycles"),))
    reviews = y.get("/app/reviews").text
    assert 'id="trial-line"' in reviews and "#k=" in reviews  # the code comes with the link, also in real mode
    app.state.trial_open_wait = 0  # no service waits beside the test: the opening is stepped below
    answer_own_form(y, db, cid, app.state.relay_url)
    r = post(y, f"{url}/fill")
    assert r.status_code == 303, r.text
    assert scalar(db, "SELECT count(*) FROM participant WHERE cycle_id = %s AND done", cid) == 5
    assert post(y, f"{url}/close").status_code == 303
    app.state.batcher.flush_cycle(cid)  # the relay does this by itself on its own timer

    for _ in range(40):
        unlock.run_once()
        if scalar(db, "SELECT count(*) FROM report WHERE cycle_id = %s", cid):
            break
        page = y.get(url).text
        if 'id="trial-open"' in page:
            assert post(y, f"{url}/open").status_code == 303
    assert scalar(db, "SELECT count(*) FROM report WHERE cycle_id = %s", cid) == 1
    assert y.get(f"/app/reports/{cid}/{OWN}").status_code != 200  # not before the check and publication
    assert "Пробний цикл" not in hr.get("/app/heatmap").text + hr.get("/app/results").text  # closed, not yet published
    assert post(y, f"{url}/check").status_code == 303
    assert post(y, f"{url}/publish").status_code == 303
    assert scalar(db, "SELECT status FROM cycle WHERE id = %s", cid) == "released"
    assert 'id="trial-report"' in y.get(url).text
    report = y.get(f"/app/reports/{cid}/{OWN}")
    assert report.status_code == 200 and 'id="trial-line"' in report.text, report.text[-2000:]
    assert "Питання чернетки" in report.text
    assert db.execute("SELECT has_comment FROM cycle_question WHERE cycle_id = %s", (cid,)).fetchall() == [(False,)]
    assert y.post(f"/app/reports/{cid}/{OWN}/ack", data={"csrf": y.token}).status_code == 303
    assert 'id="one-to-one"' in report.text  # the 1-2-1 block, although the made-up manager is nobody
    assert post(y, f"/app/reports/{cid}/{OWN}/meeting-confirm").status_code == 303
    assert scalar(db, "SELECT count(*) FROM one_to_one WHERE cycle_id = %s AND confirmed_at IS NOT NULL", cid) == 1

    # nobody else: an administrator of other cycles, and HR whatever their right
    for client, path in ((other, url), (other, f"/app/reports/{cid}/{OWN}"), (hr, f"/app/reports/{cid}/{OWN}"),
                         (other, f"/app/admin/cycles/{cid}"), (hr, f"/app/results?cycle={cid}"),
                         (hr, f"/app/admin/progress/{cid}"), (y, f"/app/admin/cycles/{cid}"),
                         (y, f"/app/admin/cycles/{cid}/launch"), (y, f"/app/admin/manage/{cid}")):
        assert client.get(path).status_code == 404, path
    assert post(other, f"{url}/remove").status_code == 404
    assert post(y, f"/app/reports/{cid}/{OWN}/share", person=OTHER).status_code == 404

    # with the trial there: the same lists, figures and letters as without it
    after = shown(clients)
    same(after, before)
    assert letters(dbname) == mail
    for real in (False, True):  # the newer finished trial is nobody's "last cycle": the company's still is
        assert db.execute("SELECT (" + repo_nominate.LAST_CYCLE + ") FROM participant s WHERE s.cycle_id = %(c)s",
                          {"real": real, "c": draft, "actor": OWN}).fetchall() == [(None if real else old,)]

    # switched off with a trial there: nothing moves it on, and it can still be removed
    page = off.get("/app/admin/trial")
    assert page.status_code == 303 and page.headers["location"] == url
    page = off.get(url)
    assert page.status_code == 200 and 'id="trial-off"' in page.text and 'id="trial-remove"' in page.text
    assert 'id="trial-report"' not in page.text
    assert post(off, "/app/admin/trial", draft="").status_code == 404
    for name in ("peers", "launch", "fill", "close", "open", "check", "publish"):
        assert post(off, f"{url}/{name}").status_code == 404, name
    assert off_hr.get(url).status_code == 404

    assert post(off, f"{url}/remove").status_code == 303
    assert off.get("/app/admin/trial").status_code == 404
    left = [t for (t,) in db.execute("SELECT table_name FROM information_schema.columns c JOIN information_schema.tables "
                                     "t USING (table_schema, table_name) WHERE table_schema = 'public' "
                                     "AND column_name = 'cycle_id' AND table_type = 'BASE TABLE'").fetchall()
            if scalar(db, f"SELECT count(*) FROM {t} WHERE cycle_id = %s", cid)]
    assert left == [] and scalar(db, "SELECT count(*) FROM cycle WHERE id = %s", cid) == 0


def refused(conn, sql, *params):
    with pytest.raises(psycopg.errors.DatabaseError):
        with conn.transaction():
            conn.execute(sql, params)


def test_the_database_keeps_made_up_people_in_their_trial(company):
    db = company
    db.execute("SELECT trial_erase(id) FROM cycle WHERE trial_owner IS NOT NULL")
    with pytest.raises(psycopg.errors.RaiseException, match="switched off"):  # nobody said the setting is on
        db.execute("INSERT INTO cycle (name, trial_owner, trial_started) VALUES ('t', 'k0', now())")
    db.execute("SELECT set_config('surveys.trial', 'on', false)")
    add = ("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, %s, true)")
    real = scalar(db, "INSERT INTO cycle (name) VALUES ('2027') RETURNING id")
    mine = scalar(db, "INSERT INTO cycle (name, trial_owner, trial_started) VALUES ('t', 'k0', now()) RETURNING id")
    peer = trial.PEERS[0][0]
    refused(db, add, real, OWN, peer, "peer")                 # made up, in a real cycle
    refused(db, add, real, peer, OWN, "peer")
    refused(db, add, mine, OWN, OTHER, "peer")                # a second real person, in a trial
    refused(db, add, mine, OTHER, peer, "peer")
    refused(db, "INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, 'x', 'kx')", peer)
    refused(db, "UPDATE cycle SET trial_owner = 'k0', trial_started = now() WHERE id = %s", real)
    refused(db, "UPDATE cycle SET trial_owner = NULL, trial_started = NULL WHERE id = %s", mine)
    refused(db, "UPDATE cycle SET real_run = true WHERE id = %s", mine)
    refused(db, "UPDATE cycle SET status = 'launched' WHERE id = %s", mine)      # not without system keys
    refused(db, "INSERT INTO cycle_admin (cycle_id, person_key, added_by) VALUES (%s, 'k1', '')", mine)
    db.execute("INSERT INTO notify_outbox (kind, cycle_id, recipient, slot) VALUES ('launched', %s, %s, 'once')", (mine, OWN))
    assert scalar(db, "SELECT count(*) FROM notify_outbox WHERE cycle_id = %s", mine) == 0
    db.execute(add, (mine, OWN, peer, "peer"))
    db.execute("INSERT INTO report_recipient (cycle_id, reviewee, role, person_key) VALUES (%s, %s, 'manager', 'k3')",
               (mine, OWN))
    assert scalar(db, "SELECT count(*) FROM report_recipient WHERE cycle_id = %s", mine) == 0

    db.execute("SELECT purge_trial_cycles()")
    assert scalar(db, "SELECT count(*) FROM cycle WHERE id = %s", mine) == 1  # young: stays
    assert scalar(db, "SELECT remove_trial_cycle(%s, %s)", mine, OTHER) is False
    assert scalar(db, "SELECT remove_trial_cycle(%s, %s)", real, OWN) is False
    db.execute("ALTER TABLE cycle DISABLE TRIGGER cycle_trial_fixed")
    db.execute("UPDATE cycle SET trial_started = now() - interval '15 days' WHERE id = %s", (mine,))
    db.execute("ALTER TABLE cycle ENABLE TRIGGER cycle_trial_fixed")
    assert scalar(db, "SELECT purge_trial_cycles()") == 1
    assert scalar(db, "SELECT count(*) FROM participant WHERE cycle_id = %s", mine) == 0
    assert scalar(db, "SELECT count(*) FROM cycle WHERE id = %s", real) == 1
    db.execute("SELECT set_config('surveys.trial', '', false)")
