"""Launch of a real 360 cycle through the web screen on the real database: the holder and content preconditions, what happens
when something changes while the signing keys are made, concurrency, and migration 0062. The database tests need
VEILBACK_TEST_PG_ADMIN_URL (as in test_surveys_testkeys.py)."""
import contextlib
import hashlib
import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
from starlette.middleware.sessions import SessionMiddleware

from older_cycle import decided
from test_surveys_real_run import holder, person
from test_surveys_testkeys import ADMIN_URL, MASTER, conns, db, dbname  # noqa: F401  (fixtures)
from veilback.core import cycle_kind
from veilback.jobs import apply_migrations
from veilback.web import holders, launch_jobs, repo_cycles, repo_web
from veilback.web.screens import launch as launch_screen


def test_every_code_of_the_database_check_has_its_own_text():
    sql = (apply_migrations.MIGRATIONS / "0059_real_run.sql").read_text(encoding="utf-8")
    check = sql.split("CREATE FUNCTION real_run_launch_check()")[1].split("END $$")[0]
    added = (apply_migrations.MIGRATIONS / "0199_launch_check.sql").read_text(encoding="utf-8")  # one more reason
    added += (apply_migrations.MIGRATIONS / "0325_rule_switches.sql").read_text(encoding="utf-8")  # rules, holder_hr
    assert set(re.findall(r"THEN '(\w+)'", check)) | set(re.findall(r"THEN ''(\w+)''", added)) == set(holders.LAUNCH_CHECK)
    assert len(set(holders.LAUNCH_CHECK.values())) == len(holders.LAUNCH_CHECK)


def test_check_launch_in_real_mode_has_no_two_holder_or_name_exemption():
    cycle = {"name": "Q3", "status": "draft", "kind": "360", "real_run": False, "test_keys": False}
    act = {e: {"email": e} for e in "abc"}
    assert len(holders.check_launch(cycle, False, list("abc"), act, mode="real", real_cycles=True)) == 3
    for picks, on in ((["a", "b", ""], True), (["a", "b", "b"], True), (["a", "b", "x"], True), (list("abc"), False)):
        with pytest.raises(holders.Refused):
            holders.check_launch(cycle, False, picks, act, allow_two=True, mode="real", real_cycles=on)


@pytest.fixture
def connect(conns, dbname):  # noqa: F811
    @contextlib.contextmanager
    def go():
        with psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname), autocommit=True, row_factory=dict_row) as c:
            c.execute("SET ROLE surveys_web")
            yield c
    return go


def client_for(connect, real_cycles=True, test_mode=False):
    class Repo:
        def get_scopes(self, conn, email):
            return {"surveys_admin"}

    def get_conn():  # one connection per request, as in the real app
        with connect() as c:
            yield c

    def me(request: Request):
        return "boss@x.test"
    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="s" * 32)
    app.state.real_cycles = real_cycles
    launch_screen.register(app, Repo(), get_conn, me, test_mode, MASTER, bits=512, test_keys=test_mode,
                           connect=contextlib.contextmanager(get_conn))
    return TestClient(app, follow_redirects=False)


class Draft:
    """A real draft that is ready to launch, with its three holders."""

    def __init__(self, admin, name="Q3 360"):
        self.admin, tag = admin, uuid.uuid4().hex[:8]
        self.emails, self.keys = [f"{i}-{tag}@x.test" for i in "abc"], [f"pk-{i}-{tag}" for i in "abc"]
        for e, k in zip(self.emails, self.keys):
            person(admin, e, k)
            self.key(e)
        self.cid = admin.execute("INSERT INTO cycle (name, closes_at) VALUES (%s, now() + interval '30 days') RETURNING id", (name,)).fetchone()[0]
        admin.execute("INSERT INTO cycle_question (cycle_id, position, question_id) VALUES (%s, 1, 'q1')", (self.cid,))
        admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, 'self', true)",
                      (self.cid, self.emails[0], self.emails[0]))
        self.url = f"/app/admin/cycles/{self.cid}/launch"
        decided(admin, self.cid)

    def key(self, email, pub=None, **cols):
        pub = pub or uuid.uuid4().bytes * 2
        return holder(self.admin, email, pub, **{"mac": holders.key_mac(MASTER, email, hashlib.sha256(pub).hexdigest(), pub), **cols})

    def new_third(self, pub=None, **cols):
        """Another person in seat 3, whose key is given (a verified key can be neither changed nor deleted)."""
        self.emails[2], self.keys[2] = "d" + self.emails[2], "d" + self.keys[2]
        person(self.admin, self.emails[2], self.keys[2])
        self.key(self.emails[2], pub, **cols)

    def sql(self, sql, *args):
        self.admin.execute(sql, args)

    def picks(self):
        return {f"holder{i}": e for i, e in enumerate(self.emails, 1)}

    def row(self):
        return self.admin.execute("SELECT status, real_run, (SELECT count(*) FROM cycle_role_key WHERE cycle_id = c.id), "
                                  "(SELECT count(*) FROM cycle_holder WHERE cycle_id = c.id), (SELECT count(*) FROM wrapped_share "
                                  "WHERE cycle_id = c.id) FROM cycle c WHERE id = %s", (self.cid,)).fetchone()


