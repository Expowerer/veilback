"""A person with two managers (migration 0104): two signed answers, report recipients fixed at launch.

The database tests need a scratch Postgres (VEILBACK_TEST_PG_ADMIN_URL), like the rest of the package."""
import base64
import contextlib
import json
import uuid

import psycopg
import pytest
from fastapi.testclient import TestClient

from older_cycle import older_rules
from test_pulse_migrations import ADMIN_URL, admin, dbname  # noqa: F401  (fresh database per module)
from sealed import sealed
from test_surveys_guards import web_conn
from test_surveys_relay import SK, _der
from two_manager_golden import FIXTURE, build, dump
from veilback.core import blind_ballot as bb, protocol
from veilback.core.aggregate import Answer, aggregate_report
from veilback.core.answer_schema import target_commit
from veilback.core.hpke import encrypt_answer
from veilback.core.report_build import ConflictingAnswers, build_reports
from veilback.core.shamir import new_secret, public_key_fingerprint, split_secret
from veilback.jobs import aggregate_destroy, apply_migrations, notify_sender
from veilback.web import issuance, relay, repo_calibrate, repo_copy, repo_cycles, repo_late, repo_nominate, repo_report_check, repo_web

pg = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")
b64 = lambda b: base64.b64encode(b).decode()


# ---- pure rules

def test_a_cycle_with_one_manager_gives_the_same_report_byte_for_byte():
    assert dump(build()) == FIXTURE.read_text(encoding="utf-8")


def test_two_managers_are_two_labelled_single_answers_and_each_counts_once_overall():
    answers = [Answer("self", "q", 5), Answer("manager", "q", 1, "first"), Answer("manager2", "q", 2, "second"),
               *[Answer("peer", "q", 5) for _ in range(2)]]
    q = aggregate_report(answers, questions=["q"], k=3, manager_count=1, second_manager=True,
                         question_roles={"q": ("self", "manager", "peer", "report")}).questions[0]
    assert (q.groups["manager"].mean, q.groups["manager2"].mean) == (1.0, 2.0)  # never hidden by the threshold
    assert not q.groups["peer"].shown and q.average.mean == 1.5  # one answer each, peers hidden
    assert q.comments == {"manager": ("first",), "manager2": ("second",)}
    one = aggregate_report([Answer("manager", "q", 4)], questions=["q"], k=3, manager_count=1).questions[0]
    assert "manager2" not in one.groups
    with pytest.raises(ValueError):
        aggregate_report([Answer("manager2", "q", 4)] * 2, questions=["q"], k=3, manager_count=1, second_manager=True)
    with pytest.raises(ValueError):  # nobody is the second manager of this person
        aggregate_report([Answer("manager2", "q", 4)], questions=["q"], k=3, manager_count=1)


def _sub(cid, role, score, attempt=0):
    salt = uuid.uuid4().bytes * 2
    doc = {"v": 2, "reviewee": "r@x", "role": role, "salt": b64(salt), "attempt": attempt,
           "answers": [{"q": "q", "score": score}]}
    return target_commit(cid, "r@x", role, salt), json.dumps(doc).encode()


def test_a_reissued_answer_of_the_second_manager_replaces_the_first_and_the_role_is_proven():
    cid = str(uuid.uuid4())
    assigned = {("r@x", "manager"): 1, ("r@x", "manager2"): 1}
    kw = dict(cycle_id=cid, questions=["q"], manager_counts={"r@x": 1}, assigned=assigned, k=3)
    built = build_reports([_sub(cid, "manager", 1), _sub(cid, "manager2", 2), _sub(cid, "manager2", 4, 1)],
                          reissues={("r@x", "manager2"): 1}, **kw)
    groups = built.reports["r@x"]["total"]["groups"]
    assert (groups["manager"]["mean"], groups["manager2"]["mean"]) == (1.0, 4.0)
    commit, plain = _sub(cid, "manager2", 5)
    swapped = build_reports([(commit, plain.replace(b'"manager2"', b'"manager"'))], **kw)
    assert swapped.rejected == 1 and swapped.reports == {}
    with pytest.raises(ConflictingAnswers):
        build_reports([_sub(cid, "manager2", 2), _sub(cid, "manager2", 3)], **kw)


# ---- the database

