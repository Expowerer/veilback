"""A wave that asks a part of the company (0078): the picks, the frozen audience and the threshold of 10."""
from datetime import date
from types import SimpleNamespace

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

from test_pulse_e2e import (  # noqa: F401  (module fixtures)
    MASTER, PEOPLE, SK, admin, ballot, body, close_and_run, count, dbname, env, launch, post_ballot, scores, submit)
from test_pulse_fill import app_for
from test_pulse_migrations import ADMIN_URL
from veilback.core import blind_ballot as bb
from veilback.core.shamir import new_secret, public_key_fingerprint
from veilback.jobs import notify_sender
from veilback.web import repo_manage, repo_pulse, repo_reissue, repo_web
from veilback.web.screens import reissue

pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")
DAY = date(2099, 1, 5)


@pytest.fixture(autouse=True)
def earlier_waves_out_of_the_way(admin):  # noqa: F811
    """The module shares one database: a wave of 10 people left by one test would refuse the 12 of the next (0081)."""
    yield
    with admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")  # set-up only: past the status guards
        admin.execute("UPDATE cycle SET status = 'abandoned' WHERE kind = 'pulse' AND status NOT IN ('draft', 'abandoned')")


def launch_of(env, monkeypatch, cid, segments=False):
    monkeypatch.setattr(bb, "generate_keypair", lambda bits: SK)
    secret = new_secret()
    pub = X25519PrivateKey.from_private_bytes(secret).public_key().public_bytes_raw()
    keys = SimpleNamespace(hpke_public_key=pub, hpke_fingerprint=public_key_fingerprint(secret), wrapped=[])
    with env.connect("surveys_web") as c:
        repo_pulse.launch_wave(c, cid, PEOPLE[0], [], MASTER, 1024, keys, segments=segments)


def asked(admin, cid):  # noqa: F811
    return sorted(r[0] for r in admin.execute("SELECT person_key FROM pulse_audience WHERE cycle_id = %s", (cid,)))


def draft(env, series, kind, departments=(), text=""):
    with env.connect("surveys_web") as c:
        picks = repo_pulse.audience_picks(c, kind, departments, text)
        sid = repo_pulse.create_series(c, series, "enps", "ek1")
        return str(repo_pulse.draft_wave(c, sid, "TEST " + series, DAY, audience=kind, picks=picks))


def test_named_people_are_the_frozen_audience_and_their_pick_rows_go(env, admin, monkeypatch):  # noqa: F811
    cid = draft(env, "People", "people", text="\n".join(PEOPLE[:9] + ["emp 10"]))
    assert count(admin, "pulse_audience_pick", cid) == 10
    launch_of(env, monkeypatch, cid)
    assert asked(admin, cid) == sorted(f"ek{i}" for i in range(1, 11))
    assert count(admin, "pulse_audience_pick", cid) == 0


def test_departments_under_ten_are_refused_and_an_unknown_name_saves_nothing(env, admin, monkeypatch):  # noqa: F811
    admin.execute("UPDATE directory SET department = CASE WHEN person_key IN ('ek1','ek2','ek3') THEN 'Small' ELSE 'Big' END")
    small = draft(env, "Dept", "departments", ["Small"])
    with pytest.raises(repo_pulse.Refused, match="щонайменше 10"):
        launch_of(env, monkeypatch, small)
    assert count(admin, "pulse_audience", small) == 0
    both = draft(env, "Depts", "departments", ["Small", "Big", "no such"])
    launch_of(env, monkeypatch, both, segments=True)
    assert len(asked(admin, both)) == 12
    with env.connect("surveys_web") as c, pytest.raises(repo_pulse.Refused, match="не знайдено: nobody@x.test"):
        repo_pulse.audience_picks(c, "people", people_list=f"{PEOPLE[0]}, nobody@x.test")


def test_the_series_page_takes_the_audience_and_keeps_what_was_typed_on_an_error(env, admin):  # noqa: F811
    web = app_for(env, True, False)
    with env.connect("surveys_web") as c:
        sid = repo_pulse.create_series(c, "Form", "enps", "ek1")
    url = f"/app/pulse/series/{sid}/waves"
    data = {"name": "TEST form", "closes_on": "2099-01-05", "audience": "people", "people_list": "Nobody At All"}
    r = web.post(url, data=data)
    assert r.status_code == 400 and "Nobody At All</textarea>" in r.text
    r = web.post(url, data={**data, "people_list": "\n".join(PEOPLE[:10])})
    assert r.status_code == 303
    assert "Кого опитати: Окремі люди: 10." in web.get(r.headers["location"]).text


def test_deleting_a_draft_wave_takes_its_picks_with_it(env, admin):  # noqa: F811
    cid = draft(env, "Deleted", "people", text=PEOPLE[0])
    name = "TEST Deleted"
    with env.connect("surveys_web") as c:
        assert repo_manage.delete_draft(c, cid, "adm", name) == "ok"
    assert count(admin, "pulse_audience_pick", cid) == 0


