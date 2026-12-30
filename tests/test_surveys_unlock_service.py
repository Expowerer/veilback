"""The unlock service (jobs/unlock_service.py) and «Відкрити результати»: a closed cycle reaches its reports with no operator step.
The walks run the real service in a thread against a database named `surveys_dev` (the only name the service accepts), created and
dropped here; an existing `surveys_dev` on the scratch server is never touched (the walks skip). Needs VEILBACK_TEST_PG_ADMIN_URL."""
import contextlib
import random
import threading
import time
from datetime import date
from urllib.parse import quote, urlsplit, urlunsplit

import psycopg
import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
from starlette.middleware.sessions import SessionMiddleware

import an_admin
import test_surveys_testkeys_walk as walk
from older_cycle import decided
from test_surveys_testkeys import ADMIN_URL, MASTER, db, seats
from veilback.core import hpke, protocol, shamir
from veilback.jobs import apply_migrations, unlock_service, unlock_worker
from veilback.web import dev_fake_fill, holders, repo_cycles, repo_pulse, repo_unlock, testkeys
from veilback.web.screens import answer_form, cycle_setup, launch as launch_screen, progress, unlock as unlock_screen
from veilback.web.screens.shell import templates

DEV_URL = "postgresql://surveys_aggregate@127.0.0.1/surveys_dev"


def env_for(url=DEV_URL, **extra):
    return {"SURVEYS_AGGREGATE_DATABASE_URL": url, "SURVEYS_RUN_MODE": "dev", "SURVEYS_EXPECTED_DB": "surveys_dev", **extra}


@pytest.mark.parametrize("env, why", [
    (env_for(SURVEYS_RUN_MODE="real"), "real mode"),
    ({"SURVEYS_AGGREGATE_DATABASE_URL": DEV_URL}, "real mode"),  # unset = real
    (env_for("postgresql://a@h/surveys"), "dev / test database"),
    (env_for(SURVEYS_ENV="prod"), "dev / test database"),
    ({"SURVEYS_RUN_MODE": "dev"}, "is not set"),
])
def test_the_service_refuses_real_mode_and_any_other_database(env, why, monkeypatch, capsys):
    with pytest.raises(unlock_service.Refused, match=why):
        unlock_service.check_environment(env)
    monkeypatch.setattr(unlock_service.os, "environ", env)
    monkeypatch.setattr(unlock_service, "serve", lambda *a, **k: pytest.fail("served"))
    monkeypatch.setattr(unlock_service.signal, "signal", lambda *a: None)
    assert unlock_service.main([]) == 2
    assert "refused" in capsys.readouterr().err


def test_the_healthcheck_reads_the_heartbeat_file(tmp_path, monkeypatch):
    path = str(tmp_path / "beat")
    monkeypatch.setenv("SURVEYS_UNLOCK_HEARTBEAT", path)
    assert unlock_service.main(["--healthcheck"]) == 1  # no pass yet
    unlock_service.beat(path)
    assert unlock_service.main(["--healthcheck"]) == 0
    assert unlock_service.main(["--healthcheck", "--max-age", "-1"]) == 1


# --- the walks
def role_url(role):
    parts = urlsplit(ADMIN_URL)
    query = "options=" + quote(f"-c role={role}")
    return urlunsplit((parts.scheme, parts.netloc, "/surveys_dev", query, ""))


@pytest.fixture()
def dev(monkeypatch):
    monkeypatch.setenv("SURVEYS_EXPECTED_DB", "surveys_dev")
    with psycopg.connect(ADMIN_URL, autocommit=True) as c:
        if c.execute("SELECT 1 FROM pg_database WHERE datname = 'surveys_dev'").fetchone():
            pytest.skip("a surveys_dev database exists on this server: not touching it")
        c.execute("CREATE DATABASE surveys_dev")
    try:
        dsn = psycopg.conninfo.make_conninfo(ADMIN_URL, dbname="surveys_dev")
        with psycopg.connect(dsn, autocommit=True) as admin:
            for f in sorted((f for f in apply_migrations.MIGRATIONS.iterdir() if f.name.endswith(".sql")), key=lambda f: f.name):
                with admin.transaction():
                    admin.execute("SELECT set_config('surveys.protocol_namespace', %s, true)", (protocol.namespace(),))
                    admin.execute(f.read_text(encoding="utf-8"))
            with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as web:
                web.execute("SET ROLE surveys_web")
                yield admin, web
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as c:
            c.execute("DROP DATABASE IF EXISTS surveys_dev WITH (FORCE)")


