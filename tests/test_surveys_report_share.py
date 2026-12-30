"""Report sharing (migration 0072, screens/report.py) on a real Postgres: every refusal is tried through the route and
against the SQL itself, as `surveys_web`. Needs VEILBACK_TEST_PG_DSN."""
import contextlib
import dataclasses
import json
import os
import re
import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from veilback.core import notify as n
from veilback.jobs import apply_migrations, notify_sender
from veilback.web.settings import Settings
from veilback.web.web import create_app
from older_cycle import older_rules, one_step
from sealed import sealed

PG = os.environ.get("VEILBACK_TEST_PG_DSN")
pytestmark = pytest.mark.skipif(not PG, reason="VEILBACK_TEST_PG_DSN not set")

ANN, MGR, BOB, CAT, EVE, HR = (f"{w}@x.test" for w in ("ann", "mgr", "bob", "cat", "eve", "hr"))
SECRET = "ТАЄМНИЙ-КОМЕНТАР"
SETTINGS = Settings("postgresql://surveys_web@h/surveys_dev", "", "", "", "s" * 32, "http://testserver", test_mode=True,
                    share_links=True)
PAYLOAD = {"questions": [{"question": "q1", "groups": {"peer": {"shown": True, "mean": 4.2, "n": 4}},
                          "comments": {"peer": [SECRET]}}], "total": {}}


