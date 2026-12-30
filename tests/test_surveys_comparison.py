"""Comments in a real cycle and the pilot comparison (migrations 0333, 0334): what a launch takes, what the job keeps,
who reads it, how it goes, and that nothing changes with the switches off. The AI service is a fake one.
Needs VEILBACK_TEST_PG_ADMIN_URL."""
import datetime as dt
import json
import random
import re
import uuid

import psycopg
import pytest

from sealed import opened
from test_pulse_migrations import ADMIN_URL, admin, as_role, dbname  # noqa: F401  (fresh database per module)
from test_surveys_archive import app_of, browsers
from test_surveys_assistant import env, mail  # noqa: F401  (env is a fixture)
from test_surveys_comment_summaries import GOOD, ORIGINALS, Writer, _built, _closed_cycle, needs_db
from veilback.core import comment_summary as cs
from veilback.core import comparison, notify
from veilback.core import report_crypto as rc
from veilback.core.run_mode import RunModeError
from veilback.jobs import ai_paraphrase, aggregate_destroy, retention_purge
from veilback.web import comment_summaries, report_seal

MANAGER = "Керівник пише: добре тримає строки, раджу більше ділитися планами з командою."
LATER = dt.date.today() + dt.timedelta(days=60)


# --- pure --------------------------------------------------------------------------------------------------------------
def _reports(*people):
    return {who: {"summaries": {"k": {"text": f"summary {who}"}}} for who in people}


def _texts(*people):
    return {who: {"k": [f"{who} one", f"{who} two"], "other": [f"{who} unsummarised"]} for who in people}


@pytest.mark.parametrize("people", [(), ("a",), ("a", "b")])
def test_originals_of_fewer_than_three_people_are_not_kept(people):
    assert comparison.items(_reports(*people), _texts(*people)) == []


def test_only_what_reached_a_summary_is_kept_in_a_mixed_order():
    people = ("a", "b", "c")
    got = comparison.items(_reports(*people), _texts(*people), rng=random.Random(1))
    assert sorted(got) == sorted([("original", f"{p} {n}") for p in people for n in ("one", "two")]
                                 + [("ai", f"summary {p}") for p in people])
    assert got != comparison.items(_reports(*people), _texts(*people), rng=random.Random(2))


def test_a_sealed_text_opens_only_as_itself_and_its_length_says_nothing():
    key, cid, one, two = rc.new_data_key(), str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    short = comparison.seal(key, cid, one, "original", "ні")
    long = comparison.seal(key, cid, two, "ai", "слово " * 300)
    assert len(short["ct"]) == len(long["ct"]) and "ні" not in json.dumps(short, ensure_ascii=False)
    assert comparison.open_item(key, cid, one, short) == ("original", "ні")
    with pytest.raises(rc.ReportKeyError):
        comparison.open_item(key, cid, two, short)


def test_a_managers_comment_is_taken_as_written_and_only_of_a_role_with_one_person():
    class A:
        def __init__(self, role, text):
            self.role, self.answers = role, [type("X", (), {"question_id": "q", "comment": text})()]

    found = [A("manager", MANAGER), A("peer", ORIGINALS[0]), A("manager2", "Другий каже теж саме.")]
    assert cs.signed_texts(found, {"q": "k"}, {"manager": 1, "manager2": 1}) == {
        "k": {"manager": MANAGER, "manager2": "Другий каже теж саме."}}
    assert cs.signed_texts(found, {"q": "k"}, {"manager": 2}) == {}