class running:
    """The real service loop in a thread, stopped the way SIGTERM stops it (the event)."""

    def __init__(self, **kwargs):
        self.stop = threading.Event()
        env = env_for(role_url("surveys_aggregate"), SURVEYS_UNLOCK_HEARTBEAT=kwargs.pop("heartbeat"))
        self.thread = threading.Thread(target=unlock_service.serve, args=(env, self.stop),
                                       kwargs={"poll": 0.2, **kwargs}, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join(20)
        assert not self.thread.is_alive()


def until(check, seconds=40):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return
        time.sleep(0.2)
    pytest.fail("timed out")


def make_app(web, wait_seconds=30.0):
    class Repo:
        def get_scopes(self, conn, email):
            if email == walk.ADMIN:
                return {"surveys_admin", "surveys_hr"}
            return {"surveys_key_holder"} if email.startswith("h") else set()

    def me(request: Request):
        if not request.headers.get("x-user"):
            raise HTTPException(status_code=401)
        return request.headers["x-user"]

    app = FastAPI()
    app.state.manual_scores = True  # SURVEYS_MANUAL_SCORES=1: the next step names the calibration tab
    app.add_middleware(SessionMiddleware, secret_key="s" * 32)
    get_conn = lambda: web  # noqa: E731
    cycle_setup.register(app, Repo(), repo_cycles, get_conn, me, False, dev_launch=True)
    launch_screen.register(app, Repo(), get_conn, me, False, MASTER, bits=1024, dev_launch=True, test_keys=True,
                           connect=lambda: contextlib.nullcontext(web))
    unlock_screen.register(app, Repo(), get_conn, me, False, dev_launch=True, test_keys=True, master_key=MASTER,
                           wait_seconds=wait_seconds)
    answer_form.register(app, get_conn, me, templates, False, "form-secret", dev_launch=True)
    progress.register(app, Repo(), get_conn, me, MASTER, True)
    return TestClient(app, follow_redirects=False)


def answered_and_closed(admin, web, client, monkeypatch, cid):
    """Real encrypted answers through the relay, the admin's close, the relay's close flush."""
    app, batcher, pool = walk.relay_for("surveys_dev", monkeypatch)
    rng = random.Random(7)
    with TestClient(app) as rc:
        ctx = dev_fake_fill.load_context(web, cid)
        for reviewer, role in [(walk.ANN, "self"), *[(p, "peer") for p in walk.PEERS]]:
            assert dev_fake_fill.fill_one(web, ctx, MASTER, cid, {"reviewer": reviewer, "reviewee": walk.ANN, "role": role},
                                          0.0, rng, post=lambda b: rc.post("/b/submit", content=b).json()["status"]) == "stored"
        assert client.post(f"/app/admin/cycles/{cid}/close", headers=walk.as_(walk.ADMIN)).status_code == 303
        early = client.get("/app/unlock", headers=walk.as_(walk.ADMIN)).text  # before the relay's flush
        assert "останні відповіді ще передаються" in early and 'http-equiv="refresh"' in early
        batcher.flush_cycle(str(cid))
    pool.close()


def assert_opened(admin, client, cid):
    until(lambda: admin.execute("SELECT 1 FROM unlock_window WHERE cycle_id = %s AND status = 'done'", (cid,)).fetchone())
    assert admin.execute("SELECT received, rejected, destroyed FROM published_counts WHERE cycle_id = %s",
                         (cid,)).fetchone() == (4, 0, 4)
    assert admin.execute("SELECT count(*) FROM report WHERE cycle_id = %s", (cid,)).fetchone()[0] >= 1
    assert admin.execute("SELECT count(*) FROM submission WHERE cycle_id = %s", (cid,)).fetchone()[0] == 0  # raw answers gone
    page = client.get("/app/unlock", headers=walk.as_(walk.ADMIN)).text
    assert "Результати відкрито" in page and f"/app/results?tab=cal&amp;cycle={cid}" in page
    assert "http-equiv" not in page
    progress = client.get(f"/app/admin/progress/{cid}", headers=walk.as_(walk.ADMIN)).text  # opened: the next action moved on
    assert 'data-code="open_results"' not in progress and f"/app/admin/cycles/{cid}/reports" in progress


@db
def test_system_keys_one_press_opens_the_results_with_the_service_running(dev, monkeypatch, tmp_path, capsys):
    admin, web = dev
    client = make_app(web)
    cid = walk.seed_cycle(admin, "walk")
    decided(admin, cid)
    assert client.post(f"/app/admin/cycles/{cid}/launch", data={"test_keys": "1"},
                       headers=walk.as_(walk.ADMIN)).status_code == 303
    with running(heartbeat=str(tmp_path / "beat")):
        answered_and_closed(admin, web, client, monkeypatch, cid)
        ready = client.get("/app/unlock", headers=walk.as_(walk.ADMIN)).text
        assert ready.count("Відкрити результати</button>") == 1 and "/open" not in ready and "Очікує службового" not in ready
        assert client.post(f"/app/unlock/{cid}/test-keys", headers=walk.as_(walk.ADMIN)).status_code == 303  # ONE press
        assert_opened(admin, client, cid)
        # a second press on an opened cycle changes nothing
        assert client.post(f"/app/unlock/{cid}/test-keys", headers=walk.as_(walk.ADMIN)).status_code == 303
    assert unlock_service.healthy(str(tmp_path / "beat"), 60)
    out = capsys.readouterr().out
    assert "answers reshuffled" in out and "done" in out and walk.ANN not in out and "fps1:" not in out


@db
def test_without_a_service_the_press_says_so_and_pressing_again_continues(dev, monkeypatch, tmp_path):
    admin, web = dev
    client = make_app(web, wait_seconds=0.0)
    cid = walk.seed_cycle(admin, "walk")
    decided(admin, cid)
    client.post(f"/app/admin/cycles/{cid}/launch", data={"test_keys": "1"}, headers=walk.as_(walk.ADMIN))
    r = client.post(f"/app/unlock/{cid}/test-keys", headers=walk.as_(walk.ADMIN))  # still launched
    assert r.status_code == 409 and unlock_screen.NOT_CLOSED in r.text
    answered_and_closed(admin, web, client, monkeypatch, cid)
    r = client.post(f"/app/unlock/{cid}/test-keys", headers=walk.as_(walk.ADMIN))
    assert r.status_code == 503 and unlock_screen.NO_WORKER in r.text and "Відкрити результати</button>" in r.text
    assert "http-equiv" not in r.text  # the message stays on the screen
    with running(heartbeat=str(tmp_path / "beat")):
        until(lambda: admin.execute("SELECT 1 FROM cycle_reshuffled WHERE cycle_id = %s", (cid,)).fetchone())
        again = make_app(web)
        assert again.post(f"/app/unlock/{cid}/test-keys", headers=walk.as_(walk.ADMIN)).status_code == 303
        assert_opened(admin, again, cid)


def holder_confirms(web, cid, email, private, idx):
    """What static/js/unlock.js does in the holder's browser."""
    w = repo_unlock.holder_window_data(web, cid, email)
    share = hpke.unwrap_share(private, str(cid), idx, bytes(w["wrapped"]))
    sealed = hpke.seal_unlock_share(bytes(w["worker_public_key"]), str(cid), str(w["window_id"]), idx, share)
    repo_unlock.add_share(web, cid, w["window_id"], email, sealed)


@db
def test_two_human_holders_on_the_dev_flag(dev, monkeypatch, tmp_path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    admin, web = dev
    client = make_app(web)
    cid = walk.seed_cycle(admin, "walk")
    people = []
    for i, email in enumerate(("h1@x.test", "h2@x.test"), 1):
        admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, %s, %s)", (email, email, "pk-" + email))
        key = X25519PrivateKey.generate()
        private = key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
        pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        people.append((email, private, pub, i))
    rows = [{"email": e, "public_key": pub, "fingerprint": __import__("hashlib").sha256(pub).hexdigest()} for e, _, pub, _ in people]
    decided(admin, cid)
    holders.launch(web, cid, walk.ADMIN, rows, MASTER, 1024, holders.build_keys(cid, rows))
    with running(heartbeat=str(tmp_path / "beat"), third_wait=0.0):
        answered_and_closed(admin, web, client, monkeypatch, cid)
        until(lambda: admin.execute("SELECT 1 FROM cycle_reshuffled WHERE cycle_id = %s", (cid,)).fetchone())
        assert client.post(f"/app/unlock/{cid}/open", headers=walk.as_(walk.ADMIN)).status_code == 303
        until(lambda: admin.execute("SELECT worker_public_key FROM unlock_window WHERE cycle_id = %s", (cid,)).fetchone()[0])
        fp = admin.execute("SELECT worker_fingerprint FROM unlock_window WHERE cycle_id = %s", (cid,)).fetchone()[0]
        page = client.get("/app/unlock", headers=walk.as_(walk.ADMIN)).text
        assert shamir.display_fingerprint(fp) in page and "Очікуємо на тримачів ключа" in page and 'http-equiv="refresh"' in page
        assert "Відкрити результати</button>" not in page and "unlock_worker --window" not in page
        own = client.get("/app/unlock", headers=walk.as_("h1@x.test")).text
        assert "Відбиток вікна" in own and "http-equiv" not in own and shamir.display_fingerprint(fp) not in own
        for email, private, _, idx in people:
            holder_confirms(web, cid, email, private, idx)
        assert_opened(admin, client, cid)


@db
def test_two_services_share_the_work_and_a_stop_withdraws_the_key(dev):
    admin, web = dev
    for e in [walk.ADMIN, "a@x.test", "b@x.test"]:
        admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, %s, %s)", (e, e, "pk-" + e))
    cid = admin.execute("INSERT INTO cycle (name) VALUES ('walk') RETURNING id").fetchone()[0]
    seats(admin, cid, ["a@x.test", "b@x.test"])
    for s in ("launched", "closed"):
        admin.execute("UPDATE cycle SET status = %s WHERE id = %s", (s, cid))
    admin.execute("INSERT INTO cycle_flushed (cycle_id) VALUES (%s)", (cid,))
    env = env_for(role_url("surveys_aggregate"))
    with unlock_service.connect(env) as a, unlock_service.connect(env) as b:
        first, second = unlock_service.Service(a, env), unlock_service.Service(b, env)
        first.run_once()
        second.run_once()  # the reshuffle is already done: no error stops it
        repo_unlock.open_window(web, cid, walk.ADMIN)
        first.run_once()
        key = admin.execute("SELECT worker_public_key FROM unlock_window").fetchone()[0]
        second.run_once()
        assert len(first.held) == 1 and not second.held
        assert admin.execute("SELECT worker_public_key FROM unlock_window").fetchone()[0] == key
        first.shutdown()
        assert admin.execute("SELECT status, worker_public_key FROM unlock_window").fetchone() == ("open", None)
        second.run_once()
        assert len(second.held) == 1
        second.shutdown()