UNTOUCHED, LAUNCHED = ("draft", False, 0, 0, 0), ("launched", True, 4, 3, 3)


def shown_error(page):
    return re.search(r'<div class="note bad"[^>]*>([^<]*)</div>', page.text).group(1)


@db
def test_a_real_cycle_launches_and_its_page_stays_open_when_the_setting_is_off(conns, connect):  # noqa: F811
    admin, _, _ = conns
    x = Draft(admin)
    off, on = client_for(connect, real_cycles=False), client_for(connect)
    for r in (off.get(x.url), off.post(x.url, data=x.picks())):
        assert r.status_code == 409 and shown_error(r) == cycle_kind.REAL_CYCLES_OFF
    assert x.row() == UNTOUCHED
    page = on.get(x.url)
    assert page.status_code == 200 and "Запустити реальний цикл" in page.text and "тестов" not in page.text and "тест ·" not in page.text
    assert on.post(x.url, data=x.picks()).status_code == 303
    assert x.row() == LAUNCHED
    detail = admin.execute("SELECT detail FROM cycle_audit WHERE cycle_id = %s AND action = 'launch'", (x.cid,)).fetchone()[0]
    assert detail == "real launch, 3 holders"
    for c in (on, off):
        after = c.get(x.url)
        assert after.status_code == 200 and "Цикл запущено" in after.text and "тест ·" not in after.text
        again = c.post(x.url, data=x.picks())
        assert (again.status_code, again.headers["location"]) == (303, f"/app/admin/progress/{x.cid}")
    assert client_for(connect, test_mode=True).get(x.url).status_code == 409  # a test-mode process does not open a real cycle
    assert x.row() == LAUNCHED


@db
def test_a_pulse_wave_id_is_not_found(conns, connect):  # noqa: F811
    cid = conns[0].execute("INSERT INTO cycle (name, kind) VALUES ('TEST wave', 'pulse') RETURNING id").fetchone()[0]
    for c in (client_for(connect), client_for(connect, test_mode=True)):
        url = f"/app/admin/cycles/{cid}/launch"
        assert [r.status_code for r in (c.get(url), c.post(url, data={}), c.post(url, data={"test_keys": "1"}),
                                        c.post(f"/app/admin/progress/{cid}/remind"))] == [404] * 4


def leave(x):
    x.sql("DELETE FROM directory WHERE person_key = %s", x.keys[2])


def lose_scope(x):
    x.sql("DELETE FROM directory_grant WHERE person_key = %s", x.keys[2])


def become_admin(x):  # granted under another address of the same person
    x.sql("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_admin', %s)", "old-" + x.emails[2], x.keys[2])


def no_participant(x):
    x.sql("UPDATE participant SET approved = false WHERE cycle_id = %s", x.cid)


def no_question(x):
    x.sql("DELETE FROM cycle_question WHERE cycle_id = %s", x.cid)


def outside_ai(x):
    x.sql("UPDATE cycle SET ai_paraphrase = true WHERE id = %s", x.cid)


def revoke_key(x):
    x.sql("UPDATE holder_key SET revoked_at = now() WHERE email = %s", x.emails[2])


def same_key(x):
    x.new_third(bytes(x.admin.execute("SELECT public_key FROM holder_key WHERE email = %s", (x.emails[1],)).fetchone()[0]))


def approver_gone(x):
    x.sql("UPDATE cycle SET reviewer_mode = 'approver', peer_approver = 'gone@x.test' WHERE id = %s", x.cid)


