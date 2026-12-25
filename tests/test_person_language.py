"""The language saved in the account (0082) and mails in the person's language. The database tests need a scratch
Postgres: VEILBACK_TEST_PG_ADMIN_URL (a superuser DSN); without it they are skipped."""
import contextlib
import datetime as dt
import os
import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from test_surveys_web_shell import SETTINGS, FakeRepo, csrf_of, msal, sign_in  # noqa: F401  (msal: fixture)
from veilback import i18n
from veilback.core import notify as n
from veilback.web.web import create_app

URL = "/app/account/language"
ADMIN_URL = os.environ.get("VEILBACK_TEST_PG_ADMIN_URL")
db = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")


# -- mail texts -----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("kind", [k for k in n.KINDS if k != n.REMINDER_ADMIN])  # a letter part: test_surveys_reminder_plan.py
def test_every_staff_mail_has_an_english_twin(kind):
    subject, text = n.render(kind, "Q4\n 360", "https://s.example/app", lang="en")
    assert not i18n.CYRILLIC.search(subject + text) and "\n" not in subject
    assert "Q4 360" in subject + text and "https://s.example/app" in text and "{" not in subject + text
    assert n.render(kind, "c", "l") == n.render(kind, "c", "l", lang="uk") != n.render(kind, "c", "l", lang="en")


def test_the_english_launch_mail_of_a_real_cycle_says_where_the_code_is():
    text = n.render(n.LAUNCHED, "Q4", "l", True, "#all", lang="en")[1]
    assert "cycle code that the key holders posted here: #all." in text and "does not contain the code" in text
    assert "in a message to all employees" in n.render(n.LAUNCHED, "Q4", "l", True, "", lang="en")[1]
    assert "cycle code" not in n.render(n.LAUNCHED, "Q4", "l", False, "#all", lang="en")[1]


def test_guest_mails_carry_ukrainian_then_english_in_one():
    subject, text = n.render_guest(n.GUEST_INVITE, "Q4", "https://s.example/app/guest/i#tok")
    assert " / Invitation" in subject and subject.startswith("Запрошення") and "\n" not in subject
    assert text.index("Вас запрошено") < text.index("You are invited") and text.count("/guest/i#tok") == 2
    subject, text = n.render_guest(n.GUEST_CODE, "Q4", "l", "123456")
    assert "Sign-in code" in subject and "123456" not in subject and text.count("123456") == 1
    assert "Your one-time code: 123456" in text
    assert text.index("10 хвилин") < text.index("10 minutes")


# -- web ------------------------------------------------------------------------------------------------------------
class Repo(FakeRepo):
    def __init__(self):
        super().__init__()
        self.saved, self.broken = {}, False

    def set_language(self, conn, email, lang):
        self.saved[email] = lang

    def sign_in_language(self, conn, email, browser_lang):
        if self.broken:
            raise RuntimeError("database down")
        if browser_lang in i18n.LANGS:
            self.saved.setdefault(email, browser_lang)
        return self.saved.get(email)


@pytest.fixture
def repo():
    return Repo()


@pytest.fixture
def client(repo, msal):  # noqa: F811
    app = create_app(SETTINGS, connect=contextlib.nullcontext, repo=repo, msal_app=msal)
    return TestClient(app, base_url="https://surveys.test", follow_redirects=False)


def test_a_signed_in_person_saves_uk_or_en_only_with_the_token(client, repo, msal):  # noqa: F811
    assert client.post(URL, data={"lang": "en"}).status_code == 403  # signed out: no session token
    sign_in(client, msal)
    token = {"x-csrf-token": csrf_of(client)}
    assert client.post(URL, data={"lang": "en"}).status_code == 403
    for bad in ({"lang": "de"}, {"lang": ""}, {}):
        assert client.post(URL, data=bad, headers=token).status_code == 400
    assert repo.saved == {}
    assert client.post(URL, data={"lang": "en"}, headers=token).status_code == 204
    assert repo.saved == {"ann@x.test": "en"}


def test_a_saved_language_sets_the_cookie_at_sign_in(client, repo, msal):  # noqa: F811
    repo.saved["ann@x.test"] = "en"
    client.cookies.set("sv-lang", "uk", domain="surveys.test", path="/app")
    cookies = sign_in(client, msal).headers.get_list("set-cookie")
    cookie = next(c for c in cookies if c.startswith("sv-lang="))
    assert cookie.startswith("sv-lang=en;") and repo.saved["ann@x.test"] == "en"
    assert {"path=/app", "max-age=31536000", "samesite=lax", "secure"} <= {p.strip().lower() for p in cookie.split(";")}
    assert "httponly" not in cookie.lower()  # shell.js writes the same cookie


def test_the_browser_choice_is_saved_when_nothing_is_and_no_cookie_means_nothing(client, repo, msal):  # noqa: F811
    assert "sv-lang" not in str(sign_in(client, msal).headers) and repo.saved == {}
    client.cookies.set("sv-lang", "en", domain="surveys.test", path="/app")
    sign_in(client, msal)
    assert repo.saved == {"ann@x.test": "en"}


def test_a_database_error_never_blocks_the_sign_in(client, repo, msal):  # noqa: F811
    repo.broken = True
    res = sign_in(client, msal)
    assert res.status_code == 303 and "sv-lang" not in str(res.headers)
    assert repo.signins == ["ann@x.test"] and "ann@x.test" in client.get("/app/").text