@db
def test_a_hand_started_worker_leaves_a_served_window_alone(dev, monkeypatch):
    admin, web = dev
    cid = walk.seed_cycle(admin, "walk")
    for s in ("launched", "closed"):
        admin.execute("UPDATE cycle SET status = %s WHERE id = %s", (s, cid))
    admin.execute("INSERT INTO cycle_flushed (cycle_id) VALUES (%s)", (cid,))
    admin.execute("INSERT INTO cycle_reshuffled (cycle_id) VALUES (%s)", (cid,))
    wid = str(repo_unlock.open_window(web, cid, walk.ADMIN))
    env = env_for(role_url("surveys_aggregate"))
    with unlock_service.connect(env) as conn:
        assert unlock_worker.claim(conn, wid)
        monkeypatch.setenv("SURVEYS_AGGREGATE_DATABASE_URL", env["SURVEYS_AGGREGATE_DATABASE_URL"])
        monkeypatch.setenv("SURVEYS_RUN_MODE", "dev")
        assert unlock_worker.main(["--window", wid]) == unlock_worker.EXIT_CLOSED
        assert admin.execute("SELECT worker_public_key FROM unlock_window").fetchone()[0] is None


@db
def test_a_pulse_wave_opens_with_one_press(dev, tmp_path):
    admin, web = dev
    client = make_app(web)
    for e in [walk.ADMIN, *(f"w{i}@x.test" for i in range(12))]:
        admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, %s, %s)", (e, e, "pk-" + e))
    an_admin.make(admin, walk.ADMIN)
    admin.execute("INSERT INTO directory_grant (email, scope, person_key) SELECT email, 'surveys_pulse', person_key "
                  "FROM directory_grant WHERE email = %s AND scope = 'surveys_admin'", (walk.ADMIN,))
    sid = repo_pulse.create_series(web, "S", "enps", walk.ADMIN)
    cid = str(repo_pulse.draft_wave(web, sid, "wave", date(2099, 1, 5), actor=walk.ADMIN))
    testkeys.launch_wave(web, cid, walk.ADMIN, MASTER, 1024, repo_pulse.launch_wave)
    admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
    admin.execute("INSERT INTO cycle_flushed (cycle_id) VALUES (%s)", (cid,))
    with running(heartbeat=str(tmp_path / "beat")):
        assert client.post(f"/app/unlock/{cid}/test-keys", headers=walk.as_(walk.ADMIN)).status_code == 303
        until(lambda: admin.execute("SELECT 1 FROM unlock_window WHERE cycle_id = %s AND status = 'done'", (cid,)).fetchone())
    assert admin.execute("SELECT status FROM cycle WHERE id = %s", (cid,)).fetchone()[0] == "abandoned"  # nobody answered
    assert f"/app/pulse/waves/{cid}" in client.get("/app/unlock", headers=walk.as_(walk.ADMIN)).text