def test_a_wave_mails_its_audience_and_a_reminder_is_queued_once_a_day(env, admin, monkeypatch):  # noqa: F811
    cid = draft(env, "Mail", "people", text="\n".join(PEOPLE[:10]))
    with env.connect("surveys_notify") as c:
        assert c.execute("SELECT email FROM pulse_mail_recipients(%s)", (cid,)).fetchall() == []  # a draft
    launch_of(env, monkeypatch, cid)
    with env.connect("surveys_notify") as c:
        now = c.execute("SELECT now() AS t").fetchone()["t"]
        notify_sender.queue_events(c, now)
    sent = sorted(r[0] for r in admin.execute(
        "SELECT recipient FROM notify_outbox WHERE cycle_id = %s AND kind = 'launched'", (cid,)))
    assert sent == PEOPLE[:10]
    web = app_for(env, True, False)
    for expected in ("queued", "already"):
        r = web.post(f"/app/pulse/waves/{cid}/remind")
        assert r.status_code == 303 and r.headers["location"].endswith(expected)
    for table in ("pulse_audience", "pulse_issuance"):  # the sender has the function, not the tables
        with env.connect("surveys_notify") as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute(f"SELECT * FROM {table}")


def test_a_lost_ballot_is_reissued_once_and_the_threshold_grows_with_it(env, admin, monkeypatch):  # noqa: F811
    cid, shares = launch(env, monkeypatch, "Reissue")  # 12 asked
    ballot(env, cid, PEOPLE[0])  # taken and lost
    assert post_ballot(env, cid, PEOPLE[0], b"\x02" * 256).status_code == 409
    with env.connect("surveys_web") as c:
        with pytest.raises(repo_reissue.Refused) as none_taken:
            repo_reissue.reissue_wave(c, cid, PEOPLE[1], "hr@x.test")
        assert none_taken.value.key == "no_ballot"
        assert [r["email"] for r in repo_reissue.find_wave_person(c, cid, PEOPLE[0].upper(), "hr@x.test")] == [PEOPLE[0]]
        repo_reissue.reissue_wave(c, cid, PEOPLE[0], "hr@x.test")
        with pytest.raises(repo_reissue.Refused) as again:
            repo_reissue.reissue_wave(c, cid, PEOPLE[0], "hr@x.test")
        assert again.value.key == "already_reissued"
        for sql in ("DELETE FROM pulse_issuance", "SELECT * FROM pulse_reissue"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                c.execute(sql)
    for i in range(10):  # k = 10 would open; k + r = 11 does not
        assert submit(env, body(cid, ballot(env, cid, PEOPLE[i]), scores(i))) == (200, "stored")
    counts = close_and_run(env, cid, shares, admin)
    assert counts == {"received": 10, "rejected": 0, "destroyed": 10, "results": 0}
    assert count(admin, "pulse_reissue", cid) == 0


def test_a_wave_re_issue_is_seen_by_its_owner_only(env, admin, monkeypatch):  # noqa: F811
    cid, _ = launch(env, monkeypatch, "Notice")
    ballot(env, cid, PEOPLE[0])
    with env.connect("surveys_web") as c:
        repo_reissue.reissue_wave(c, cid, PEOPLE[0], "hr@x.test")
        for person, told in ((PEOPLE[0], [True]), (PEOPLE[1], [False])):
            assert [w["reopened"] for w in repo_web.list_my_waves(c, person) if str(w["cycle_id"]) == str(cid)] == told
    queued = admin.execute("SELECT recipient FROM notify_reopened WHERE cycle_id = %s", (cid,)).fetchall()
    assert queued == [(PEOPLE[0].lower(),)]


def test_the_support_screen_finds_a_wave_and_says_when_nothing_is_found(env, admin, monkeypatch):  # noqa: F811
    cid, _ = launch(env, monkeypatch, "Support")
    ballot(env, cid, PEOPLE[2])

    def get_conn():
        with env.connect("surveys_web") as c:
            yield c

    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="s" * 32)
    hr = SimpleNamespace(get_scopes=lambda conn, email: ["surveys_hr"])
    reissue.register(app, hr, get_conn, lambda: PEOPLE[0])
    web = TestClient(app, follow_redirects=False)
    page = web.post("/app/admin/support/search", data={"cycle": cid, "q": PEOPLE[2]}).text
    assert "TEST Support (пульс)" in page and "Emp 03" in page and "reissue-wave" in page
    assert "нікого не знайдено" in web.post("/app/admin/support/search", data={"cycle": cid, "q": "no@x.test"}).text
    assert 'id="blank"' in web.post("/app/admin/support/search", data={"cycle": cid, "q": " "}).text
    r = web.post("/app/admin/support/reissue-wave", data={"cycle": cid, "person": PEOPLE[2], "q": PEOPLE[2]})
    assert r.status_code == 303 and "msg=ok-reissue" in r.headers["location"]
    assert count(admin, "pulse_issuance", cid) == 0