def test_with_the_rule_off_the_report_the_form_and_the_letter_are_as_before():
    plain = _built([("peer", t) for t in ORIGINALS], given=(4, 0))
    assert all("signed_comments" not in p for p in plain.reports.values())
    cycle = {"free_text": True, "owner_rules": True, "ai_paraphrase": True}
    rows = [{"question_id": "q", "competency": "k", "scored": True}]
    for role in ("manager", "manager2", "self"):
        assert comment_summaries.form_questions(cycle, role, rows) == ([{**rows[0], "has_comment": False}], True)
        on = comment_summaries.form_questions({**cycle, "comments_rule": True}, role, rows)[0]
        assert on[0]["has_comment"] is (role != "self")
    for lang in ("uk", "en"):
        before = notify.render(notify.LAUNCHED, "Q", "l", lang=lang)
        assert notify.render(notify.LAUNCHED, "Q", "l", lang=lang, comments=(False, None)) == before
        assert notify.render(notify.LAUNCHED, "Q", "l", lang=lang, comments=None) == before
        summary = notify.render(notify.LAUNCHED, "Q", "l", lang=lang, comments=(True, None))[1]
        kept = notify.render(notify.LAUNCHED, "Q", "l", lang=lang, comments=(True, dt.date(2027, 3, 5)))[1]
        assert summary.startswith(before[1]) and "05.03.2027" not in summary and "05.03.2027" in kept
        assert notify.render(notify.CLOSED, "Q", "l", lang=lang, comments=(True, LATER)) == \
            notify.render(notify.CLOSED, "Q", "l", lang=lang)


def test_a_real_installation_gives_its_key_to_summaries_only_and_only_without_retention():
    env = {"SURVEYS_RUN_MODE": "real"}
    with pytest.raises(RunModeError):
        ai_paraphrase.make_paraphraser(None, openrouter_key="k", real_data=True, env=env)
    pp = ai_paraphrase.make_paraphraser("anthropic", openrouter_key="k", real_data=True, env=env, summaries_only=True)
    assert isinstance(pp.client, ai_paraphrase.OpenRouterClient) and pp.client._zdr and pp.drop_on_fallback
    assert not pp.themes
    for keys, extra in (({"openrouter_key": "k"}, {ai_paraphrase.ENV_ZDR: "off"}), ({}, {})):
        with pytest.raises(RunModeError):
            ai_paraphrase.make_paraphraser(None if keys else "anthropic", real_data=True, env={**env, **extra},
                                           summaries_only=True, **keys)


@pytest.mark.parametrize("text, free, ai, ok", [
    ("", False, False, True), (LATER.isoformat(), True, True, True), (LATER.isoformat(), True, False, False),
    (LATER.isoformat(), False, True, False), ("не дата", True, True, False),
    (dt.date.today().isoformat(), True, True, False),
    ((dt.date.today() + dt.timedelta(days=400)).isoformat(), True, True, False),
])
def test_the_date_is_needed_in_the_future_within_a_year_and_beside_the_summaries(text, free, ai, ok):
    assert (comment_summaries.originals_problem(text, free, ai) is None) is ok


# --- the database -------------------------------------------------------------------------------------------------------
def person(db, email, *scopes, name=None):
    key = "pk-" + email
    db.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
               (email, name or email.split("@")[0], key))
    for scope in scopes:
        db.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                   (email, scope, key))
    return key


def switches(db, *codes):
    """Only these comment switches are on."""
    db.execute("UPDATE rule_switch SET is_on = (code = ANY(%s)) WHERE code LIKE 'comments%%'", (list(codes),))


BOTH = ("comments_summary", "comments_compare")


@pytest.fixture
def off(admin):  # noqa: F811
    yield admin
    switches(admin)


def keeping(db, until=LATER):
    return lambda cid: db.execute("UPDATE cycle SET originals_until = %s WHERE id = %s", (until, cid))


def _run(admin, as_role, dbname, monkeypatch, *, minimum=1, until=LATER, codes=BOTH, after=None):  # noqa: F811
    monkeypatch.setenv("SURVEYS_EXPECTED_DB", dbname)
    monkeypatch.setattr(ai_paraphrase, "_sleep", lambda seconds: None)
    monkeypatch.setattr(comparison, "MIN_PEOPLE", minimum)
    switches(admin, *codes)
    cid, shares = _closed_cycle(admin, as_role, ("manager", "peer", "peer", "report", "peer"),
                                before=keeping(admin, until) if until else None, comments=(MANAGER, *ORIGINALS))
    if after:
        after(cid)
    with as_role("surveys_aggregate") as agg:
        aggregate_destroy.run(agg, cid, shares, k=3, paraphraser=ai_paraphrase.Paraphraser(Writer(), drop_on_fallback=True))
    return cid