@pytest.fixture
def env(monkeypatch):
    import psycopg
    from psycopg.conninfo import make_conninfo
    from psycopg.rows import dict_row

    name = "vb_share_" + uuid.uuid4().hex[:8]
    with psycopg.connect(PG, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    try:
        dsn = make_conninfo(PG, dbname=name)
        monkeypatch.setenv("SURVEYS_OWNER_DATABASE_URL", dsn)
        monkeypatch.setenv("SURVEYS_EXPECTED_DB", name)
        monkeypatch.delenv("SURVEYS_OWNER_ROLE", raising=False)
        monkeypatch.setattr("sys.argv", ["apply_migrations"])
        assert apply_migrations.main() == 0
        with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as db:
            yield Env(db, dsn)
    finally:
        with psycopg.connect(PG, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


class Env:
    def __init__(self, db, dsn):
        self.db, self.dsn = db, dsn
        for email in (ANN, MGR, BOB, CAT, EVE, HR):
            self.person(email, MGR if email == ANN else None)
        db.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_hr', %s)",
                   (HR, self.key(HR)))

    @staticmethod
    def key(email):
        return "k-" + email.split("@")[0]

    def person(self, email, manager=None):
        self.db.execute("INSERT INTO directory (work_email, display_name, manager_email, person_key) "
                        "VALUES (%s, %s, %s, %s)", (email, email.split("@")[0].title(), manager, self.key(email)))

    def report(self, level="share", released=True):
        cid = self.db.execute("INSERT INTO cycle (name, status, report_access_level) VALUES ('TEST share', 'draft', %s) "
                              "RETURNING id", (level,)).fetchone()["id"]
        self.db.execute("INSERT INTO cycle_question (cycle_id, question_id, position, text) VALUES (%s, 'q1', 1, 'Q one')",
                        (cid,))
        for who, role in ((ANN, "self"), (MGR, "manager")):  # 0104: who opens the report is written at launch
            self.db.execute("INSERT INTO participant (cycle_id, reviewer, reviewee, role, approved) "
                            "VALUES (%s, %s, %s, %s, true)", (cid, who, ANN, role))
        with older_rules(self.db):  # sharing is what a cycle launched before 0190 has
            for status in ("launched", "closed"):
                self.db.execute("UPDATE cycle SET status = %s WHERE id = %s", (status, cid))
        if self.db.execute("SELECT to_regclass('one_to_one') AS t").fetchone()["t"]:  # sharing starts at publication: one step
            one_step(self.db, cid)
        self.db.execute("INSERT INTO report (cycle_id, reviewee, payload, calibrated, calibration_reason) "
                        "VALUES (%s, %s, %s, %s, %s)",
                        (cid, ANN, sealed(self.db, cid, ANN, PAYLOAD), sealed(self.db, cid, ANN, 3.8, "calibrated"),
                         sealed(self.db, cid, ANN, "ПРИЧИНА", "calibration_reason")))
        if released:
            self.db.execute("UPDATE report SET released_at = now() WHERE cycle_id = %s", (cid,))
        return cid

    def web(self):
        conn = self.db.__class__.connect(self.dsn, autocommit=True, row_factory=self.db.row_factory)
        conn.execute("SET ROLE surveys_web")
        return conn

    def sql(self, statement, *args):
        with self.web() as conn:
            return list(conn.execute(statement, args).fetchone().values())[0]

    def create(self, actor, cid, recipient):
        return self.sql("SELECT report_share_create(%s, %s, %s, %s)", actor, cid, ANN, recipient)

    def withdraw(self, actor, share_id):
        return self.sql("SELECT report_share_withdraw(%s, %s)", actor, share_id)

    def open(self, actor, share_id):
        return self.sql("SELECT report_share_open(%s, %s, NULL)", actor, share_id)

    def shares(self):
        return self.db.execute("SELECT * FROM report_share ORDER BY id").fetchall()

    def audits(self):
        return [(r["action"], r["actor"], r["detail"]) for r in self.db.execute(
            "SELECT action, actor, detail FROM cycle_audit WHERE action LIKE 'report_share%%' ORDER BY id").fetchall()]

    def client(self, email, settings=SETTINGS):
        @contextlib.contextmanager
        def connect():
            with self.web() as conn:
                yield conn

        client = TestClient(create_app(settings, connect=connect), follow_redirects=False)
        token = re.search(r'name="csrf" value="([^"]+)"', client.get("/app/login").text).group(1)
        assert client.post("/app/test-login", data={"email": email, "csrf": token}).status_code == 303
        client.csrf = re.search(r'name="csrf" value="([^"]+)"', client.get("/app/reports").text).group(1)
        return client


def post(client, path, **data):
    return client.post(path, data={**data, "csrf": client.csrf})


def base(cid):
    return f"/app/reports/{cid}/{ANN}"


def test_the_reviewee_shares_and_the_recipient_sees_figures_only(env):
    cid = env.report("full")
    ann, bob = env.client(ANN), env.client(BOB)
    page = ann.get(base(cid)).text
    assert "Поділитися звітом" in page and f'value="{BOB}"' in page and f'value="{ANN}"' not in page
    r = post(ann, base(cid) + "/share", recipient=BOB)
    assert r.status_code == 303 and r.headers["location"].endswith("?share=ok")
    share = env.shares()[0]
    assert (share["relation"], share["recipient_person"]) == ("reviewee", "k-bob")
    assert (share["expires_at"] - share["created_at"]).days == 90
    page = ann.get(base(cid)).text
    assert "Забрати доступ" in page and ">Bob<" in page and share["created_at"].strftime("%d.%m.%Y") in page

    listing = bob.get("/app/reports").text
    assert "Спільні зі мною" in listing and f"/app/shared/{share['id']}" in listing
    shared = bob.get(f"/app/shared/{share['id']}")
    assert shared.status_code == 200 and "4.2" in shared.text and "3.8" in shared.text
    for hidden in (SECRET, "ПРИЧИНА", "export.csv", "/print", "data-print", "/ack", "<form method=\"post\" action=\"/app/reports", "id=\"share\"", "Ознайом", "Прочитано", "прочитано", "Ви прочитали"):
        assert hidden not in shared.text, hidden
    # no other door: not the report page, not the export, no passing it on
    for path in ("", "/export.csv", "/print"):
        assert bob.get(base(cid) + path).status_code == 403
    assert post(bob, base(cid) + "/share", recipient=EVE).status_code == 403
    assert env.create(BOB, cid, EVE) == "refused" and len(env.shares()) == 1
    assert env.audits() == [("report_share", ANN, f"share #{share['id']}"),
                            ("report_share_view", BOB, f"share #{share['id']}")]
    # 0096: the recipient's opening is logged by the report's reference; the person's own openings above are not
    ref = env.db.execute("SELECT audit_ref FROM report WHERE cycle_id = %s", (cid,)).fetchone()["audit_ref"]
    assert [(r["actor"], r["detail"]) for r in env.db.execute(
        "SELECT actor, detail FROM cycle_audit WHERE action = 'report_view'").fetchall()] == [
        (BOB, f"report 360 shared link; report {ref}")]


def test_the_manager_shares_and_both_may_withdraw(env):
    cid = env.report()
    mgr, ann, bob = env.client(MGR), env.client(ANN), env.client(BOB)
    assert "Працівник отримає повідомлення" in mgr.get(base(cid)).text
    assert post(mgr, base(cid) + "/share", recipient=BOB).status_code == 303
    assert post(mgr, base(cid) + "/share", recipient=CAT).status_code == 303
    first, second = [s["id"] for s in env.shares()]
    assert env.shares()[0]["relation"] == "manager"
    assert "Керівник" in ann.get(base(cid)).text

    # a stranger and the recipient cannot withdraw, through the route or in the SQL
    for who, client in ((BOB, bob), (EVE, env.client(EVE)), (HR, env.client(HR))):
        assert post(client, f"{base(cid)}/share/{first}/withdraw").status_code == 403
        assert env.withdraw(who, first) is False
    assert post(mgr, f"{base(cid)}/share/{first}/withdraw").status_code == 303
    assert env.withdraw(ANN, second) is True and env.withdraw(ANN, second) is False
    assert bob.get(f"/app/shared/{first}").status_code == 403 and env.open(CAT, second) is False
    assert "Спільні зі мною" not in bob.get("/app/reports").text
    assert [a[:2] for a in env.audits()][2:] == [("report_share_withdraw", MGR), ("report_share_withdraw", ANN)]


def test_a_manager_sees_only_their_own_shares(env):
    cid = env.report()
    assert env.create(ANN, cid, CAT) == "ok"
    assert ">Cat<" not in env.client(MGR).get(base(cid)).text.split('id="share"')[1].split("<form")[0]
    assert env.withdraw(MGR, env.shares()[0]["id"]) is False
    assert env.create(MGR, cid, CAT) == "ok"  # no «already»: that would tell the manager what the person did
    assert env.create(MGR, cid, CAT) == "already"


@pytest.mark.parametrize("level", ["view", "share", "full"])
def test_the_level_decides_and_view_never_shares(env, level):
    cid = env.report(level)
    ann = env.client(ANN)
    allowed = level != "view"
    assert ('id="share"' in ann.get(base(cid)).text) is allowed
    assert post(ann, base(cid) + "/share", recipient=BOB).status_code == (303 if allowed else 403)
    assert env.create(MGR, cid, CAT) == ("ok" if allowed else "refused")
    assert len(env.shares()) == (2 if allowed else 0)


def test_who_is_not_the_reviewee_or_approved_manager_cannot_share(env):
    cid = env.report("full")
    for who in (BOB, EVE, HR, "nobody@x.test"):
        assert env.create(who, cid, CAT) == "refused"
    for who in (BOB, HR):
        assert post(env.client(who), base(cid) + "/share", recipient=CAT).status_code == 403
    assert env.shares() == [] and env.audits() == []


def test_an_unreleased_report_is_not_shared(env):
    cid = env.report(released=False)
    assert env.create(ANN, cid, BOB) == "refused"
    assert post(env.client(ANN), base(cid) + "/share", recipient=BOB).status_code == 403
    assert env.shares() == []


def test_bad_recipients_are_refused(env):
    cid = env.report()
    ann = env.client(ANN)
    for recipient in (ANN, "nobody@x.test", ""):
        assert env.create(ANN, cid, recipient) == "recipient"
        assert post(ann, base(cid) + "/share", recipient=recipient).headers["location"].endswith("?share=recipient")
    assert env.create(MGR, cid, MGR) == "recipient" and env.create(MGR, cid, ANN) == "recipient"
    assert env.shares() == []


def test_the_web_role_cannot_write_or_read_the_table_itself(env):
    import psycopg

    cid = env.report()
    assert env.create(ANN, cid, BOB) == "ok"
    with env.web() as conn:
        for statement in (
                "INSERT INTO report_share (cycle_id, reviewee, recipient_person, shared_by_person, relation) "
                "SELECT cycle_id, reviewee, 'k-eve', 'k-ann', 'reviewee' FROM report_share_live",
                "UPDATE report_share SET expires_at = now() + interval '1 day'", "DELETE FROM report_share",
                "SELECT * FROM report_share", "UPDATE report_share_live SET recipient_person = 'k-eve'"):
            with pytest.raises(psycopg.errors.Error):
                conn.execute(statement)


def ends(env, cid, client_email=BOB):
    share_id = env.shares()[0]["id"]
    assert env.client(client_email).get(f"/app/shared/{share_id}").status_code == 403
    assert env.open(client_email, share_id) is False


def test_it_ends_after_90_days(env):
    cid = env.report()
    assert env.create(ANN, cid, BOB) == "ok"
    env.db.execute("UPDATE report_share SET created_at = now() - interval '91 days', expires_at = now() - interval '1 day'")
    ends(env, cid)
    assert env.create(ANN, cid, BOB) == "ok"  # the old one no longer counts


def test_it_ends_for_good_when_the_recipient_leaves_the_directory_but_survives_a_sync(env):
    cid = env.report()
    assert env.create(ANN, cid, BOB) == "ok"
    share_id = env.shares()[0]["id"]
    with env.db.transaction():  # what the directory sync does: delete all, insert again
        rows = env.db.execute("SELECT * FROM directory").fetchall()
        env.db.execute("DELETE FROM directory")
        for d in rows:
            env.person(d["work_email"], d["manager_email"])
    assert env.open(BOB, share_id) is True
    env.db.execute("DELETE FROM directory WHERE work_email = %s", (BOB,))
    assert env.shares()[0]["withdrawn_at"] is not None
    env.person(BOB)  # back again: the old access does not come back
    ends(env, cid)


def test_a_reused_address_does_not_inherit_the_access(env):
    cid = env.report()
    assert env.create(ANN, cid, BOB) == "ok"
    env.db.execute("UPDATE directory SET person_key = 'k-other' WHERE work_email = %s", (BOB,))
    ends(env, cid)


def test_purging_the_report_takes_its_shares(env):
    cid = env.report()
    assert env.create(ANN, cid, BOB) == "ok"
    with env.db.transaction():
        env.db.execute("SET LOCAL ROLE surveys_retention")
        env.db.execute("DELETE FROM report WHERE released_at < now() + interval '1 day'")
    assert env.shares() == []


def test_the_reviewee_is_mailed_when_the_manager_shares_and_not_about_their_own(env):
    cid = env.report()
    assert env.create(ANN, cid, BOB) == "ok" and env.create(MGR, cid, CAT) == "ok" and env.create(MGR, cid, EVE) == "ok"
    with env.web() as conn:
        conn.execute("RESET ROLE")
        conn.execute("SET ROLE surveys_notify")
        assert notify_sender.queue_events(conn, datetime.now(timezone.utc))[n.REPORT_SHARED] == 0  # links off
        queued = notify_sender.queue_events(conn, datetime.now(timezone.utc), share_links=True)
    assert queued[n.REPORT_SHARED] == 1  # one mail a day, whatever the number of shares
    rows = env.db.execute("SELECT recipient FROM notify_outbox WHERE kind = 'report_shared'").fetchall()
    assert [r["recipient"] for r in rows] == [ANN]
    subject, text = n.render(n.REPORT_SHARED, "TEST share", "https://s/app/")
    assert "cat" not in (subject + text).lower()


def test_the_reviewee_also_sees_withdrawn_and_ended_accesses(env):  # migration 0079
    cid = env.report()
    assert env.create(MGR, cid, BOB) == "ok" and env.create(MGR, cid, CAT) == "ok"
    first, second = (s["id"] for s in env.shares())
    assert env.withdraw(MGR, first) is True
    env.db.execute("UPDATE report_share SET created_at = now() - interval '100 days', "
                   "expires_at = now() - interval '10 days' WHERE id = %s", (second,))
    page = env.client(ANN).get(base(cid)).text
    today = datetime.now(timezone.utc).strftime("%d.%m.%Y")
    ended = page[page.index('id="share-ended"'):]
    assert ">Bob<" in ended and ">Cat<" in ended and f"Забрано {today}" in ended and "Закінчився " in ended
    assert "Керівник" in ended
    # nobody else gets these rows: not the giver, not the former recipient; and no direct read for the web role
    assert 'id="share-ended"' not in env.client(MGR).get(base(cid)).text
    count = "SELECT count(*) FROM report_share_ended(%s, %s, %s)"
    assert env.sql(count, ANN, cid, ANN) == 2
    for other in (MGR, BOB, HR):
        assert env.sql(count, other, cid, ANN) == 0
    import psycopg
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        env.sql("SELECT count(*) FROM report_share")



def test_report_links_off_by_default(env):
    """SURVEYS_SHARE_LINKS unset: no share section, a hand-made POST is refused, an old link stops opening and names
    nobody (the same page as for an id that never existed)."""
    cid = env.report("full")
    assert env.create(ANN, cid, BOB) == "ok"
    share = env.shares()[0]["id"]
    off = dataclasses.replace(SETTINGS, share_links=False)
    assert Settings(*["x"] * 6).share_links is False
    ann, bob = env.client(ANN, off), env.client(BOB, off)
    page = ann.get(base(cid) + "?share=ok").text
    assert "Поділитися звітом" not in page and 'id="share"' not in page and "Доступ відкрито" not in page
    assert post(ann, base(cid) + "/share", recipient=CAT).status_code == 403
    assert len(env.shares()) == 1
    assert "Спільні зі мною" not in bob.get("/app/reports").text
    old, never = bob.get(f"/app/shared/{share}"), bob.get("/app/shared/987654")
    assert old.status_code == never.status_code == 403
    assert "вимкнено" in old.text and "Ann" not in old.text and ANN not in old.text and "TEST share" not in old.text
    assert old.text.split("<h1")[1].split("</main>")[0] == never.text.split("<h1")[1].split("</main>")[0]
    assert [a for a, _, _ in env.audits()] == ["report_share"]  # no view was recorded
