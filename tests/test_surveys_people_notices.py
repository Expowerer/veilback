"""Migration 0098: a rejected proposal is shown to the person who proposed it; a re-issued form is announced to its
owner and to nobody else. Needs VEILBACK_TEST_PG_ADMIN_URL (skipped without it)."""
import contextlib
from datetime import datetime, timezone

import psycopg
import pytest
from fastapi.testclient import TestClient

from veilback.core import notify
from veilback.web import repo_nominate, repo_reissue, repo_web
from veilback.web.screens import system
from veilback.web.web import create_app
from older_cycle import older_rules
from test_surveys_web_shell import SETTINGS, FakeMsal, FakeRepo, sign_in
from test_surveys_add_people import mails, notifier, pg, queue, seed  # noqa: F401  (seeds and the fake notifier)
from test_pulse_migrations import admin, dbname  # noqa: F401  (fixtures)
from test_surveys_guards import web_conn


def propose(web, cid, who, name):
    assert repo_nominate.add_peer(web, cid, who["a"], who[name], who["a"], False, 6)


def rejected(web, cid, who):
    return [(r["reviewer"], r["by_role"]) for r in repo_nominate.list_rejected(web, cid, who["a"])]


def test_the_re_issue_mail_names_no_person():
    for lang in ("uk", "en"):
        subject, text = notify.render(notify.REOPENED, "c", "https://x.test/app/", lang=lang)
        assert "c" in subject and "https://x.test/app/" in text and "@" not in text
    assert notify.REOPENED in notify.UNCOUNTED_KINDS


@pg
def test_only_a_proposal_removed_by_somebody_else_counts_as_rejected(admin, dbname):  # noqa: F811
    cid, who = seed(admin, peers=0, launch=False)
    admin.execute("UPDATE directory SET manager_email = %s WHERE work_email = %s", (who["m"], who["a"]))
    with web_conn(dbname) as web:
        for name in ("b", "c", "d"):
            propose(web, cid, who, name)
        assert repo_nominate.add_peer(web, cid, who["a"], who["n"], who["m"], True, 6)  # the manager's own pick
        assert repo_nominate.remove(web, cid, who["a"], who["b"], who["m"], False)
        assert repo_nominate.remove(web, cid, who["a"], who["c"], "adm@x.test", True)
        assert repo_nominate.remove(web, cid, who["a"], who["d"], who["a"], False)  # withdrawn by oneself
        assert repo_nominate.remove(web, cid, who["a"], who["n"], who["m"], False)  # never proposed by the person
        assert rejected(web, cid, who) == [(who["b"], "manager"), (who["c"], "hr")]
        propose(web, cid, who, "b")  # proposed again: no longer "rejected"
        assert rejected(web, cid, who) == [(who["c"], "hr")]
        assert repo_nominate.remove(web, cid, who["a"], who["b"], who["a"], False)
        assert rejected(web, cid, who) == [(who["c"], "hr")]
    admin.execute("DELETE FROM participant WHERE cycle_id = %s", (cid,))
    assert admin.execute("SELECT count(*) FROM peer_rejection WHERE cycle_id = %s", (cid,)).fetchone()[0] == 0


def issue(admin, cid, who, name, role="peer"):  # noqa: F811
    admin.execute("INSERT INTO issuance (cycle_id, reviewer, reviewee, role, blinded_hash) VALUES (%s, %s, %s, %s, %s)",
                  (cid, who[name], who["a"], role, name.encode().ljust(32, b"0")))


@pg
def test_a_re_issue_tells_its_owner_once_and_leaves_no_trace(admin, dbname, notifier):  # noqa: F811
    with older_rules(admin):  # 0.1.20: a new cycle opens no sent form again
        cid, who = seed(admin)
    now = datetime.now(timezone.utc)
    queue(dbname, now)
    mails(dbname, admin, cid, now)  # the launch mails
    audit_before = admin.execute("SELECT count(*) FROM cycle_audit WHERE action = 'notify'").fetchone()[0]
    issue(admin, cid, who, "p0")
    with web_conn(dbname) as web:
        repo_reissue.reissue(web, cid, who["p0"], who["a"], "peer", "hr@x.test")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            web.execute("SELECT * FROM notify_reopened")
        assert [t["reopened"] for t in repo_web.list_my_tasks(web, who["p0"])] == [True]
        assert [t["reopened"] for t in repo_web.list_my_tasks(web, who["p1"])] == [False]
    queue(dbname, now)
    with web_conn(dbname) as web:
        assert system.outbox_counts(web) == {"pending": 0, "failed": 0}
    [(to, kind, text)] = mails(dbname, admin, cid, now)
    assert (to, kind) == (who["p0"], "reopened") and who["a"] not in text and "#my-forms" in text
    left = admin.execute("SELECT (SELECT count(*) FROM notify_reopened) + "
                         "(SELECT count(*) FROM notify_outbox WHERE kind = 'reopened')").fetchone()[0]
    assert left == 0
    assert admin.execute("SELECT count(*) FROM cycle_audit WHERE action = 'notify'").fetchone()[0] == audit_before


@pg
def test_no_mail_for_a_form_sent_again_and_nothing_outlives_the_cycle(admin, dbname, notifier):  # noqa: F811
    with older_rules(admin):  # 0.1.20: a new cycle opens no sent form again
        cid, who = seed(admin)
    now = datetime.now(timezone.utc)
    queue(dbname, now)
    mails(dbname, admin, cid, now)
    with web_conn(dbname) as web:
        for name in ("p0", "p1"):
            issue(admin, cid, who, name)
            repo_reissue.reissue(web, cid, who[name], who["a"], "peer", "hr@x.test")
            if name == "p0":
                queue(dbname, now)  # p0 is queued, then sends the form before the mail goes out
                admin.execute("UPDATE participant SET done = true WHERE cycle_id = %s AND reviewer = %s", (cid, who["p0"]))
    assert mails(dbname, admin, cid, now) == []
    assert admin.execute("SELECT count(*) FROM notify_reopened").fetchone()[0] == 1  # p1, not queued yet
    admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
    assert admin.execute("SELECT count(*) FROM notify_reopened").fetchone()[0] == 0


def test_the_home_page_tells_the_owner_a_form_was_opened_again():
    repo, msal = FakeRepo(), FakeMsal()
    rows = repo.list_my_tasks
    repo.list_my_tasks = lambda conn, email: [{**t, "reopened": True} for t in rows(conn, email)]
    client = TestClient(create_app(SETTINGS, connect=contextlib.nullcontext, repo=repo, msal_app=msal),
                        base_url="https://surveys.test", follow_redirects=False)
    sign_in(client, msal)
    assert "data-reopened" in client.get("/app/").text
    repo.tasks = {k: True for k in repo.tasks}  # sent again: the notice goes
    assert "data-reopened" not in client.get("/app/").text
