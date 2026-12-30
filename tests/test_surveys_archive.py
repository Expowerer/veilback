"""Archive, closed access and delete are separate (0270). Closed access: for every reader, published -> readable, closed
-> the answer of a cycle that does not exist, reopened -> the same again. The archive alone changes no report. Real Postgres as `surveys_web` (VEILBACK_TEST_PG_DSN); the
last test needs no database."""
import ast
import contextlib
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from veilback.core import notify as n
from veilback.jobs import notify_sender
from veilback.web import repo_calibrate, repo_cycles, repo_heatmap, repo_manage, repo_report
from veilback.web.settings import Settings
from veilback.web.web import create_app
from test_surveys_assistant import PG, both_rules, call, csrf_of, env, mail, rules, session  # noqa: F401 (env is a fixture)

needs_db = pytest.mark.skipif(not PG, reason="VEILBACK_TEST_PG_DSN not set")


def app_of(env):
    settings = Settings("postgresql://surveys_web@h/surveys_dev", "", "t", "", "s" * 32, "http://testserver",
                        test_mode=True, assistant=True, share_links=True, team_reports=True)
    return create_app(settings, connect=env.web)


def archive(env, cid, on=True):
    with env.web() as conn:
        assert repo_cycles.set_archived(conn, cid, "adm@x.test", on)


def close(env, cid, on=True):
    with env.web() as conn:
        assert repo_manage.set_access_closed(conn, cid, "adm@x.test", on, "why" if on else "") == "ok"


def post(client, path, **data):
    return client.post(path, data={**data, "csrf": client.csrf})


def browsers(app, *who):
    out = {}
    for person in who:
        out[person] = session(app, person)
        out[person].csrf = csrf_of(out[person])
    return out


def answer(response, cid):
    """A response without the id that was asked for: what an unknown id is compared with."""
    return response.status_code, response.text.replace(str(cid), "CID")


ANN = mail("ann")
READERS = (  # who, path of the page or file; {c} = the cycle
    ("ann", "/app/reports/{c}/" + ANN),
    ("ann", "/app/reports/{c}/" + ANN + "/export.csv"),
    ("ann", "/app/reports/{c}/" + ANN + "/print"),
    ("mgr", "/app/reports/{c}/" + ANN),
    ("mgr", "/app/reports/{c}/" + ANN + "/export.csv"),
    ("hr", "/app/reports/{c}/" + ANN),
    ("hr", "/app/reports/{c}/" + ANN + "/print"),
    ("hr", "/app/results/export.csv?cycle={c}"),
    ("hr", "/app/results?tab=cal&cycle={c}"),
    ("hr", "/app/results?tab=rel&cycle={c}"),
    ("hr", "/app/heatmap?cycle={c}"),
    ("hr", "/app/heatmap?tab=nb&cycle={c}"),
    ("exec", "/app/heatmap?cycle={c}"),
    ("exec", "/app/heatmap?tab=sum&cycle={c}"),
)


# What a new cycle still shows of these: no file with a person's scores, no print view of another's report for HR, no
# calibration tab.
NEW_READERS = tuple((who, path) for who, path in READERS
                    if not (path.endswith(ANN + "/export.csv") or (who == "hr" and path.endswith("/print"))
                            or "tab=cal" in path))