REFUSED_BEFORE = {  # change -> (text, is the third person still offered)
    "departed": (leave, holders.NOT_A_HOLDER, False),
    "no right": (lose_scope, holders.NOT_A_HOLDER, False),
    "admin": (become_admin, "Адміністратор опитувань не може бути тримачем ключа", False),
    "unverified key": (lambda x: x.new_third(verified_at=None), holders.NOT_A_HOLDER, False),
    "revoked key": (lambda x: x.new_third(revoked_at="now"), holders.NOT_A_HOLDER, False),
    "superseded key": (lambda x: x.new_third(superseded_at="now"), holders.NOT_A_HOLDER, False),
    "wrong integrity code": (lambda x: x.new_third(mac=b"m" * 32), holders.NOT_INTACT, True),
    "one key for two people": (same_key, holders.SAME_KEY, True),
    "one person twice": (lambda x: x.emails.__setitem__(2, x.emails[1]), "Потрібно три різні тримачі ключа.", True),
    "two holders": (lambda x: x.emails.__setitem__(2, ""), "Потрібно три різні тримачі ключа.", True),
    "no participant": (no_participant, holders.NO_FORMS, True),
    "no question": (no_question, holders.NO_QUESTIONS, True),
    "outside AI": (outside_ai, holders.LAUNCH_CHECK["outside_ai"], True),
    "free text": (lambda x: x.sql("UPDATE cycle SET free_text = true WHERE id = %s", x.cid), holders.REAL_NO_TEXT, True),
}


@db
def test_the_launch_page_says_early_that_a_real_cycle_cannot_ask_for_text(conns, connect):  # noqa: F811
    x = Draft(conns[0])
    c = client_for(connect)
    assert 'id="real-no-text"' not in c.get(x.url).text
    x.sql("UPDATE cycle SET free_text = true WHERE id = %s", x.cid)
    assert 'id="real-no-text"' in c.get(x.url).text


@db
@pytest.mark.parametrize("case", REFUSED_BEFORE)
def test_each_missing_precondition_is_refused_before_any_key_is_made(conns, connect, monkeypatch, case):  # noqa: F811
    monkeypatch.setattr(repo_web, "generate_role_keys", lambda *a: pytest.fail("keys were made"))
    change, text, offered = REFUSED_BEFORE[case]
    x = Draft(conns[0])
    old = x.emails[2]
    change(x)
    third = x.emails[2] if x.emails[2] not in ('', x.emails[1]) else old
    c = client_for(connect)
    assert (f'value="{third}"' in c.get(x.url).text) is offered
    r = c.post(x.url, data=x.picks())
    assert r.status_code in (400, 409) and shown_error(r).startswith(text) and x.row() == UNTOUCHED


@db
def test_a_real_process_never_launches_with_test_keys(conns, connect):  # noqa: F811
    x = Draft(conns[0], "TEST x")
    assert client_for(connect).post(x.url, data={"test_keys": "1"}).status_code == 409 and x.row() == UNTOUCHED


@db
def test_a_test_keys_launch_needs_the_approver_in_the_directory_too(conns, connect):  # noqa: F811
    x = Draft(conns[0], "TEST x")
    c = client_for(connect, real_cycles=False, test_mode=True)
    approver_gone(x)
    r = c.post(x.url, data={"test_keys": "1"})
    assert r.status_code == 409 and shown_error(r) == holders.APPROVER_GONE and x.row() == UNTOUCHED
    x.sql("UPDATE cycle SET peer_approver = %s WHERE id = %s", x.emails[0].upper(), x.cid)
    assert c.post(x.url, data={"test_keys": "1"}).status_code == 303 and x.row()[0] == "launched"


CHANGED_MEANWHILE = {
    "departed": (leave, holders.LAUNCH_CHECK["holder_directory"]),
    "no right": (lose_scope, holders.LAUNCH_CHECK["holder_scope"]),
    "admin": (become_admin, holders.LAUNCH_CHECK["holder_admin"]),
    "key revoked": (revoke_key, holders.LAUNCH_CHECK["holder_key"]),
    "no participant": (no_participant, holders.NO_FORMS),
    "no question": (no_question, holders.LAUNCH_CHECK["questions"]),
    "outside AI": (outside_ai, holders.LAUNCH_CHECK["outside_ai"]),
    "approver left": (approver_gone, holders.APPROVER_GONE),
    "renamed cycle": (lambda x: x.sql("UPDATE cycle SET name = 'other' WHERE id = %s", x.cid), holders.CHANGED),
}


@db
@pytest.mark.parametrize("case", CHANGED_MEANWHILE)
def test_a_change_while_the_keys_are_made_refuses_in_plain_words_and_drops_the_keys(conns, connect, monkeypatch, caplog, case):  # noqa: F811
    change, text = CHANGED_MEANWHILE[case]
    x, made, real = Draft(conns[0]), [], repo_web.generate_role_keys

    def generate(*a):
        change(x)
        made.append(real(*a))
        return made[-1]
    monkeypatch.setattr(repo_web, "generate_role_keys", generate)
    caplog.set_level("DEBUG")
    r = client_for(connect).post(x.url, data=x.picks())
    assert r.status_code == 409 and shown_error(r) == text  # the exact text: it names nobody
    assert len(made) == 1 and x.row() == UNTOUCHED
    for k in made[0].values():
        for value in (k["sign_fingerprint"], k["sign_private_key_enc"].decode("ascii")):
            assert value not in caplog.text and value not in r.text


