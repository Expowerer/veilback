"""The parts of 0.1.20 used together: scores and HR's check, one open report and the figures of the whole cycle, a list of
peers approved after the launch (or never), a corrected manager, the upgrade of a database with data. On a real Postgres."""
import uuid
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from psycopg.rows import dict_row

import test_surveys_assistant as firm
from older_cycle import older_rules, decided
from sealed import sealed
from test_pulse_migrations import ADMIN_URL
from test_surveys_archive import app_of, browsers, post
from test_surveys_assistant import REVIEWED, env, mail, rules  # noqa: F401 (env is a fixture)
from test_surveys_report_check import built, bulk, check, mailer, release, state
from test_surveys_scoring import payload
from veilback.core import notify as n
from veilback.core import protocol, scoring
from veilback.jobs import apply_migrations, notify_sender
from veilback.web import repo_calibrate, repo_cycles, repo_heatmap, repo_manage, repo_nominate, repo_report, repo_team
from veilback.web.screens import answer_form
from veilback.web.screens.shell import templates

pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")
ANN, BOB, CAT, DAN = map(mail, REVIEWED)
NAMES = {"q1": "Work", "q3": "Work", "q4": None}
MEDIAN = 'id="team-median"'


def scored(env, cid, marks):  # noqa: F811
    """Three scored questions, two of them of one competency, and reports of the new formula. `marks` = {person: {question:
    {role: scores}}}."""
    with env.db.transaction():
        env.db.execute("SET LOCAL session_replication_role = replica")
        for position, q in enumerate(("q3", "q4"), 3):
            env.db.execute("INSERT INTO cycle_question (cycle_id, question_id, position, text, scored) VALUES (%s, %s, %s, %s, true)",
                           (cid, q, position, "Question " + q))
        env.db.execute("UPDATE cycle_question SET competency = 'Work' WHERE cycle_id = %s AND question_id IN ('q1', 'q3')", (cid,))
        for who, given in marks.items():
            env.db.execute("UPDATE report SET payload = %s, calibrated = NULL, calibration_reason = NULL "
                           "WHERE cycle_id = %s AND reviewee = %s", (sealed(env.db, cid, who, payload(given, NAMES)), cid, who))


def answers(manager, peer=(4, 4, 4), other=4):
    return {"q1": {"self": [4], "manager": [manager], "peer": list(peer)},
            "q3": {"self": [4], "manager": [manager], "peer": list(peer)},
            "q4": {"self": [4], "manager": [other], "peer": [other] * 3}}



@pytest.fixture
def older(env):  # noqa: F811
    with older_rules(env.db):
        yield

# --- a. HR's check reads the topic scores
@pytest.fixture
def older(env):  # noqa: F811
    """What a cycle launched before 0190 does; test_surveys_access.py holds the new rules."""
    with older_rules(env.db):
        yield


def test_the_check_reads_topic_scores_with_two_decimals(env, older):  # noqa: F811
    cid = built(env)
    scored(env, cid, {
        ANN: answers(3, (3, 3, 3)),  # 3.00: low
        BOB: answers(3, (3,) * 13 + (4,)),  # colleagues 3.07, the topic 3.04: one decimal would call it low
        CAT: {**answers(3, (3, 3, 4)), "q3": {"self": [4], "manager": [2], "peer": [3, 3, 3]}},  # q3 alone 2.50
        DAN: answers(4, other=2)})  # a question without a competency is a topic of its own
    with env.web() as conn:
        form = [{"question_id": q, "text": q, "competency": NAMES[q]} for q in NAMES]
        means = {who: [cell["mean"] for _, _, cell in scoring.topics(row["payload"], form)]
                 for who, row in repo_calibrate.list_state(conn, cid).items()}
    assert means == {ANN: [3.0, 4.0], BOB: [3.04, 4.0], CAT: [2.84, 4.0], DAN: [4.0, 2.0]}
    hr = browsers(app_of(env), "hr")["hr"]
    page = hr.get(f"/app/results?tab=rel&cycle={cid}").text.split('id="report-check"')[1]
    blocks = [x.split("</tr>")[0] for x in page.split('class="low-score"')[1:]]
    low = {who: block for block in blocks for who in means if who.split("@")[0].title() in block}
    assert set(low) == {ANN, CAT, DAN}
    assert "Question q4" in low[DAN] and "Work" in low[ANN] and "Question" not in low[CAT]  # a topic, never its question
    assert bulk(hr, cid, *means).headers["location"].endswith("marked=1&left=3")
    assert state(env, cid, BOB)["checked_at"] and not state(env, cid, ANN)["checked_at"]