@needs_db
@both_rules
def test_every_page_and_file_answers_as_for_an_unknown_cycle_while_archived(env):
    cid = env.cycle("released")
    people = browsers(app_of(env), "ann", "mgr", "hr", "exec", "eve")
    before, shown = {}, []
    for who, path in READERS:
        unknown = uuid.uuid4()
        before[who, path] = answer(people[who].get(path.format(c=cid)), cid)
        differs = before[who, path] != answer(people[who].get(path.format(c=unknown)), unknown)
        if before[who, path][0] == 200 and differs:
            shown.append((who, path))
    assert shown == [r for r in READERS if not env.new_rules or r in NEW_READERS]
    close(env, cid)
    for who, path in READERS:
        unknown = uuid.uuid4()
        got = answer(people[who].get(path.format(c=cid)), cid)
        if env.new_rules and who == "hr" and path.startswith("/app/reports/"):
            # there the HR right is no relation to a report: HR is answered like a stranger (403), also while archived
            assert got == answer(people["eve"].get(path.format(c=cid)), cid) and got[0] == 403, (who, path)
        else:
            assert got == answer(people[who].get(path.format(c=unknown)), unknown), (who, path)
    close(env, cid, False)
    for who, path in shown:
        got = answer(people[who].get(path.format(c=cid)), cid)
        assert got[0] == 200, (who, path)
        if "export.csv" in path:  # figures: the same file again (the pages also carry the growing log of openings)
            assert got == before[who, path], (who, path)


@needs_db
@both_rules
def test_the_lists_leave_an_archived_cycle_out(env):
    cid = env.cycle("released")
    people = browsers(app_of(env), "ann", "mgr", "hr", "exec", "eve")
    shared = post(people["ann"], f"/app/reports/{cid}/{ANN}/share", recipient=mail("eve")).status_code
    assert shared == (403 if env.new_rules else 303)  # a report of a new cycle is passed on to nobody
    lists = (("ann", "/app/reports"), ("mgr", "/app/reports"), ("hr", "/app/reports"), ("eve", "/app/reports"),
             ("mgr", "/app/team"), ("hr", "/app/results"), ("exec", "/app/heatmap"))

    def mentions():
        return [str(cid) in people[who].get(path).text or "/app/shared/" in people[who].get(path).text
                for who, path in lists]

    there = mentions()
    assert there == [not (env.new_rules and who == "eve") for who, _ in lists]
    close(env, cid)
    assert mentions() == [False] * len(lists)
    close(env, cid, False)
    assert mentions() == there


def snapshot(env):
    return {table: env.db.execute(f"SELECT * FROM {table} ORDER BY 1, 2").fetchall()
            for table in ("report", "report_share", "report_potential", "report_access_override")}


@needs_db
def test_no_write_reaches_an_archived_report_and_the_shared_link_waits(env):
    cid = env.cycle("released")
    app = app_of(env)
    people = browsers(app, "ann", "hr", "eve")
    ann, hr, eve = people["ann"], people["hr"], people["eve"]
    report = f"/app/reports/{cid}/{ANN}"
    assert post(ann, report + "/share", recipient=mail("eve")).status_code == 303
    share = env.db.execute("SELECT id FROM report_share").fetchone()["id"]
    assert eve.get(f"/app/shared/{share}").status_code == 200

    def writes(c):
        base = f"/app/reports/{c}/{ANN}"
        return [post(ann, base + "/ack").status_code,
                post(ann, base + "/share", recipient=mail("bob")).status_code,
                post(hr, "/app/results/calibrate", cycle=str(c), **{f"c:{ANN}": "2.0", f"w:{ANN}": "r"}).status_code,
                post(hr, "/app/results/release", cycle=str(c), all="1").status_code,
                post(hr, "/app/results/access", cycle=str(c), reviewee=ANN, manager=mail("boss")).status_code,
                post(hr, "/app/heatmap/potential", cycle=str(c), person="k-ann", potential="high").status_code]

    close(env, cid)
    held = snapshot(env)
    assert eve.get(f"/app/shared/{share}").status_code == eve.get("/app/shared/999999").status_code == 403
    assert post(ann, f"{report}/share/{share}/withdraw").status_code \
        == post(ann, f"{report}/share/999999/withdraw").status_code == 403
    assert writes(cid) == writes(uuid.uuid4())
    assert snapshot(env) == held
    with env.web() as conn:
        assert repo_calibrate.list_state(conn, cid) == {}
        for call_ in (lambda: repo_calibrate.save_calibration(conn, cid, "hr", [(ANN, None, "r")]),
                      lambda: repo_calibrate.release(conn, cid, "hr", ANN)):
            with pytest.raises(repo_calibrate.NotClosed):
                call_()
        with pytest.raises(repo_heatmap.NotReleased):
            repo_heatmap.set_potential(conn, cid, "k-ann", "high", "hr")

        def sql(statement, *args):
            return list(conn.execute(statement, args).fetchone().values())[0]

        args = (ANN, cid, ANN)
        assert sql("SELECT report_share_relation(%s, %s, %s)", *args) is None
        assert sql("SELECT report_share_create(%s, %s, %s, %s)", *args, mail("bob")) == "refused"
        assert sql("SELECT report_share_withdraw(%s, %s)", ANN, share) is False
        assert sql("SELECT report_share_open(%s, %s, NULL)", mail("eve"), share) is False
        assert sql("SELECT count(*) FROM report_share_ended(%s, %s, %s)", *args) == 0
    close(env, cid, False)
    assert eve.get(f"/app/shared/{share}").status_code == 200
    assert writes(cid)[:2] == [303, 303]
    assert post(ann, f"{report}/share/{share}/withdraw").status_code == 303