class Pause:
    """Holds each key generation until `go`; `arrived` counts the launches that got there."""

    def __init__(self, monkeypatch):
        self.go, self.arrived, self.made, real = threading.Event(), threading.Semaphore(0), [], repo_web.generate_role_keys

        def generate(*a):
            self.arrived.release()
            assert self.go.wait(30)
            self.made.append(real(*a))
            return self.made[-1]
        monkeypatch.setattr(repo_web, "generate_role_keys", generate)


class TwoProcesses(set):  # each web process knows only its own launches, so neither sees the other's
    def __contains__(self, key):
        return False


@db
@pytest.mark.parametrize("test_keys", [False, True])
def test_two_launches_at_once_make_one_launch_and_do_not_block_a_close(conns, connect, monkeypatch, test_keys):  # noqa: F811
    admin, web, _ = conns
    x = Draft(admin, "TEST x" if test_keys else "Q3")
    other = admin.execute("INSERT INTO cycle (name, closes_at) VALUES ('TEST o', now() + interval '30 days') RETURNING id").fetchone()[0]
    admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (other,))
    c, data = client_for(connect, not test_keys, test_keys), {"test_keys": "1"} if test_keys else x.picks()
    monkeypatch.setattr(launch_jobs, "_running", TwoProcesses())
    pause = Pause(monkeypatch)
    with ThreadPoolExecutor(2) as pool:
        both = [pool.submit(c.post, x.url, data=data) for _ in range(2)]
        try:
            assert all(pause.arrived.acquire(timeout=20) for _ in both)
            assert repo_cycles.close_cycle(web, other)  # needs the same transition lock
            assert admin.execute("SELECT count(*) FROM pg_stat_activity WHERE state LIKE 'idle in transaction%' "
                                 "AND datname = current_database()").fetchone()[0] == 0
        finally:
            pause.go.set()
        where = sorted(f.result().headers["location"] for f in both)
    assert where == [x.url, f"/app/admin/progress/{x.cid}"]
    assert x.row() == ("launched", not test_keys, 4, 3, 3)
    assert admin.execute("SELECT count(*) FROM cycle_audit WHERE cycle_id = %s AND action = 'launch'", (x.cid,)).fetchone()[0] == 1
    stored = {r[0] for r in admin.execute("SELECT sign_fingerprint FROM cycle_role_key WHERE cycle_id = %s", (x.cid,)).fetchall()}
    first, second = ({k["sign_fingerprint"] for k in m.values()} for m in pause.made)
    assert stored in (first, second) and not first & second  # one set stored whole, the other dropped, none shared


@db
def test_a_transition_lock_held_elsewhere_refuses_instead_of_failing(conns, connect, monkeypatch):  # noqa: F811
    monkeypatch.setattr(holders.db_guard, "TRANSITION_LOCK_WAIT_MS", 200)
    x = Draft(conns[0])
    with connect() as other, other.transaction():
        holders.db_guard.take_transition_lock(other)
        r = client_for(connect).post(x.url, data=x.picks())
    assert r.status_code == 503 and shown_error(r) == holders.BUSY and x.row() == UNTOUCHED


@db
def test_a_renamed_seated_holder_cannot_be_granted_admin_until_the_answers_are_gone(conns, connect):  # noqa: F811  (0062, K15)
    admin, _, _ = conns
    x = Draft(admin)
    assert client_for(connect).post(x.url, data=x.picks()).status_code == 303
    new = "new-" + x.emails[1]
    admin.execute("UPDATE directory SET work_email = %s WHERE person_key = %s", (new, x.keys[1]))

    def grant(email, key):
        with admin.transaction():
            admin.execute("SET LOCAL ROLE surveys_sync")
            return admin.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_admin', %s)",
                                 (email, key)).rowcount
    assert grant(new, x.keys[1]) == 0  # the person, under the new address
    assert grant(x.emails[0], None) == 0  # the address match of 0029 stays
    assert admin.execute("SELECT count(*) FROM grant_refused WHERE email = ANY(%s)", ([new, x.emails[0]],)).fetchone()[0] == 2
    assert grant("free-" + new, "pk-free-" + new) == 1  # somebody else
    admin.execute("UPDATE published_counts SET destroyed = 1 WHERE cycle_id = %s", (x.cid,))
    assert grant(new, x.keys[1]) == 1