# -- database -------------------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def dsn():
    import psycopg
    from veilback.core import protocol
    from veilback.jobs import apply_migrations

    name = "person_lang_" + uuid.uuid4().hex[:8]
    with psycopg.connect(ADMIN_URL, autocommit=True) as c:
        c.execute(f'CREATE DATABASE "{name}"')
    try:
        url = psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=name)
        with psycopg.connect(url, autocommit=True) as conn:
            for f in sorted((f for f in apply_migrations.MIGRATIONS.iterdir() if f.name.endswith(".sql")),
                            key=lambda f: f.name):
                with conn.transaction():
                    conn.execute("SELECT set_config('surveys.protocol_namespace', %s, true)", (protocol.namespace(),))
                    conn.execute(f.read_text(encoding="utf-8"))
        yield url
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as c:
            c.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


@contextlib.contextmanager
def role(dsn, name=None):
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as conn:
        if name:
            conn.execute(f"SET ROLE {name}")
        yield conn


def add_person(admin, email, key):
    admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, 'x', %s)", (email, key))


@db
def test_the_web_role_saves_and_reads_by_person_key(dsn):
    import psycopg
    from veilback.web import repo_web

    with role(dsn) as admin, role(dsn, "surveys_web") as web:
        add_person(admin, "w@x.test", "pk-w")
        assert repo_web.sign_in_language(web, "w@x.test", None) is None
        assert repo_web.sign_in_language(web, "W@x.test", "xx") is None
        assert repo_web.sign_in_language(web, "W@x.test", "en") == "en"  # nothing saved: the browser's is
        assert repo_web.sign_in_language(web, "w@x.test", "uk") == "en"  # saved wins
        repo_web.set_language(web, "w@x.test", "uk")
        admin.execute("UPDATE directory SET work_email = 'new@x.test' WHERE person_key = 'pk-w'")  # a rename
        assert repo_web.sign_in_language(web, "new@x.test", None) == "uk"
        repo_web.set_language(web, "nobody@x.test", "en")
        assert [r["person_key"] for r in admin.execute("SELECT person_key FROM person_language").fetchall()] == ["pk-w"]
        with pytest.raises(psycopg.errors.CheckViolation):
            repo_web.set_language(web, "new@x.test", "de")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            web.execute("DELETE FROM person_language")
        cols = admin.execute("SELECT column_name FROM information_schema.columns WHERE table_name = 'person_language' "
                             "ORDER BY ordinal_position").fetchall()
        assert [c["column_name"] for c in cols] == ["person_key", "lang"]


@db
def test_the_sender_uses_the_language_saved_at_send_time(dsn, monkeypatch):
    import psycopg
    from veilback.jobs import notify_sender

    monkeypatch.setattr(notify_sender.wiring, "notifier",
                        lambda: SimpleNamespace(send=None, blocked_errors=(), send_errors=(OSError,)))
    with role(dsn) as admin, role(dsn, "surveys_notify") as sender:
        for name in ("en", "uk", "none"):
            add_person(admin, f"{name}@m.test", f"pk-m-{name}")
        admin.execute("INSERT INTO person_language VALUES ('pk-m-uk', 'uk'), ('pk-m-en', 'uk')")
        cid = admin.execute("INSERT INTO cycle (name, status) VALUES ('Q4', 'draft') RETURNING id").fetchone()["id"]
        for who in ("en@m.test", "uk@m.test", "none@m.test", "gone@m.test"):
            admin.execute("INSERT INTO notify_outbox (kind, cycle_id, recipient, slot) VALUES ('launched', %s, %s, 'once')",
                          (cid, who))
        admin.execute("UPDATE person_language SET lang = 'en' WHERE person_key = 'pk-m-en'")  # changed after queueing
        sent = {}

        def send(url, payload, **kw):
            sent[payload["recipient_email"]] = payload
            return SimpleNamespace(status="sent")

        cfg = {"mode": "live", "webhook_url": None, "link": "l", "allowlist": frozenset(), "secret": None,
               "dev_env": False}
        assert notify_sender.send_pending(sender, dt.datetime.now(dt.timezone.utc), cfg, send)["sent"] == 4
        assert sent["en@m.test"]["subject"] == "The survey “Q4” has started"
        for who in ("uk@m.test", "none@m.test", "gone@m.test"):
            assert sent[who]["subject"] == "Опитування «Q4» розпочато"
        assert all("lang" not in p for p in sent.values())
        for sql in ("SELECT department FROM directory", "UPDATE person_language SET lang = 'uk'"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                sender.execute(sql)


@db
def test_the_language_is_purged_with_a_person_long_gone_from_the_directory(dsn):
    import psycopg
    from veilback.jobs import retention_purge as rp

    now = dt.datetime(2030, 6, 1, tzinfo=dt.timezone.utc)
    day = dt.timedelta(days=1)
    with role(dsn) as admin, psycopg.connect(dsn, autocommit=True) as job:
        job.execute("SET ROLE surveys_retention")
        for key in ("pk-stay", "pk-left", "pk-back"):
            add_person(admin, f"{key}@r.test", key)
            admin.execute("INSERT INTO person_language VALUES (%s, 'en')", (key,))
        admin.execute("DELETE FROM directory WHERE person_key IN ('pk-left', 'pk-back')")

        def left():
            rows = admin.execute("SELECT person_key FROM person_language WHERE person_key IN "
                                 "('pk-stay', 'pk-left', 'pk-back') ORDER BY 1").fetchall()
            return [r["person_key"] for r in rows]

        rp.run(job, rp.DEFAULT_DAYS, now=now)  # starts the clock, removes nothing
        add_person(admin, "pk-back@r.test", "pk-back")
        rp.run(job, rp.DEFAULT_DAYS, now=now + 364 * day)
        assert left() == ["pk-back", "pk-left", "pk-stay"]
        rp.run(job, rp.DEFAULT_DAYS, now=now + 366 * day)
        assert left() == ["pk-back", "pk-stay"]
        assert admin.execute("SELECT count(*) AS c FROM person_language_gone WHERE person_key IN "
                             "('pk-left', 'pk-back')").fetchone()["c"] == 0