@needs_db
@both_rules
def test_the_queries_that_read_results_give_nothing_themselves(env):
    """A page opened before the archive click: the query that reads the payload checks, not only the one before it."""
    cid = env.cycle("released")

    def read(conn):
        return [repo_report.get_report(conn, cid, ANN), repo_report.is_reviewee(conn, ANN, cid, ANN),
                repo_report.is_manager_of(conn, mail("mgr"), cid, ANN),
                repo_report.team_reports(conn, cid, ANN, mail("hr"), True),
                repo_report.list_visible(conn, mail("hr"), True), repo_heatmap.load(conn, cid)[1],
                repo_heatmap.load_nine(conn, cid), repo_heatmap.latest_cycle(conn, cid), repo_calibrate.get_cycle(conn, cid)]

    with env.web() as conn:
        assert all(read(conn))
        close(env, cid)
        assert not any(read(conn))
        close(env, cid, False)
        assert all(read(conn))


@needs_db
@both_rules
def test_a_later_report_takes_no_figures_from_an_archived_cycle(env):
    old, new = env.cycle("released"), env.cycle("released")
    ann = browsers(app_of(env), "ann")["ann"]
    name = env.db.execute("SELECT name FROM cycle WHERE id = %s", (old,)).fetchone()["name"]
    url = f"/app/reports/{new}/{ANN}"
    files = [url] if env.new_rules else [url, url + "/export.csv"]  # a new cycle gives no file with a person's scores
    assert all(name in ann.get(x).text for x in files)
    close(env, old)
    assert not any(name in ann.get(x).text for x in files)
    with env.web() as conn:
        assert repo_report.earlier_report(conn, new, ANN, ANN, False) is None
    close(env, old, False)
    assert name in ann.get(url).text


@needs_db
@both_rules
def test_the_assistant_answers_as_for_an_unknown_cycle(env):
    cid = env.cycle("released")
    app = app_of(env)
    keys = {who: env.connect_assistant(who) for who in ("ann", "mgr", "hr", "exec")}
    c, person = {"cycle": str(cid)}, {"person": ANN}
    one = (("ann", "my_report", c), ("mgr", "team_report", {**c, **person}), ("hr", "report", {**c, **person}),
           ("hr", "cycle_reports", c), ("exec", "heatmap", c), ("exec", "cycle_summary", c))
    listed = (("ann", "my_reports"), ("mgr", "team_reports"))

    def read():
        return ([call(app, keys[who], tool, **args)[0] is not None for who, tool, args in one]
                + [str(cid) in call(app, keys[who], tool)[1] for who, tool in listed])

    # in a new cycle an assistant answers only about the person's own report
    there = [True] + [False] * 5 + [True, False] if env.new_rules else [True] * 8
    assert read() == there
    close(env, cid)
    assert read() == [False] * 8
    for who, tool, args in one:
        unknown = {**args, "cycle": str(uuid.uuid4())}
        assert call(app, keys[who], tool, **args)[1] == call(app, keys[who], tool, **unknown)[1], tool
    close(env, cid, False)
    assert read() == there


