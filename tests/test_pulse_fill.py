"""The test/dev fill of a pulse wave: only for people without a ballot, through the real ballot and relay path, into
a job that accepts it unchanged. Real run mode has no route and refuses the background thread."""
import json
from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

from test_pulse_e2e import (  # noqa: F401  (module fixtures)
    ADM, MASTER, PEOPLE, SK, admin, ballot, body, close_and_run, count, dbname, env, scores, submit)
from test_pulse_migrations import ADMIN_URL
from veilback.core import blind_ballot as bb
from veilback.core.run_mode import RunModeError
from veilback.core.shamir import new_secret, public_key_fingerprint, split_secret
from veilback.web import dev_fake_fill, repo_pulse, repo_web
from veilback.web.screens import pulse_admin
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from types import SimpleNamespace

pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")


def launch_open(env, monkeypatch, name):
    """A monthly wave with the open question and the department breakdown."""
    monkeypatch.setattr(bb, "generate_keypair", lambda bits: SK)
    secret = new_secret()
    pub = X25519PrivateKey.from_private_bytes(secret).public_key().public_bytes_raw()
    keys = SimpleNamespace(hpke_public_key=pub, hpke_fingerprint=public_key_fingerprint(secret), wrapped=[])
    with env.connect("surveys_web") as c:
        sid = repo_pulse.create_series(c, name, "monthly", "ek1")
        cid = str(repo_pulse.draft_wave(c, sid, "TEST " + name, date(2099, 1, 5), open_question=True,
                                        actor=PEOPLE[0]))
        repo_pulse.launch_wave(c, cid, PEOPLE[0], [], MASTER, 1024, keys, segments=True)
    return cid, split_secret(secret)[:2]


def test_fill_leaves_real_answers_alone_and_the_job_counts_everything(env, admin, monkeypatch):  # noqa: F811
    cid, shares = launch_open(env, monkeypatch, "Fill")
    mine = ballot(env, cid, PEOPLE[0])  # PEOPLE[1] took a ballot and never sent: left alone too
    ballot(env, cid, PEOPLE[1])
    real = json.loads(body(cid, mine, scores(0)))  # a plain answer; this wave needs the frame and `text`
    with env.connect("surveys_web") as c:
        todo = dev_fake_fill.plan_wave(c, cid)
        assert sorted(p["email"] for p in todo) == PEOPLE[2:]
        sent = []

        def post(raw):
            sent.append(json.loads(raw))
            return submit(env, raw)[1]

        assert dev_fake_fill.run_wave_fill(c, MASTER, cid, todo, post=post) == {"filled": 10, "skipped": 0}
        assert dev_fake_fill.plan_wave(c, cid) == []  # a second press fills nobody
    assert len({len(s["ciphertext"]) for s in sent}) == 1 and set(sent[0]) == set(real)
    assert count(admin, "pulse_issuance", cid) == 12
    counts = close_and_run(env, cid, shares, admin)
    assert counts == {"received": 10, "rejected": 0, "destroyed": 10, "results": 1}
    with env.connect("surveys_web") as c:
        assert len(repo_pulse.open_answers(c, cid)) == 10
        assert [lab for lab, _ in repo_pulse.segment_results(c, cid)] == ["Без підрозділу"]


def app_for(env, test_mode, dev_launch):
    def get_conn():
        with env.connect("surveys_web") as c:
            yield c
    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="s" * 32)
    pulse_admin.register(app, repo_web, get_conn, lambda request=None, conn=None: PEOPLE[0], test_mode, MASTER, dev_launch, bits=512,
                         connect=lambda: env.connect("surveys_web"), test_fill=True)
    return TestClient(app, follow_redirects=False)


@pytest.mark.parametrize("test_mode,dev_launch", [(True, False), (False, True)])
def test_fill_button_and_route_in_test_and_dev(env, admin, monkeypatch, test_mode, dev_launch):  # noqa: F811
    cid, _ = launch_open(env, monkeypatch, f"Button {test_mode}")
    web = app_for(env, test_mode, dev_launch)  # human key holders: the canned texts would single out a real one
    assert "Заповнити за тих" not in web.get(f"/app/pulse/waves/{cid}").text
    assert web.post(f"/app/pulse/waves/{cid}/fake-fill").status_code == 409
    admin.execute("ALTER TABLE cycle DISABLE TRIGGER USER")  # the flag is locked after launch
    admin.execute("UPDATE cycle SET test_keys = true WHERE id = %s", (cid,))
    admin.execute("ALTER TABLE cycle ENABLE TRIGGER USER")
    started = []
    monkeypatch.setattr(dev_fake_fill, "start_background",
                        lambda connect, key, c, todo, **kw: started.append((len(todo), kw["modes"])) or True)
    web = app_for(env, test_mode, dev_launch)
    assert "Заповнити за тих, хто не відповідав" in web.get(f"/app/pulse/waves/{cid}").text
    r = web.post(f"/app/pulse/waves/{cid}/fake-fill")
    assert r.status_code == 303 and r.headers["location"].endswith("?fakefill=started")
    assert started == [(12, ("test" if test_mode else "dev",))]
    assert app_for(env, False, False).post(f"/app/pulse/waves/{cid}/fake-fill").status_code == 404
    assert "Заповнити за тих" not in app_for(env, False, False).get(f"/app/pulse/waves/{cid}").text


def test_fill_thread_refuses_a_real_process(monkeypatch):
    for name in ("SURVEYS_RUN_MODE", "SURVEYS_TEST_MODE", "SURVEYS_DEV_TEST_LAUNCH"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(RunModeError):
        dev_fake_fill.start_background(None, MASTER, "x", [], run=dev_fake_fill.run_wave_fill, modes=("test", "dev"))
    with pytest.raises(ValueError):
        dev_fake_fill.start_background(None, MASTER, "x", [], modes=("real",))