# --- b. nothing about the whole cycle while only some reports are open
@firm.both_rules
def test_the_median_and_the_heat_map_wait_for_the_last_report(env):  # noqa: F811
    cid = built(env)
    scored(env, cid, {who: answers(4, other=m) for who, m in ((ANN, 4), (BOB, 4), (CAT, 4), (DAN, 5))})
    env.db.execute("UPDATE directory SET department = 'Dev' WHERE work_email = %s", (DAN,))  # read when a report opens
    people = browsers(app_of(env), "hr", "ann", "exec")
    assert bulk(people["hr"], cid, *map(mail, REVIEWED)).headers["location"].endswith("marked=4&left=0")
    url, seen = f"/app/reports/{cid}/{ANN}", []
    for who in (ANN, BOB, CAT):
        assert release(people["hr"], cid, who).status_code == 303
        with env.web() as conn:
            assert repo_report.team_reports(conn, cid, ANN, mail("hr"), True) == []
            assert repo_heatmap.latest_cycle(conn, cid) is None and repo_heatmap.load(conn, cid)[1] == []
        seen += [people[p].get(url).text for p in ("hr", "ann")]
        assert str(cid) not in people["exec"].get("/app/heatmap").text
    assert not [page for page in seen if MEDIAN in page]
    assert release(people["hr"], cid).status_code == 303
    assert MEDIAN not in people["ann"].get(url).text  # SCR-3: never on one's own report
    page = people["hr"].get(url).text
    if env.new_rules:  # the median of a new cycle needs four other people: here are three
        assert MEDIAN not in page
    else:
        assert MEDIAN in page and "4.00" in page.split(MEDIAN)[1][:200]
    assert "Dev" in people["exec"].get(f"/app/heatmap?cycle={cid}").text


# --- e. a list of peers approved after the launch, and one that never is
def running(env):  # noqa: F811
    """A launched cycle: the lists of ann (one name) and bob (three) wait, nobody else is reviewed."""
    cid, db = env.cycle("draft"), env.db
    db.execute("UPDATE cycle SET peers_open = true, reviewer_mode = 'employee', closes_at = now() + interval '10 days', "
               "reminder_middle = false, reminder_after = true, reminder_days = '{3,0}' WHERE id = %s", (cid,))
    insert = "INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved, nominated_by) VALUES (%s, %s, %s, %s, %s, %s)"
    for who in (ANN, BOB):
        db.execute(insert, (cid, who, who, "self", True, None))
        db.execute(insert, (cid, who, mail("mgr"), "manager", True, None))
    for who, peers in ((ANN, ("eve",)), (BOB, ("eve", "cat", "dan"))):
        for peer in peers:
            db.execute(insert, (cid, who, mail(peer), "peer", False, who))
    with older_rules(db):  # only the peers of an undecided list wait: a cycle launched before 0190
        db.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
    return cid


def approve(env, cid, who, *names):  # noqa: F811
    with env.web() as conn:
        assert repo_nominate.approve_list(conn, cid, who, mail("mgr"), [mail(x) for x in names]) == "ok"


def test_the_note_about_a_small_group_counts_the_list_that_went_out(env):  # noqa: F811
    cid = running(env)
    note = templates.get_template("answer_form/_small_group.html")
    with env.web() as conn:
        def form(who):
            return answer_form.get_review(conn, mail("eve"), cid, who, "peer")
        assert form(ANN) is None and form(BOB) is None  # proposed, not approved: no form
        approve(env, cid, ANN, "eve")
        assert form(BOB) is None
        approve(env, cid, BOB, "eve", "cat", "dan")
        assert (form(ANN)["group_size"], form(BOB)["group_size"]) == (1, 3)
        assert ["af-small-group" in note.render(review=form(who), k_min=3, closed=False) for who in (ANN, BOB)] == [True, False]