def _count(admin, table, cid):  # noqa: F811
    return admin.execute(f"SELECT count(*) FROM {table} WHERE cycle_id = %s", (cid,)).fetchone()[0]


def _payload(admin, cid):  # noqa: F811
    reviewee, envelope = admin.execute("SELECT reviewee, payload FROM report WHERE cycle_id = %s", (cid,)).fetchone()
    return opened(admin, uuid.UUID(cid), reviewee, envelope)


def _items(admin, cid):  # noqa: F811
    wrapped = bytes(admin.execute("SELECT wrapped FROM comparison_key WHERE cycle_id = %s", (cid,)).fetchone()[0])
    key = rc.unwrap_data_key(report_seal.private_key(), cid, wrapped)
    return [comparison.open_item(key, cid, str(i), sealed) for i, sealed in
            admin.execute("SELECT id, sealed FROM comparison_item WHERE cycle_id = %s", (cid,)).fetchall()]


@needs_db
def test_the_job_keeps_originals_apart_from_everything_and_the_report_holds_the_ai_version(
        off, as_role, dbname, monkeypatch):  # noqa: F811
    cid = _run(off, as_role, dbname, monkeypatch)
    assert sorted(_items(off, cid)) == sorted([("ai", GOOD)] + [("original", t) for t in ORIGINALS])
    stored = _payload(off, cid)
    text = json.dumps(stored, ensure_ascii=False)
    assert stored["signed_comments"] == {"комунікація": {"manager": MANAGER}}
    assert stored["summaries"]["комунікація"]["text"] == GOOD and not any(t in text for t in ORIGINALS)
    columns = {r[0] for r in off.execute("SELECT column_name FROM information_schema.columns "
                                         "WHERE table_name = 'comparison_item'").fetchall()}
    assert columns == {"id", "cycle_id", "sealed"}
    raw = json.dumps([r[0] for r in off.execute("SELECT sealed FROM comparison_item").fetchall()], ensure_ascii=False)
    assert not any(t in raw for t in (*ORIGINALS, GOOD, "original"))


@needs_db
@pytest.mark.parametrize("case, kwargs", [
    ("one person assessed", {"minimum": 3}),
    ("no date", {"until": None}),
    ("comparison off", {"codes": ("comments_summary",)}),
])
def test_nothing_is_kept_without_the_choice_or_in_a_small_cycle(off, as_role, dbname, monkeypatch, case, kwargs):  # noqa: F811
    cid = _run(off, as_role, dbname, monkeypatch, **kwargs)
    assert _count(off, "comparison_item", cid) == 0 and _count(off, "comparison_key", cid) == 0
    assert _count(off, "submission", cid) == 0


@needs_db
def test_with_the_switches_off_the_report_has_no_signed_comment_and_the_job_keeps_nothing(off, as_role, dbname,  # noqa: F811
                                                                                          monkeypatch):
    cid = _run(off, as_role, dbname, monkeypatch, codes=(), until=None)
    text = json.dumps(_payload(off, cid), ensure_ascii=False)
    assert "signed_comments" not in text and MANAGER not in text and _count(off, "comparison_item", cid) == 0