def seed(admin, roles=("manager", "manager2"), second_opens=False, first_opens=True, launch=True):  # noqa: F811
    """A 360 cycle with one reviewee, two managers and HR in the directory."""
    cid = str(admin.execute("INSERT INTO cycle (name, kind) VALUES ('TEST two', '360') RETURNING id").fetchone()[0])
    tag = cid[:8]
    who = {n: f"{n}-{tag}@x.test" for n in ("a", "m", "s", "c", "hr")}
    for name, email in who.items():
        admin.execute("INSERT INTO directory (work_email, display_name, person_key, department) VALUES (%s, %s, %s, 'D')",
                      (email, name.upper() + tag, f"k-{name}-{tag}"))
    admin.execute("UPDATE directory SET manager_email = %s WHERE work_email = %s", (who["m"], who["a"]))
    admin.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_hr', %s)",
                  (who["hr"], f"k-hr-{tag}"))
    admin.execute("INSERT INTO cycle_question (cycle_id, position, question_id, text, has_comment) "
                  "VALUES (%s, 1, 'q', 'Question', false)", (cid,))
    for reviewer, role in [("a", "self"), ("m", "manager"), ("s", "manager2")]:
        if role == "self" or role in roles:
            admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) "
                          "VALUES (%s, %s, %s, %s, true)", (cid, who["a"], who[reviewer], role))
    if second_opens or not first_opens:
        admin.execute("INSERT INTO manager_recipient_choice (cycle_id, reviewee, open_first, open_second) "
                      "VALUES (%s, %s, %s, %s)", (cid, who["a"], first_opens, second_opens))
    admin.execute("UPDATE cycle SET report_access_level = 'full' WHERE id = %s", (cid,))
    if launch:
        admin.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
    return cid, who


def recipients(admin, cid):  # noqa: F811
    return sorted(r[0] for r in admin.execute("SELECT role FROM report_recipient WHERE cycle_id = %s", (cid,)).fetchall())


@pg
def test_the_database_guards_the_second_manager(admin, dbname):  # noqa: F811
    cid, who = seed(admin, roles=("manager",), launch=False)

    def add(reviewer, role, reviewee=None):
        admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, %s, true)",
                      (cid, who[reviewee or "a"], who.get(reviewer, reviewer), role))

    for reviewer in ("a", "m", "nobody@x.test"):  # the reviewee, the first manager, not in the directory
        with pytest.raises(psycopg.errors.CheckViolation):
            add(reviewer, "manager2")
    add("a", "peer", reviewee="c")  # a colleague of c ...
    with pytest.raises(psycopg.errors.CheckViolation):
        add("c", "manager2")  # ... so c cannot be a's second manager
    add("s", "manager2")
    with pytest.raises(psycopg.errors.CheckViolation):
        add("s", "peer")
    with pytest.raises(psycopg.errors.UniqueViolation):
        add("hr", "manager2")
    with web_conn(dbname) as conn:
        assert repo_nominate.holds_fixed_role(conn, cid, who["a"], who["s"])
        assert repo_nominate.holds_fixed_role(conn, cid, who["s"], who["a"])  # nor the other way round (was a 500)
        assert not repo_nominate.holds_fixed_role(conn, cid, who["a"], who["c"])
        assert repo_cycles.set_manager(conn, cid, who["a"], who["s"], "adm") == "peer_conflict"
        assert repo_cycles.set_second_manager(conn, cid, who["a"], who["m"], "adm") == "second_conflict"
        assert repo_cycles.set_second_manager(conn, cid, who["a"], who["hr"], "adm") == "ok"
        assert repo_cycles.set_recipients(conn, cid, who["a"], True, True, "adm") == "ok"
        assert repo_cycles.set_second_manager(conn, cid, who["a"], who["s"], "adm") == "ok"
        # another person: the tick was not given to them
        assert conn.execute("SELECT open_second FROM manager_recipient_choice WHERE cycle_id = %s", (cid,)).fetchone()["open_second"] is False
        assert repo_cycles.set_manager(conn, cid, who["a"], "", "adm") == "ok"  # no first manager, no second one
        assert conn.execute("SELECT count(*) AS n FROM participant WHERE cycle_id = %s AND role = 'manager2'", (cid,)).fetchone()["n"] == 0