@pytest.fixture
def clock(env, monkeypatch):  # noqa: F811
    """clock(now) = one pass of the sender -> {(kind, recipient)} of what went out; the new rows are of that moment."""
    monkeypatch.setattr(notify_sender.wiring, "notifier", lambda: Notifier)
    config = {"webhook_url": "u", "mode": "live", "allowlist": [], "link": "https://s.test/app/", "secret": None, "dev_env": False}

    def one(now):
        sent = []

        def send(url, body, **kw):
            sent.append((body["kind"], body["recipient_email"]))
            return Sent
        newest = env.db.execute("SELECT coalesce(max(id), 0) AS id FROM notify_outbox").fetchone()["id"]
        env.db.execute("UPDATE notify_added SET created_at = %s WHERE processed_at IS NULL", (now - timedelta(minutes=5),))
        with env.web() as conn:
            conn.execute("RESET ROLE")
            conn.execute("SET ROLE surveys_notify")
            notify_sender.tidy(conn, now)
            notify_sender.queue_events(conn, now)
            notify_sender.send_pending(conn, now, config, send)
        env.db.execute("UPDATE notify_outbox SET created_at = %s WHERE id > %s", (now, newest))
        assert len(sent) == len(set(sent))
        return set(sent)
    return one


class Sent:
    status = "sent"


class Notifier:
    send, blocked_errors, send_errors = None, (), ()


START = datetime(2027, 3, 1, 9, tzinfo=timezone.utc)  # a Monday; the deadline is the Thursday of the week after


def started(env, cid):  # noqa: F811
    env.db.execute("UPDATE cycle SET launched_at = %s, closes_at = %s WHERE id = %s", (START, START + timedelta(days=10), cid))


@pytest.mark.usefixtures("older")  # cycles from before the new rules (0190): their letters and 1-2-1
def test_who_is_told_about_the_cycle_today_gets_no_reminder_on_top(env, clock):  # noqa: F811
    cid = running(env)
    started(env, cid)
    asked, told = {ANN, BOB, mail("mgr")}, {mail(p) for p in ("eve", "cat", "dan")}
    assert clock(START) == {(n.LAUNCHED, p) for p in asked} | {(n.LISTS_WAIT, mail("mgr"))}  # nobody of a waiting list; the manager decides on it
    monday = START + timedelta(days=7)
    approve(env, cid, BOB, "eve", "cat", "dan")  # on a day of reminders
    assert clock(monday) == {(n.LAUNCHED, p) for p in told} | {(n.DEADLINE_NEAR, p) for p in asked}
    assert clock(monday + timedelta(hours=2)) == set()
    # the next day of reminders is theirs too
    assert clock(START + timedelta(days=10, hours=-1)) == {(n.DEADLINE_NEAR, p) for p in asked | told}
    # ann's list was never approved; the end is told to those who were asked
    env.db.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
    assert clock(START + timedelta(days=10, hours=1)) == {(n.CLOSED, p) for p in asked | told}


def test_a_person_told_before_is_reminded_also_when_one_more_form_comes_today(env, clock):  # noqa: F811
    cid = running(env)
    started(env, cid)
    clock(START)
    approve(env, cid, ANN, "eve")
    assert clock(START + timedelta(days=3)) == {(n.LAUNCHED, mail("eve"))}  # no day of reminders
    approve(env, cid, BOB, "eve", "cat", "dan")
    got = clock(START + timedelta(days=7))
    assert (n.DEADLINE_NEAR, mail("eve")) in got and (n.DEADLINE_NEAR, mail("cat")) not in got


@pytest.mark.usefixtures("older")  # cycles from before the new rules (0190): their letters and 1-2-1
def test_nobody_of_a_list_that_was_never_approved_gets_a_letter(env, clock):  # noqa: F811
    cid = running(env)
    started(env, cid)
    sent = set()
    for hours in (0, 7 * 24, 10 * 24 - 1):
        sent |= clock(START + timedelta(hours=hours))
    env.db.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
    sent |= clock(START + timedelta(days=10, hours=1))
    assert {who for _, who in sent} == {ANN, BOB, mail("mgr")} and {k for k, _ in sent} == {n.LAUNCHED, n.DEADLINE_NEAR, n.CLOSED, n.LISTS_WAIT}
    assert {who for k, who in sent if k == n.LISTS_WAIT} == {mail("mgr")}  # who decides on it, 0185


