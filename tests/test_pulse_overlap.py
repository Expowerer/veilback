"""Migration 0081: two different breakdowns over the same people do not launch. Database tests need VEILBACK_TEST_PG_ADMIN_URL."""
import threading
from datetime import date

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

from test_pulse_e2e import ADM, MASTER, PEOPLE, SK, env  # noqa: F401
from test_pulse_migrations import ADMIN_URL, admin, as_role, cycle, dbname  # noqa: F401
from veilback.core import blind_ballot as bb
from veilback.web import repo_pulse, repo_web
from veilback.web.screens import pulse_admin

needs_db = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")
LAUNCH = "UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s"


def test_the_refusal_says_what_to_do():
    one = {"series": "A", "dim": "location", "free_on": "2030-02-01", "is_open": True}
    text = repo_pulse.overlap_message([one])
    assert "з такою самою розбивкою («Локація») або без розбивки" in text and "01.02.2030 (ті хвилі" in text
    both = repo_pulse.overlap_message([one, {**one, "series": "B", "dim": "tenure", "free_on": "2030-03-01", "is_open": False}])
    assert "такою самою" not in both and "«A»" in both and "«B»" in both and "01.03.2030" in both


def draft(admin, dim, people, name="s"):  # noqa: F811
    """A draft wave with its frozen audience and, unless dim is None, its segment frame: ready for the flip."""
    cid = cycle(admin)
    sid = admin.execute("INSERT INTO pulse_series (name, template_code, created_by) VALUES (%s, 'enps', 'pk') RETURNING id",
                        (name,)).fetchone()[0]
    admin.execute("INSERT INTO pulse_wave (cycle_id, series_id, wave_no, closes_on, seg_dim) VALUES (%s, %s, 1, '2030-01-01', %s)",
                  (cid, sid, dim or "none"))
    admin.execute("INSERT INTO pulse_wave_question VALUES (%s, 1, 'enps', 'nps11')", (cid,))
    for p in people:
        admin.execute("INSERT INTO pulse_audience (cycle_id, person_key) VALUES (%s, %s)", (cid, p))
    admin.execute("UPDATE pulse_wave SET audience_count = %s WHERE cycle_id = %s", (len(people), cid))
    if dim:
        admin.execute("INSERT INTO pulse_segment_frame VALUES (%s, %s, 'x', %s)", (cid, dim, len(people)))
    return cid


def launches(admin, cid) -> bool:  # noqa: F811
    try:
        with admin.transaction():
            admin.execute(LAUNCH, (cid,))
    except psycopg.DatabaseError as e:
        assert e.sqlstate == "SV302", e
        return False
    return True


def age(admin, cid, days):  # noqa: F811
    admin.execute("UPDATE cycle SET launched_at = now() - make_interval(days => %s) WHERE id = %s", (days, cid))


@needs_db
@pytest.mark.parametrize("state,passes", [("launched", False), ("launched_long_ago", False), ("closed", False),
                                          ("closed_long_ago", True), ("abandoned", True), ("roster_destroyed", False)])
def test_which_other_wave_stands_in_the_way(admin, state, passes):  # noqa: F811
    with admin.transaction(force_rollback=True):
        first = draft(admin, "department", ["p1", "p2", "p3"])
        assert launches(admin, first)
        if state.endswith("long_ago"):
            age(admin, first, 31)
        if not state.startswith("launched"):
            admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (first,))
        if state == "abandoned":
            admin.execute("UPDATE cycle SET status = 'abandoned' WHERE id = %s", (first,))
        people = ["p3", "p4"]
        if state == "roster_destroyed":
            admin.execute("SELECT pulse_destroy_roster(%s)", (first,))
            people = ["p8", "p9"]  # nothing to compare with: counted as the same people
        assert launches(admin, draft(admin, "location", people)) is passes


@needs_db
@pytest.mark.parametrize("first_dim,dim,people,passes", [
    ("department", "location", ["p3", "p4"], False), ("department", "department", ["p1", "p2"], True),
    ("department", None, ["p1", "p2"], True), (None, "location", ["p1", "p2"], True),
    ("department", "location", ["p4", "p5"], True)])