@needs_db
def test_the_date_and_the_choice_are_fixed_at_the_launch(off, as_role):  # noqa: F811
    def launch(until, codes=BOTH, ai=True, closes=None):
        switches(off, *codes)
        cid = off.execute("INSERT INTO cycle (name, free_text, ai_paraphrase, originals_until, closes_at) "
                          "VALUES ('TEST d', true, %s, %s, %s) RETURNING id", (ai, until, closes)).fetchone()[0]
        off.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
        return cid, off.execute("SELECT originals_until FROM cycle WHERE id = %s", (cid,)).fetchone()[0]

    cid, kept = launch(LATER)
    assert kept == LATER
    for change in (LATER + dt.timedelta(days=1), None):
        with pytest.raises(psycopg.errors.RaiseException):
            off.execute("UPDATE cycle SET originals_until = %s WHERE id = %s", (change, cid))
    assert launch(LATER, codes=("comments_summary",))[1] is None
    for bad in ({"until": dt.date.today()}, {"until": LATER, "ai": False},
                {"until": LATER, "closes": dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=90)}):
        with pytest.raises(psycopg.errors.RaiseException):
            launch(**bad)
    switches(off)  # a launched cycle keeps what its people were told
    assert off.execute("SELECT summary, kept_until FROM comment_notice(%s)", (cid,)).fetchone() == (True, LATER)


@needs_db
def test_a_real_launch_takes_the_ai_only_with_the_confirmed_rule(off, as_role):  # noqa: F811
    person(off, "boss@c.test", "surveys_admin", "surveys_scores")
    person(off, "sec@c.test", "surveys_security")
    check = "SELECT pg_get_functiondef('real_run_launch_check()'::regprocedure)"
    definition = off.execute(check).fetchone()[0]
    assert "comments_summary" in definition and "confirmation_id IS NOT NULL" in definition
    with as_role("surveys_web") as web:
        web.execute("SELECT rule_switch_set('boss@c.test', 'comments_summary', true)")

    def real(name):
        cid = off.execute("INSERT INTO cycle (name, free_text, ai_paraphrase) VALUES (%s, true, true) RETURNING id",
                          (name,)).fetchone()[0]
        with off.transaction():  # the deferred launch check is another test's (test_surveys_real_launch)
            off.execute("SET LOCAL session_replication_role = replica")
            off.execute("UPDATE cycle SET real_run = true, owner_rules = true WHERE id = %s", (cid,))
            off.execute("INSERT INTO cycle_rule SELECT %s, code, version, is_on, rule_confirmation(code) FROM rule_switch",
                        (cid,))
        return cid

    unconfirmed = real("TEST r1")
    with as_role("surveys_web") as web:
        web.execute("SELECT rule_switch_confirm('sec@c.test', 'comments_summary', 1, true)")
    confirmed = real("TEST r2")
    with as_role("surveys_aggregate") as agg:
        ask = lambda cid: agg.execute("SELECT summary_ai_allowed(%s)", (cid,)).fetchone()[0]  # noqa: E731
        assert not ask(unconfirmed) and ask(confirmed)
        env_real = {"SURVEYS_RUN_MODE": "real"}
        assert aggregate_destroy.ai_for_cycle(agg, str(confirmed), env_real) == {"summaries_only": True}
        assert aggregate_destroy.ai_for_cycle(agg, str(unconfirmed), env_real) == {"no_keys": True}


# --- who reads ----------------------------------------------------------------------------------------------------------
def _pilot(env, *, until=LATER):
    """A launched pilot with three texts in the store; `ann` is assessed, `boss` is her manager."""
    switches(env.db, *BOTH)
    cid = env.db.execute("INSERT INTO cycle (name, free_text, ai_paraphrase, originals_until) VALUES "
                         "('TEST pilot', true, true, %s) RETURNING id", (LATER,)).fetchone()["id"]
    for reviewer, role in (("ann@c.test", "self"), ("lead@c.test", "manager")):
        person(env.db, reviewer)
        env.db.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) "
                       "VALUES (%s, 'ann@c.test', %s, %s, true)", (cid, reviewer, role))
    env.db.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
    public = rc.public_of(report_seal.private_key())
    key = rc.new_data_key()
    env.db.execute("INSERT INTO comparison_key VALUES (%s, %s, %s)",
                   (cid, rc.fingerprint(public), rc.wrap_data_key(public, str(cid), key)))
    for kind, text in (("original", ORIGINALS[0]), ("original", ORIGINALS[1]), ("ai", GOOD)):
        item = str(uuid.uuid4())
        env.db.execute("INSERT INTO comparison_item VALUES (%s, %s, %s::jsonb)",
                       (item, cid, json.dumps(comparison.seal(key, str(cid), item, kind, text))))
    if until != LATER:  # the date passed
        with env.db.transaction():
            env.db.execute("SET LOCAL session_replication_role = replica")
            env.db.execute("UPDATE cycle SET originals_until = %s WHERE id = %s", (until, cid))
    return str(cid)