def test_a_list_that_was_never_approved_leaves_a_report_without_colleagues(env, older):  # noqa: F811
    cid = running(env)
    approve(env, cid, BOB, "eve", "cat", "dan")
    env.db.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
    env.db.execute("INSERT INTO published_counts (cycle_id, destroyed) VALUES (%s, 8)", (cid,))
    for who in (ANN, BOB):
        env.db.execute("INSERT INTO report (cycle_id, reviewee, payload) VALUES (%s, %s, %s)", (cid, who, sealed(env.db, cid, who, {})))
    scored(env, cid, {ANN: {q: {"self": [4], "manager": [4]} for q in NAMES}, BOB: answers(4)})
    people = browsers(app_of(env), "hr", "ann", "mgr")
    with env.web() as conn:
        assert repo_report.assigned_roles(conn, cid, ANN) == {"self": 1, "manager": 1}  # nobody was asked, nothing is hidden
        assert repo_nominate.approve_list(conn, cid, ANN, mail("mgr"), [mail("eve")]) == "status"  # over
    assert bulk(people["hr"], cid, ANN, BOB).headers["location"].endswith("marked=2&left=0")
    assert release(people["hr"], cid).status_code == 303
    for who in people:
        page = people[who].get(f"/app/reports/{cid}/{ANN}")
        assert page.status_code == 200 and "4.00" in page.text, who
        assert 'class="hidden-cell"' not in page.text and MEDIAN not in page.text, who  # two are no department


# --- f. a corrected manager
@pytest.mark.usefixtures("older")  # cycles from before the new rules (0190): their letters and 1-2-1
def test_a_corrected_manager_gets_the_reports_of_later_cycles_only(env, monkeypatch):  # noqa: F811
    cid = built(env)
    run, now = mailer(env, monkeypatch), datetime.now(timezone.utc)
    with env.web() as conn:  # after the launch, before HR's check
        assert conn.execute("SELECT correct_manager(%s, %s, %s) AS c", (ANN, mail("eve"), mail("adm"))).fetchone()["c"] == "ok"
    people = browsers(app_of(env), "hr", "mgr", "eve")
    url, link = f"/app/reports/{cid}/{ANN}", {"link": "https://x.test/"}
    check(people["hr"], cid)
    assert state(env, cid)["access_manager_person"] == "k-mgr"
    assert (people["mgr"].get(url).status_code, people["eve"].get(url).status_code) == (200, 403)
    assert run(now)[0] == [(n.ONE_TO_ONE, mail("mgr"))]
    release(people["hr"], cid, ANN)
    assert (people["mgr"].get(url).status_code, people["eve"].get(url).status_code) == (200, 403)
    assert post(people["eve"], url + "/meeting-link", **link).status_code == 403
    assert post(people["mgr"], url + "/meeting-link", **link).status_code == 303
    with env.web() as conn:
        assert [r["cycle_id"] for r in repo_team.direct_reports(conn, mail("eve")) if r["email"] == ANN] == [None]
    assert run(now)[0] == [(n.REPORT_RELEASED, ANN)]
    # the next cycle is launched with the corrected manager
    monkeypatch.setitem(firm.PEOPLE, "ann", ("eve", "Dev", None))
    env.db.execute("UPDATE cycle SET launched_at = now() - interval '1 year' WHERE id = %s", (cid,))
    later = built(env)
    check(people["hr"], later)
    url = f"/app/reports/{later}/{ANN}"
    assert (people["mgr"].get(url).status_code, people["eve"].get(url).status_code) == (403, 200)
    assert run(now)[0] == [(n.ONE_TO_ONE, mail("eve"))]
    assert 'id="trend"' in people["hr"].get(url).text  # the comparison does not show her the earlier report either
    assert 'id="trend"' not in people["eve"].get(url).text


# --- g. the upgrade of a database of 0.1.18 with data
def everything(conn):
    """{table: its rows as JSON} of the public schema."""
    names = [r["t"] for r in conn.execute("SELECT table_name AS t FROM information_schema.tables WHERE table_schema = 'public' "
                                          "AND table_type = 'BASE TABLE' AND table_name <> 'schema_migrations'")]
    return {t: [r["j"] for r in conn.execute(f'SELECT to_jsonb(x) AS j FROM "{t}" x')] for t in names}


def as_set(rows, columns=None):
    return sorted(str(sorted((k, str(v)) for k, v in row.items() if columns is None or k in columns)) for row in rows)