@db
def test_real_mode_keeps_the_operator_step_and_the_service_leaves_a_real_cycle_alone(dev):
    admin, web = dev
    admin.execute("SET session_replication_role = replica")  # a closed real cycle without walking the real launch checks
    cid = admin.execute("INSERT INTO cycle (name, real_run, status) VALUES ('real', true, 'closed') RETURNING id").fetchone()[0]
    admin.execute("SET session_replication_role = DEFAULT")
    an_admin.make(admin, walk.ADMIN)
    admin.execute("INSERT INTO cycle_flushed (cycle_id) VALUES (%s)", (cid,))

    class Repo:
        def get_scopes(self, conn, email):
            return {"surveys_admin"}

    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="s" * 32)
    unlock_screen.register(app, Repo(), lambda: web, lambda: walk.ADMIN, False, test_keys=True, master_key=MASTER)  # real mode
    client = TestClient(app, follow_redirects=False)
    page = client.get("/app/unlock").text
    assert "Результати ще готуються" in page and "http-equiv" not in page and "Відкрити результати</button>" not in page
    assert client.post(f"/app/unlock/{cid}/test-keys").status_code == 409
    env = env_for(role_url("surveys_aggregate"))
    with unlock_service.connect(env) as conn:
        unlock_service.Service(conn, env).run_once()
    assert not admin.execute("SELECT 1 FROM cycle_reshuffled WHERE cycle_id = %s", (cid,)).fetchone()