def test_only_another_breakdown_of_a_shared_person_is_refused(admin, first_dim, dim, people, passes):  # noqa: F811
    with admin.transaction(force_rollback=True):
        assert launches(admin, draft(admin, first_dim, ["p1", "p2", "p3"]))
        assert launches(admin, draft(admin, dim, people)) is passes


@needs_db
def test_the_second_of_two_simultaneous_flips_waits_and_is_refused(admin, as_role):  # noqa: F811
    """The trigger alone, without the application's transition lock."""
    a, b = draft(admin, "department", ["q1"]), draft(admin, "location", ["q1"])
    got = []
    try:
        with as_role("surveys_web") as one, as_role("surveys_web") as two:
            def second():
                try:
                    two.execute(LAUNCH, (b,))
                    got.append("launched")
                except psycopg.DatabaseError as e:
                    got.append(e.sqlstate)

            thread = threading.Thread(target=second)
            with one.transaction():
                one.execute(LAUNCH, (a,))
                thread.start()
                thread.join(1.5)
                assert thread.is_alive() and not got  # it waits for the first to commit
            thread.join(30)
        assert got == ["SV302"]
    finally:  # nothing of this stays in the way of the next test
        admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (a,))
        admin.execute("UPDATE cycle SET status = 'abandoned' WHERE id = %s", (a,))


@needs_db
def test_two_launches_at_once_one_passes_and_the_screen_warns_the_next(env, admin, monkeypatch):  # noqa: F811
    monkeypatch.setattr(bb, "generate_keypair", lambda bits: SK)

    class Keys:
        hpke_public_key, hpke_fingerprint, wrapped = bytes(32), "0" * 64, []

    admin.execute("UPDATE directory SET department = 'D', location = 'L'")

    def make(name, dim):
        with env.connect("surveys_web") as c:
            sid = repo_pulse.create_series(c, name, "enps", "ek1")
            return str(repo_pulse.draft_wave(c, sid, "TEST " + name, date(2099, 1, 5), dimension=dim))

    waves = [make("Відділи", "department"), make("Міста", "location")]
    barrier, got = threading.Barrier(2), {}

    def launch(cid):
        with env.connect("surveys_web") as c:
            barrier.wait(30)
            try:
                repo_pulse.launch_wave(c, cid, PEOPLE[0], [], MASTER, 1024, Keys, segments=True)
                got[cid] = "launched"
            except repo_pulse.Refused as e:
                got[cid] = e.message

    threads = [threading.Thread(target=launch, args=(w,)) for w in waves]
    for t in threads:
        t.start()
    for t in threads:
        t.join(300)
    assert sorted(v == "launched" for v in got.values()) == [False, True], got
    lost = next(w for w in waves if got[w] != "launched")
    assert "іншою розбивкою" in got[lost]
    state = admin.execute("SELECT status, (SELECT count(*) FROM pulse_audience a WHERE a.cycle_id = c.id) "
                          "FROM cycle c WHERE id = %s", (lost,)).fetchone()
    assert tuple(state) == ("draft", 0)  # the refused launch left nothing

    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="s" * 32)
    app.state.test_keys = True

    def get_conn():
        with env.connect("surveys_web") as c:
            yield c

    pulse_admin.register(app, repo_web, get_conn, lambda request=None, conn=None: ADM["x-user"], True, MASTER, bits=512, segments=True, connect=lambda: env.connect("surveys_web"))
    web = TestClient(app, follow_redirects=False)
    page = web.get(f"/app/pulse/waves/{lost}")
    assert page.status_code == 200 and 'id="breakdown-overlap"' in page.text and "іншою розбивкою" in page.text
    refused = web.post(f"/app/pulse/waves/{lost}/launch", data={"test_keys": "1"})
    assert refused.status_code == 409 and 'id="error"' in refused.text and "іншою розбивкою" in refused.text
    assert admin.execute("SELECT status, test_keys FROM cycle WHERE id = %s", (lost,)).fetchone() == ("draft", False)