def _people(env):
    person(env.db, mail("sec"), "surveys_security", name="Sec")
    person(env.db, mail("reader"), name="Reader")
    return browsers(app_of(env), "sec", "reader", "hr")


def test_with_the_switches_off_no_page_says_anything_new(env):  # noqa: F811
    switches(env.db)
    cid = env.cycle("draft")
    b = browsers(app_of(env), "adm", "ann")
    pages = [b["adm"].get(f"/app/admin/cycles/{cid}"), b["adm"].get(f"/app/admin/cycles/{cid}/launch"),
             b["ann"].get("/app/trust")]
    for page in pages:
        assert page.status_code == 200
        for new in ('id="originals"', 'name="originals_until"', "trust-summaries", "trust-compare", "kept-launch",
                    "signed-launch", "/app/comparison"):
            assert new not in page.text, new
    switches(env.db, *BOTH)
    setup = b["adm"].get(f"/app/admin/cycles/{cid}").text
    assert 'name="originals_until"' in setup
    trust = b["ann"].get("/app/trust").text
    assert 'id="trust-summaries"' in trust and 'id="trust-compare"' in trust


def _send(client, path, **data):
    return client.post("/app/comparison/" + path, data={"csrf": client.csrf, **data})


def test_nobody_reads_until_named_and_the_wrong_people_cannot_be_named(env):  # noqa: F811
    cid = _pilot(env)
    b = _people(env)
    assert b["reader"].get("/app/comparison").status_code == 404
    assert b["hr"].get("/app/comparison").status_code == 404
    page = b["sec"].get("/app/comparison").text
    assert "TEST pilot" in page and "Відкрити тексти" not in page  # not even the security owner until named
    assert _send(b["sec"], "open", cycle=cid).status_code == 403
    person(env.db, "boss@c.test", "surveys_admin")
    for who in ("boss@c.test", "ann@c.test", "lead@c.test"):
        r = _send(b["sec"], "readers/add", cycle=cid, email=who)
        assert r.status_code == 200 and 'id="comparison-note"' in r.text, who
    for who in ("hr", "reader"):
        assert _send(b[who], "readers/add", cycle=cid, email=mail("reader")).status_code == 403
        assert _send(b[who], "delete", cycle=cid, sure="1").status_code == 403
    with env.web() as web:
        for sql in ("SELECT * FROM comparison_item", "SELECT * FROM comparison_key", "SELECT * FROM comparison_reader",
                    "SELECT comparison_erase('" + cid + "')"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                web.execute(sql)
    assert env.db.execute("SELECT count(*) AS n FROM comparison_reader").fetchone()["n"] == 0


def test_hr_and_whoever_took_part_stay_barred_after_the_participant_rows_are_gone(env):  # noqa: F811
    cid = _pilot(env)
    b = _people(env)
    person(env.db, "mate@c.test")
    env.db.execute("ALTER TABLE participant DISABLE TRIGGER participant_list_frozen")
    env.db.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) "
                   "VALUES (%s, 'ann@c.test', 'mate@c.test', 'report', false)", (cid,))  # added after the launch
    env.db.execute("ALTER TABLE participant ENABLE TRIGGER participant_list_frozen")
    add = lambda who: env.db.execute("SELECT comparison_reader_add(%s, %s, %s) AS c", (mail("sec"), cid, who)).fetchone()["c"]  # noqa: E731
    for who in ("mate@c.test", "lead@c.test", "ann@c.test", mail("hr")):
        assert add(who) == "barred", who
    assert add(mail("reader")) == "added"
    person(env.db, mail("reader"), "surveys_hr")  # given the HR right later: reading is refused too
    assert _send(b["reader"], "open", cycle=cid).status_code in (403, 404)
    with env.db.transaction():  # the retention period of participation
        env.db.execute("SET LOCAL session_replication_role = replica")
        env.db.execute("DELETE FROM participant WHERE cycle_id = %s", (cid,))
    for who in ("mate@c.test", "lead@c.test", "ann@c.test"):
        assert add(who) == "barred", who