@pg
def test_recipients_are_written_at_launch_and_never_after(admin, dbname):  # noqa: F811
    with older_rules(admin):  # the recipients of a cycle launched before 0190
        cid, who = seed(admin)
        assert recipients(admin, cid) == ["manager"]  # the default: the directory manager only
        for sql in ("UPDATE cycle SET recipients_fixed = false WHERE id = %s",
                    "INSERT INTO manager_recipient_choice (cycle_id, reviewee, open_second) VALUES (%s, 'a@x.test', true)"):
            with pytest.raises(psycopg.errors.RaiseException):
                admin.execute(sql, (cid,))
        with web_conn(dbname) as conn:
            assert repo_cycles.set_recipients(conn, cid, who["a"], True, True, "adm") == "not_draft"
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute("INSERT INTO report_recipient VALUES (%s, %s, 'manager2', 'k')", (cid, who["a"]))
        with pytest.raises(psycopg.errors.RaiseException):  # HR cannot name another manager
            admin.execute("INSERT INTO report_access_override (cycle_id, reviewee, manager_email, set_by) VALUES (%s, %s, %s, 'hr')",
                          (cid, who["a"], who["s"]))
        assert recipients(admin, seed(admin, second_opens=True)[0]) == ["manager", "manager2"]
        assert recipients(admin, seed(admin, second_opens=True, first_opens=False)[0]) == ["manager2"]
        assert recipients(admin, seed(admin, first_opens=False)[0]) == []


@pg
def test_a_person_added_after_launch_gets_the_directory_manager_and_a_late_manager_gets_nothing(admin, dbname):  # noqa: F811
    with older_rules(admin):  # the recipients of a cycle launched before 0190
        cid, who = seed(admin)
        admin.execute("UPDATE directory SET manager_email = %s WHERE work_email = %s", (who["m"], who["c"]))
        with web_conn(dbname) as conn:
            repo_late.add(conn, cid, who["c"], [(who["c"], "self"), (who["m"], "manager")], True, "adm@x.test", 6)
        assert [r[0] for r in admin.execute("SELECT reviewee FROM report_recipient WHERE cycle_id = %s ORDER BY reviewee",
                                            (cid,)).fetchall()] == sorted([who["a"], who["c"]])
        with web_conn(dbname) as conn, pytest.raises(repo_late.Refused):  # a second manager is set in the draft only
            repo_late.add(conn, cid, who["a"], [(who["hr"], "manager2")], False, "adm@x.test", 6)
        with web_conn(dbname) as conn, pytest.raises(repo_late.Refused) as e:  # a's second manager: a is no colleague of theirs
            repo_late.add(conn, cid, who["s"], [(who["s"], "self"), (who["a"], "peer")], True, "adm@x.test", 6)
        assert e.value.code == "second"


@pg
def test_a_copy_takes_both_managers_and_no_recipients(admin, dbname):  # noqa: F811
    cid, who = seed(admin, second_opens=True)
    with web_conn(dbname) as conn:
        new = repo_copy.copy_cycle(conn, cid, "TEST copy", "reviewed", "adm", 6, False)["id"]
    assert sorted(r[0] for r in admin.execute("SELECT role FROM participant WHERE cycle_id = %s", (new,)).fetchall()) == \
        ["manager", "manager2", "self"]
    assert admin.execute("SELECT count(*) FROM manager_recipient_choice WHERE cycle_id = %s", (new,)).fetchone() == (0,)


@pg
def test_the_launch_mail_says_that_managers_sign(admin, dbname):  # noqa: F811
    cid, _ = seed(admin)
    with web_conn(dbname, "surveys_notify") as conn:
        assert conn.execute("SELECT EXISTS (SELECT 1 FROM participant m WHERE m.cycle_id = %s AND m.role = 'manager2') AS x",
                            (cid,)).fetchone()["x"]
    from veilback.core import notify
    assert "two managers" in notify.render(notify.LAUNCHED, "c", "l", lang="en", two_managers=True)[1]
    assert "two managers" not in notify.render(notify.LAUNCHED, "c", "l", lang="en")[1]


class SignedInByAddress:
    """The real SQL of the web app; only the account binding (tested on its own) is replaced by the address."""

    def __getattr__(self, name):
        return getattr(repo_web, name)

    def bind_identity(self, conn, tenant, account, email):
        return repo_web.get_person(conn, email)

    def identity_email(self, conn, tenant, account):
        return account.removeprefix("oid-")


def _pool(dbname):  # noqa: F811
    class Pool:
        @contextlib.contextmanager
        def connection(self):
            with psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname), autocommit=True) as c:
                c.execute("SET ROLE surveys_submit")
                yield c
    return Pool()