@needs_db
def test_report_mail_is_held_while_archived_and_goes_out_once_after_the_restore(env, monkeypatch):
    cid = env.cycle("released")
    sent = []
    monkeypatch.setattr(notify_sender.wiring, "notifier", lambda: SimpleNamespace(send=None, blocked_errors=(), send_errors=()))  # `send` is passed in

    def run(step):
        with env.web() as conn:
            conn.execute("RESET ROLE")
            conn.execute("SET ROLE surveys_notify")
            return step(conn, datetime.now(timezone.utc))

    def queue(later=timedelta(0)):
        return run(lambda c, now: notify_sender.queue_events(c, now + later, share_links=True))[n.REPORT_RELEASED]

    def send():
        config = {"webhook_url": "https://x.test", "mode": "live", "allowlist": [], "link": "https://s/app/", "secret": "s", "dev_env": False,
                  "share_links": True}
        sent.clear()
        run(lambda c, now: notify_sender.send_pending(c, now, config,
                                                      send=lambda url, payload, **kw: sent.append(payload) or SimpleNamespace(status="sent")))
        return len(sent)

    def waiting():
        return env.db.execute("SELECT count(*) AS n FROM notify_outbox WHERE kind = 'report_released' "
                              "AND status = 'pending'").fetchone()["n"]

    close(env, cid)  # before the sender ever ran
    assert queue(timedelta(days=3)) == 0  # published long ago (an upgrade, mail switched on): never announced
    assert queue() == 4
    env.db.execute("DELETE FROM notify_outbox WHERE kind <> 'report_released'")
    assert send() == 0 and waiting() == 4
    close(env, cid, False)
    assert queue(timedelta(days=3)) == 0 and send() == 4  # restored after the two days
    assert queue() == 0 and send() == 0


@needs_db
def test_a_report_mail_is_held_when_the_archive_click_comes_during_the_pass(env, monkeypatch):
    cid = env.cycle("released")
    monkeypatch.setattr(notify_sender.wiring, "notifier", lambda: SimpleNamespace(send=None, blocked_errors=(), send_errors=()))
    sent = []

    def send(url, payload, **kw):
        if not sent:
            close(env, cid)
        sent.append(payload)
        return SimpleNamespace(status="sent")

    with env.web() as conn:
        conn.execute("RESET ROLE")
        conn.execute("SET ROLE surveys_notify")
        now = datetime.now(timezone.utc)
        assert notify_sender.queue_events(conn, now)[n.REPORT_RELEASED] == 4
        env.db.execute("DELETE FROM notify_outbox WHERE kind <> 'report_released' OR cycle_id <> %s", (cid,))
        notify_sender.send_pending(conn, now, {"webhook_url": "https://x.test", "mode": "live", "allowlist": [], "secret": "s",
                                               "link": "https://s/app/", "dev_env": False}, send=send)
    left = env.db.execute("SELECT count(*) AS n FROM notify_outbox WHERE cycle_id = %s AND status = 'pending'", (cid,))
    assert len(sent) == 1 and left.fetchone()["n"] == 3


@needs_db
@both_rules
def test_the_archive_alone_changes_nothing_about_reports(env):
    cid = env.cycle("released")
    people = browsers(app_of(env), "adm", "ann", "mgr", "hr", "exec")

    def pages():
        return [(who, path, people[who].get(path.format(c=cid)).status_code) for who, path in READERS]

    before = pages()
    archive(env, cid)
    assert pages() == before and before[0][2] == 200
    with env.web() as conn:
        assert repo_report.get_report(conn, cid, ANN)
    assert str(cid) in people["ann"].get("/app/reports").text
    assert str(cid) not in people["adm"].get("/app/admin/cycles").text  # only the list of cycles
    assert str(cid) in people["adm"].get("/app/admin/cycles?view=archive").text
    archive(env, cid, False)
    assert str(cid) in people["adm"].get("/app/admin/cycles").text and pages() == before