STAGES = ("draft", "launched", "cancelling", "closed", "published", "released", "archived", "abandoned")


def filled(db):
    """What a real installation holds: cycles in every stage, with lists, reports, mail and audit rows."""
    for who, boss in (("ann", "mgr"), ("bob", "mgr"), ("cat", "mgr"), ("mgr", None), ("hr", None), ("adm", None), ("eve", None)):
        db.execute("INSERT INTO directory (work_email, display_name, manager_email, department, person_key) VALUES (%s, %s, %s, 'Dev', %s)",
                   (mail(who), who.title(), boss and mail(boss), "k-" + who))
    db.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_hr', 'k-hr'), (%s, 'surveys_admin', 'k-adm')",
               (mail("hr"), mail("adm")))
    ids = {}
    for stage in STAGES:
        ids[stage] = cid = db.execute(
            "INSERT INTO cycle (name, reviewer_mode, peers_open, report_access_level, closes_at) VALUES "
            "(%s, 'employee', %s, 'full', now() + interval '9 days') RETURNING id", ("TEST " + stage, stage == "draft")).fetchone()["id"]
        db.execute("INSERT INTO cycle_question (cycle_id, question_id, position, text) VALUES (%s, 'q1', 1, 'Question')", (cid,))
        for who in (ANN, BOB, CAT):
            for reviewer, role, yes in ((who, "self", True), (mail("mgr"), "manager", True), (mail("eve"), "peer", True),
                                        (mail("hr"), "peer", who != ANN)):
                db.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved, nominated_by) "
                           "VALUES (%s, %s, %s, %s, %s, %s)", (cid, who, reviewer, role, yes, who if role == "peer" else None))
        if stage == "draft":
            continue
        db.execute("UPDATE cycle SET status = 'launched', launched_at = now() - interval '3 days' WHERE id = %s", (cid,))
        db.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, 'launch', 'adm@x.test', 'test')", (cid,))
        db.execute("INSERT INTO notify_outbox (kind, cycle_id, recipient, slot, status) VALUES ('launched', %s, %s, 'once', 'sent')",
                   (cid, ANN))
        if stage == "launched":
            continue
        with db.transaction():
            db.execute("SET LOCAL session_replication_role = replica")
            db.execute("UPDATE cycle SET status = %s WHERE id = %s", ("abandoned" if stage == "abandoned" else "closed", cid))
        if stage == "cancelling":
            db.execute("INSERT INTO cycle_cancel_request (cycle_id, requested_by, reason) VALUES (%s, 'adm@x.test', 'why')", (cid,))
        if stage in ("cancelling", "abandoned"):
            continue
        for who in (ANN, BOB, CAT):
            db.execute("INSERT INTO report (cycle_id, reviewee, payload) VALUES (%s, %s, %s)",
                       (cid, who, sealed(db, cid, who, {"questions": [], "total": {}})))
        db.execute("INSERT INTO published_counts (cycle_id, received, destroyed) VALUES (%s, 9, 9)", (cid,))
        if stage == "published":  # one report only
            db.execute("UPDATE report SET released_at = now() WHERE cycle_id = %s AND reviewee = %s", (cid, ANN))
        if stage in ("released", "archived"):
            db.execute("UPDATE report SET released_at = now() WHERE cycle_id = %s", (cid,))
            db.execute("UPDATE cycle SET status = 'released' WHERE id = %s", (cid,))
        if stage == "archived":
            db.execute("SELECT set_cycle_archived(%s, 'adm@x.test', true)", (cid,))
    return ids