def ballot(dbname, monkeypatch, cid, reviewer, reviewee, role, score, pub):  # noqa: F811
    """One honest ballot: the permission from the real issuance (web role), signed with the MANAGER key, then the relay."""
    monkeypatch.setattr(issuance, "sign_blinded", lambda enc, key, blinded, info: bb.blind_sign(SK, blinded, info))
    info = bb.ballot_info(cid, reviewee, role)
    msg = bb.prepare(bb.ballot_message(cid, reviewee, role))
    blinded = bb.blind(SK.public_key(), msg, info)
    with web_conn(dbname) as conn:
        sig = issuance.issue_ballot(conn, "unused", cid, reviewer, reviewee, role, b64(blinded.blinded_msg))
    sig = bb.finalize(SK.public_key(), blinded, base64.b64decode(sig))
    salt = uuid.uuid4().bytes * 2
    doc = {"v": 2, "reviewee": reviewee, "role": role, "salt": b64(salt), "attempt": 0,
           "answers": [{"q": "q", "score": score}]}
    return {"cycle_id": cid, "reviewee": reviewee, "role": role, "salt": b64(salt), "message": b64(msg),
            "signature": b64(sig), "ciphertext": b64(encrypt_answer(pub, cid, json.dumps(doc).encode()))}


@pg
def test_launch_two_managers_answer_unlock_aggregate_publish_and_only_the_recipient_reads(admin, dbname, monkeypatch):  # noqa: F811
    with older_rules(admin):  # the recipients of a cycle launched before 0190
        from test_surveys_cycle_setup import SETTINGS
        from test_surveys_web_shell import STATE, FakeMsal
        from veilback.web.web import create_app

        monkeypatch.setenv("SURVEYS_EXPECTED_DB", dbname)
        cid, who = seed(admin, launch=False)
        secret = new_secret()
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
        pub = X25519PrivateKey.from_private_bytes(secret).public_key().public_bytes_raw()
        admin.execute("INSERT INTO cycle_key (cycle_id, hpke_public_key, hpke_fingerprint) VALUES (%s, %s, %s)",
                      (cid, pub, public_key_fingerprint(secret)))
        for role in ("self", "manager", "peer", "report"):  # no key of its own for the second manager
            admin.execute("INSERT INTO cycle_role_key (cycle_id, role, sign_public_key, sign_fingerprint, sign_private_key_enc) "
                          "VALUES (%s, %s, %s, 'f', 'x')", (cid, role, _der(SK)))
        admin.execute("INSERT INTO published_counts (cycle_id) VALUES (%s) ON CONFLICT DO NOTHING", (cid,))
        admin.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))

        store = relay.PgStore(_pool(dbname))
        batcher = relay._pg_batcher(_pool(dbname))
        for reviewer, role, score in ((who["m"], "manager", 2), (who["s"], "manager2", 4)):
            body = ballot(dbname, monkeypatch, cid, reviewer, who["a"], role, score, pub)
            batcher.add(relay._check(store, json.dumps(body).encode()))
            # the same signature under the other manager's role is refused: the two cannot be swapped
            other = "manager" if role == "manager2" else "manager2"
            with pytest.raises(relay._Refuse):
                relay._check(store, json.dumps({**body, "role": other}).encode())
        batcher.flush()

        admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
        admin.execute("SELECT relay_mark_flushed(%s)", (cid,))
        admin.execute("INSERT INTO cycle_reshuffled (cycle_id) VALUES (%s) ON CONFLICT DO NOTHING", (cid,))
        with psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname), autocommit=True) as job:
            job.execute("SET ROLE surveys_aggregate")
            out = aggregate_destroy.run(job, cid, split_secret(secret)[:2], k=3)
        assert out["received"] == 2 and out["rejected"] == 0
        with web_conn(dbname) as conn:
            assert repo_report_check.mark(conn, cid, who["hr"], [who["a"]]) == 1
            repo_calibrate.release(conn, cid, "hr", None)
        assert admin.execute("SELECT access_manager, access_manager2 FROM report WHERE cycle_id = %s", (cid,)).fetchone() == \
            (who["m"], None)

        @contextlib.contextmanager
        def connect():
            with web_conn(dbname) as conn:
                yield conn

        msal = FakeMsal()
        app = create_app(SETTINGS, connect=connect, repo=SignedInByAddress(), msal_app=msal)

        def client(name):
            c = TestClient(app, base_url="https://surveys.test", follow_redirects=False)
            msal.email = who[name]
            c.get("/app/login")
            assert c.get("/app/auth/callback", params={"state": STATE, "code": "c"}).status_code in (302, 303)
            return c

        url = f"/app/reports/{cid}/{who['a']}"
        page = client("m").get(url)
        assert page.status_code == 200
        for name in ("M", "S"):  # both signatures stand on the report
            assert f"<div>{name}{cid[:8]}" in page.text  # the name stands on a second line of the column header
        assert client("a").get(url).status_code == 200
        stranger = client("s")  # the second manager, who was not ticked
        for path in (url, url + "/export.csv", url + "/print", f"/app/heatmap?tab=nine&cycle={cid}"):
            assert stranger.get(path).status_code == 403, path
        assert cid not in stranger.get("/app/reports").text
        team = stranger.get("/app/team").text
        assert f"/app/reports/{cid}/" not in team
        csv = client("m").get(url + "/export.csv").content.decode("utf-8-sig")
        assert "Другий керівник" in csv
        admin.execute("INSERT INTO sync_status VALUES ('directory', now()), ('grants', now()) "
                      "ON CONFLICT (sync_type) DO UPDATE SET last_success_at = now()")
        whole = client("hr").get(f"/app/results/export.csv?cycle={cid}").content.decode("utf-8-sig")
        assert "Другий керівник" in whole