@needs_db
def test_closing_the_access_needs_a_reason_is_logged_and_is_for_an_administrator(env):
    cid = env.cycle("released")
    people = browsers(app_of(env), "adm", "hr", "ann")
    url = f"/app/admin/manage/{cid}/report-access"
    for who in ("hr", "ann"):
        assert post(people[who], url, action="close", reason="x").status_code == 403
    adm, ann = people["adm"], people["ann"]
    assert post(adm, url, action="close", reason="  ").status_code == 400
    assert post(adm, url, action="close", reason="complaint 7").status_code == 303
    assert post(adm, url, action="close", reason="again").status_code == 409
    assert ann.get(f"/app/reports/{cid}/{ANN}").status_code == 403
    assert "complaint 7" in adm.get(f"/app/admin/manage/{cid}").text
    assert post(adm, url, action="open").status_code == 303
    assert ann.get(f"/app/reports/{cid}/{ANN}").status_code == 200
    log = env.db.execute("SELECT action, actor, detail, at FROM cycle_change WHERE cycle_id = %s ORDER BY id", (cid,)).fetchall()
    assert [(r["action"], r["actor"], r["detail"]) for r in log] == [
        ("close_access", "adm@x.test", "complaint 7"), ("open_access", "adm@x.test", "")]
    assert all(r["at"] for r in log)
    with env.web() as conn:  # only a finished cycle
        assert repo_manage.set_access_closed(conn, env.cycle("closed"), "adm@x.test", True, "x") == "status"


@needs_db
def test_the_list_shows_new_cycles_first(env):
    old, new = env.cycle("released"), env.cycle("draft")
    env.db.execute("UPDATE cycle SET created_at = now() - interval '1 day' WHERE id = %s", (old,))
    env.db.execute("UPDATE cycle SET name = 'ZZZ, the last name' WHERE id = %s", (new,))
    with env.web() as conn:
        assert [r["id"] for r in repo_cycles.list_cycles(conn)] == [new, old]