def test_a_named_reader_learns_the_kind_only_after_marking_and_every_opening_is_written_down(env):  # noqa: F811
    cid = _pilot(env)
    b = _people(env)
    assert _send(b["sec"], "readers/add", cycle=cid, email=mail("reader")).status_code == 303
    page = _send(b["reader"], "open", cycle=cid)
    assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
    assert all(t in page.text for t in (*ORIGINALS[:2], GOOD))
    assert 'class="chip"' not in page.text.split('class="card comparison-text"', 1)[1]
    items = re.findall(r'name="item" value="([^"]+)"', page.text)
    assert len(items) == 3
    for item in items:
        done = _send(b["reader"], "rate", cycle=cid, item=item, meaning="1", recognised="0")
        assert done.status_code == 200
    again = _send(b["reader"], "rate", cycle=cid, item=items[0], meaning="0", recognised="1")
    assert again.status_code == 200 and "підсумок ШІ" in again.text and 'name="item"' not in again.text
    totals = {r["kind"]: (r["rated"], r["meaning"], r["recognised"]) for r in
              env.db.execute("SELECT * FROM comparison_total").fetchall()}
    assert totals == {"original": (2, 2, 0), "ai": (1, 1, 0)}
    opens = env.db.execute("SELECT count(*) AS n FROM comparison_log WHERE action = 'open' AND actor = %s",
                           (mail("reader"),)).fetchone()["n"]
    assert opens >= 5
    person(env.db, mail("reader"), "surveys_admin")  # made an administrator later: the list does not help
    assert _send(b["reader"], "open", cycle=cid).status_code in (403, 404)

    assert _send(b["sec"], "delete", cycle=cid, sure="1").status_code == 303
    for table in ("comparison_item", "comparison_key", "comparison_reader", "comparison_rating"):
        assert env.db.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"] == 0, table
    after = b["sec"].get("/app/comparison").text
    assert "Тексти видалено" in after and "підсумок ШІ" in after


def test_the_retention_job_deletes_after_the_date_and_says_nothing_otherwise(env, capsys):  # noqa: F811
    days = retention_purge.DEFAULT_DAYS
    live = _pilot(env)
    past = _pilot(env, until=dt.date.today() - dt.timedelta(days=1))
    person(env.db, mail("reader"))
    env.db.execute("INSERT INTO comparison_reader VALUES (%s, %s, %s, 'x')", (past, "pk-" + mail("reader"), mail("reader")))
    with env.web() as web, pytest.raises(psycopg.errors.InsufficientPrivilege):
        web.execute("SELECT * FROM comparison_open(%s, %s)", (mail("reader"), past))  # over, before any purge
    with psycopg.connect(env.dsn, autocommit=True) as job:
        job.execute("SET ROLE surveys_retention")
        assert retention_purge.run(job, days, dry_run=True)["comparison_originals"] == 1
        assert retention_purge.run(job, days)["comparison_originals"] == 1
        assert "comparison_originals" not in retention_purge.run(job, days)
    left = [str(r["cycle_id"]) for r in env.db.execute("SELECT DISTINCT cycle_id FROM comparison_item").fetchall()]
    assert left == [live]
    assert env.db.execute("SELECT rows_removed AS n FROM retention_purge_record WHERE class = 'comparison_originals'"
                          ).fetchall() == [{"n": 1}]