@pg
def test_a_recipient_who_left_is_not_replaced(admin, dbname):  # noqa: F811
    with older_rules(admin):  # the recipients of a cycle launched before 0190
        cid, who = seed(admin, second_opens=True)
        admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
        admin.execute("INSERT INTO report (cycle_id, reviewee, payload) VALUES (%s, %s, %s::jsonb)", (cid, who["a"], sealed(admin, cid, who["a"], {})))
        admin.execute("DELETE FROM directory WHERE work_email = %s", (who["m"],))
        admin.execute("UPDATE report SET checked_at = now(), checked_by = %s WHERE cycle_id = %s", (who["hr"], cid))
        admin.execute("UPDATE report SET released_at = now() WHERE cycle_id = %s", (cid,))
        assert admin.execute("SELECT access_manager, access_manager_person, access_manager2 FROM report WHERE cycle_id = %s",
                             (cid,)).fetchone() == (None, None, who["s"])


@pg
def test_upgrade_from_0103_with_a_running_cycle():
    """A cycle launched before 0104 keeps the old rules: manager at publication, HR may name another."""
    name = "mgr2_up_" + uuid.uuid4().hex[:8]
    with psycopg.connect(ADMIN_URL, autocommit=True) as c:
        c.execute(f'CREATE DATABASE "{name}"')
    try:
        files = sorted((f for f in apply_migrations.MIGRATIONS.iterdir() if f.name.endswith(".sql")), key=lambda f: f.name)
        with psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=name), autocommit=True) as conn:
            def apply(part):
                for f in part:
                    with conn.transaction():
                        conn.execute("SELECT set_config('surveys.protocol_namespace', %s, true)", (protocol.namespace(),))
                        conn.execute(f.read_text(encoding="utf-8"))

            apply([f for f in files if f.name < "0104"])
            cid = conn.execute("INSERT INTO cycle (name, kind) VALUES ('TEST old', '360') RETURNING id").fetchone()[0]
            for email, key in (("a@x.test", "a"), ("m@x.test", "m"), ("h@x.test", "h")):
                conn.execute("INSERT INTO directory (work_email, display_name, person_key, manager_email) VALUES (%s, %s, %s, %s)",
                             (email, key, key, "m@x.test" if key == "a" else None))
            for reviewer, role in (("a@x.test", "self"), ("m@x.test", "manager")):
                conn.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) "
                             "VALUES (%s, 'a@x.test', %s, %s, true)", (cid, reviewer, role))
            conn.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
            apply([f for f in files if f.name >= "0104"])
            assert conn.execute("SELECT recipients_fixed FROM cycle WHERE id = %s", (cid,)).fetchone() == (False,)
            conn.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
            conn.execute("INSERT INTO report (cycle_id, reviewee, payload) VALUES (%s, 'a@x.test', %s::jsonb)", (cid, sealed(conn, cid, "a@x.test", {})))
            conn.execute("INSERT INTO report_access_override (cycle_id, reviewee, manager_email, set_by) "
                         "VALUES (%s, 'a@x.test', 'h@x.test', 'hr')", (cid,))
            conn.execute("UPDATE report SET released_at = now() WHERE cycle_id = %s", (cid,))
            assert conn.execute("SELECT access_manager, access_manager_person FROM report").fetchone() == ("h@x.test", "h")
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