@needs_db
def test_the_upgrade_keeps_an_archived_cycle_closed(monkeypatch):
    import psycopg
    from psycopg.conninfo import make_conninfo

    from veilback.core import protocol
    from veilback.jobs import apply_migrations

    name = "vb_upg_" + uuid.uuid4().hex[:8]
    files = sorted((f for f in apply_migrations.MIGRATIONS.iterdir() if f.name.endswith(".sql")), key=lambda f: f.name)
    with psycopg.connect(PG, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    try:
        with psycopg.connect(make_conninfo(PG, dbname=name), autocommit=True) as db:
            def apply(some):
                for f in some:
                    with db.transaction():
                        db.execute("SELECT set_config('surveys.protocol_namespace', %s, true)", (protocol.namespace(),))
                        db.execute(f.read_text(encoding="utf-8"))

            apply(f for f in files if f.name < "0270")
            with db.transaction():
                db.execute("SET LOCAL session_replication_role = replica")
                kept, listed = [db.execute("INSERT INTO cycle (name, status, launched_at, archived_at) VALUES "
                                           "(%s, 'released', now(), %s) RETURNING id", (n_, at)).fetchone()[0]
                                for n_, at in (("TEST old", datetime.now(timezone.utc)), ("TEST open", None))]
            apply(f for f in files if f.name >= "0270")
            got = {r[0]: r[1:] for r in db.execute("SELECT id, access_closed_at = archived_at, access_closed_by, "
                                                   "access_closed_reason IS NOT NULL, created_at IS NOT NULL FROM cycle")}
            assert got[kept] == (True, "", True, True) and got[listed] == (None, None, False, True)
            assert db.execute("SELECT cycle_id, action FROM cycle_change").fetchall() == [(kept, "close_access")]
            # no rule of the database about access still reads the archive
            left = {r[0] for r in db.execute("SELECT proname FROM pg_proc WHERE pronamespace = 'public'::regnamespace "
                                             "AND prosrc LIKE '%archived_at%'")}
            assert left == {"set_cycle_archived", "delete_finished_cycle", "cycle_delete_guard", "peer_choice_waiting",
                            "peer_approval_waiting"}
            assert "archived_at" not in db.execute("SELECT pg_get_viewdef('report_share_live'::regclass)").fetchone()[0]
    finally:
        with psycopg.connect(PG, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


SRC = Path(__file__).resolve().parent.parent / "src" / "veilback"
# a query of the `report` table (not report_share / _version / _potential ...)
READS = re.compile(r"\b(?:FROM|JOIN|UPDATE)\s+report\b")
CLOSED = re.compile(r"OPEN_REPORT|\bCYCLE_OPEN\b|CYCLE_ACCESS_CLOSED|access_closed_at|\b_OPEN\b")  # _OPEN = repo_assistant, has the column
NEEDS_NO_RULE = {  # (file, function or module constant): why
    ("jobs/retention_purge.py", "_REPORT_AGED"): "the purge must find archived cycles",
    ("jobs/notify_sender.py", "RELEASED_SQL"): "queued while closed, held by send_pending until reopened",
    ("web/holders.py", "OPEN_CYCLE"): "whether a report exists, of a launched or closed cycle",
    ("web/repo_unlock.py", None): "whether a report exists, of a launched or closed cycle",
    ("web/repo_report.py", "removed_reports"): "only whether a report exists at all; reads no result",
    ("web/repo_receipt.py", "has_reports"): "receipts are not affected",
    ("web/repo_viewlog.py", "record"): "writes the log line of a report that was already read",
    ("web/repo_viewlog.py", "openings"): "the log; shown only for a cycle results.latest_cycle returned",
    ("web/repo_calibrate.py", "save_calibration"): "under lock_closed, which refuses closed access",
    ("web/repo_calibrate.py", "release"): "under lock_closed, which refuses closed access",
    ("web/repo_report_check.py", "_write"): "under lock_closed, which refuses closed access",
    ("web/screens/results.py", "load_unanswered"): "names without a report, of a cycle latest_cycle returned",
    ("web/repo_share.py", "section"): "through report_share_live, which leaves closed cycles out (0109, 0270)",
    ("web/repo_share.py", "shared_with_me"): "through report_share_live, which leaves closed cycles out (0109, 0270)",
    ("web/report_files.py", "made"): "who took a file, on the person's own report that was already read; reads no result",
}


def units(path):
    """(name, source) of every top-level or nested function and of every module-level assignment."""
    text = path.read_text(encoding="utf-8")
    tree = ast.parse(text)
    for node in tree.body:
        if isinstance(node, ast.Assign):
            yield getattr(node.targets[0], "id", None), ast.get_source_segment(text, node)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not any(isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef)) for x in ast.walk(node) if x is not node):
                yield node.name, ast.get_source_segment(text, node)


def test_a_new_query_of_reports_must_say_what_it_does_with_an_archived_cycle():
    """A function that reads `report` carries the rule (web/repo_report.OPEN_REPORT) or is named above with a reason.
    Coarse on purpose: a second query in a function that has the rule once is not seen."""
    found, missing = set(), []
    for path in sorted([*SRC.glob("web/**/*.py"), *SRC.glob("jobs/*.py")]):
        rel = path.relative_to(SRC).as_posix()
        for name, source in units(path):
            if not READS.search(source) or CLOSED.search(source):
                continue
            key = (rel, name) if (rel, name) in NEEDS_NO_RULE else (rel, None)
            found.add(key)
            if key not in NEEDS_NO_RULE:
                missing.append(f"{rel}: {name}")
    assert not missing, "reads of `report` without the archive rule: " + ", ".join(missing)
    assert not set(NEEDS_NO_RULE) - found, "no longer needed: " + str(set(NEEDS_NO_RULE) - found)