@needs_db
def test_the_warning_of_a_draft_looks_only_at_the_people_it_asks(admin):  # noqa: F811
    """Before launch the audience is still the choice made with the draft (0078), not the whole directory."""
    for key, dep in (("w1", "A"), ("w2", None)):
        admin.execute("INSERT INTO directory (work_email, person_key, display_name, department) VALUES (%s, %s, %s, %s)",
                      (f"{key}@example.test", key, key, dep))
    assert launches(admin, draft(admin, "location", ["w1"], "open"))
    mine = draft(admin, None, [], "mine")

    def warned(kind, *picks):
        admin.execute("UPDATE pulse_wave SET seg_dim = 'department', audience_kind = %s WHERE cycle_id = %s", (kind, mine))
        admin.execute("DELETE FROM pulse_audience_pick WHERE cycle_id = %s", (mine,))
        for v in picks:
            admin.execute("INSERT INTO pulse_audience_pick VALUES (%s, %s)", (mine, v))
        return bool(admin.execute("SELECT 1 FROM pulse_breakdown_conflicts(%s)", (mine,)).fetchall())

    assert warned("all") and warned("departments", "A") and warned("people", "w1")
    assert not warned("departments", "Без підрозділу") and not warned("people", "w2")


def refusal(admin, cid):  # noqa: F811
    try:
        with admin.transaction():
            admin.execute(LAUNCH, (cid,))
    except psycopg.DatabaseError as e:
        return e.sqlstate
    return None


@needs_db
@pytest.mark.parametrize("gone", [False, True])
@pytest.mark.parametrize("kinds,left_out,refused", [
    (("all", "people"), 1, True), (("people", "all"), 4, True), (("all", "people"), 5, False),
    (("people", "people"), 0, False), (("all", "all"), 1, False)])
def test_two_waves_whose_people_differ_by_a_few_do_not_launch(admin, kinds, left_out, refused, gone):  # noqa: F811
    """Without any breakdown: the totals of the two could be subtracted (0078 made the audience a choice)."""
    everyone = [f"q{i}" for i in range(20)]
    with admin.transaction(force_rollback=True):
        first, second = draft(admin, None, everyone, "whole"), draft(admin, None, everyone[left_out:], "part")
        for cid, kind in zip((first, second), kinds):
            admin.execute("UPDATE pulse_wave SET audience_kind = %s WHERE cycle_id = %s", (kind, cid))
        assert refusal(admin, first) is None
        if gone:  # aggregated: only the number of people is left
            admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (first,))
            admin.execute("SELECT pulse_destroy_roster(%s)", (first,))
        assert refusal(admin, second) == ("SV303" if refused else None)


@needs_db
def test_waves_of_different_people_launch(admin):  # noqa: F811
    with admin.transaction(force_rollback=True):
        a, b = draft(admin, None, [f"r{i}" for i in range(12)], "a"), draft(admin, None, [f"t{i}" for i in range(13)], "b")
        admin.execute("UPDATE pulse_wave SET audience_kind = 'people' WHERE cycle_id = ANY(%s)", ([a, b],))
        assert refusal(admin, a) is None and refusal(admin, b) is None


@needs_db
def test_the_mail_queue_forgets_who_was_asked_once_the_roster_is_gone(admin):  # noqa: F811
    with admin.transaction(force_rollback=True):
        cid = draft(admin, None, ["m1", "m2"], "mail")
        assert refusal(admin, cid) is None
        for who, status in (("m1@example.test", "sent"), ("m2@example.test", "pending")):
            admin.execute("INSERT INTO notify_outbox (kind, cycle_id, recipient, slot, status) VALUES ('launched', %s, %s, 'once', %s)",
                          (cid, who, status))
        left = lambda: [r[0] for r in admin.execute("SELECT status FROM notify_outbox WHERE cycle_id = %s", (cid,))]  # noqa: E731
        admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
        admin.execute("SELECT pulse_mail_forget()")
        assert sorted(left()) == ["pending", "sent"]  # the roster still stands
        admin.execute("SELECT pulse_destroy_roster(%s)", (cid,))
        admin.execute("SELECT pulse_mail_forget()")
        assert left() == ["pending"]