def test_the_upgrade_from_0_1_18_keeps_every_row_and_a_second_run_does_nothing(monkeypatch, capsys):
    name = "up018_" + uuid.uuid4().hex[:8]
    dsn = psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=name)
    files = sorted((f for f in apply_migrations.MIGRATIONS.iterdir() if f.name.endswith(".sql")), key=lambda f: f.name)
    monkeypatch.setenv("SURVEYS_OWNER_DATABASE_URL", dsn)
    monkeypatch.setenv("SURVEYS_EXPECTED_DB", name)
    monkeypatch.delenv("SURVEYS_OWNER_ROLE", raising=False)
    monkeypatch.setattr("sys.argv", ["apply_migrations"])
    with psycopg.connect(ADMIN_URL, autocommit=True) as server:
        server.execute(f'CREATE DATABASE "{name}"')
    try:
        with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as db:
            db.execute("CREATE TABLE schema_migrations (filename text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())")
            for f in (f for f in files if f.name < "0109"):  # 0.1.18
                with db.transaction():
                    db.execute("SELECT set_config('surveys.protocol_namespace', %s, true)", (protocol.namespace(),))
                    db.execute(f.read_text(encoding="utf-8"))
                    db.execute("INSERT INTO schema_migrations (filename) VALUES (%s)", (f.name,))
            ids = filled(db)
            before = everything(db)
            assert apply_migrations.main() == 0
            applied = [x.removeprefix("applied ") for x in capsys.readouterr().out.splitlines() if x.startswith("applied ")]
            assert applied == [f.name for f in files if f.name >= "0109"]
            after = everything(db)
            closed = [r for r in after["cycle_change"] if r["action"] == "close_access"]  # 0270: one line per archived cycle
            assert len(closed) == 1
            without = {**after, "cycle_change": [r for r in after["cycle_change"] if r not in closed]}
            for table, rows in before.items():  # the same rows; only new columns are allowed
                assert as_set(without[table], rows[0] if rows else None) == as_set(rows), table
            assert {t for t in set(after) - set(before) if after[t]} == {"score_rule", "recommendation", "recommendation_history",
                                                                         "cycle_closed_time",
                                                                         "pulse_admin_carried", "send_mode", "rule_switch"}  # 0285, 0305, 0325 (all off); 0186: of the finished cycles
            assert apply_migrations.main() == 0 and "applied" not in capsys.readouterr().out
            assert everything(db) == after
            columns = ("SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND table_name = 'cycle' "
                       "ORDER BY ordinal_position")
            assert db.execute(columns, ("view_as",)).fetchall() == db.execute(columns, ("public",)).fetchall()
            works_after_the_upgrade(db, ids)
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as server:
            server.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def works_after_the_upgrade(db, ids):
    db.execute("SET ROLE surveys_web")
    row = "SELECT * FROM cycle WHERE id = %s"
    # cycles from before: one publication, no waiting lists, the older formula, their own reminders
    for stage in STAGES[1:]:
        c = db.execute(row, (ids[stage],)).fetchone()
        assert (c["report_check"], c["score_rules"], c["self_cannot_rate"], c["reminder_middle"], c["reminder_days"], c["owner_rules"]) == (
            False, None, True, False, [2, 1], False), stage
    assert repo_nominate.approve_list(db, ids["launched"], ANN, mail("adm"), [mail("eve"), mail("hr")]) == "fixed"
    for stage, opened in (("closed", 3), ("published", 2)):
        assert repo_calibrate.release(db, ids[stage], mail("hr")) == opened
        assert repo_report.is_manager_of(db, mail("mgr"), ids[stage], BOB) and repo_report.is_reviewee(db, BOB, ids[stage], BOB)
    assert repo_report.get_report(db, ids["archived"], ANN) is None  # 0109: closed from the upgrade on
    assert repo_cycles.set_archived(db, ids["archived"], "adm@x.test", False)
    assert repo_report.get_report(db, ids["archived"], ANN) is None  # 0270: the restore alone reopens nothing
    assert repo_manage.set_access_closed(db, ids["archived"], "adm@x.test", False, "") == "ok"
    assert repo_report.get_report(db, ids["archived"], ANN)
    assert repo_cycles.set_archived(db, ids["archived"], "adm@x.test", True)
    assert repo_manage.delete_finished(db, ids["archived"], "adm@x.test", "TEST archived") == "ok"
    # the draft is launched by the new rules
    db.execute("RESET ROLE")  # the decision of the access page, written by the owner of the database
    decided(db, ids["draft"])
    db.execute("SET ROLE surveys_web")
    db.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (ids["draft"],))
    c = db.execute(row, (ids["draft"],)).fetchone()
    assert c["report_check"] and c["score_rules"]["formula"] == 3 and not c["self_cannot_rate"]
    lists = repo_nominate.peer_lists(db, ids["draft"])
    assert set(lists) == {ANN} and lists[ANN]["waits"]
    assert repo_nominate.approve_list(db, ids["draft"], ANN, mail("mgr"), [mail("eve"), mail("hr")]) == "ok"
