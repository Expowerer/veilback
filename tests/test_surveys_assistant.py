"""The personal assistant connection (screens/assistant.py, migration 0106): for every viewer and stage a tool gives
nothing the screen does not give, never a comment, and nothing at all without the right, the switch and the log row.
On a real Postgres, as `surveys_web`. Needs VEILBACK_TEST_PG_DSN."""
import contextlib
import html
import json
import logging
import os
import re
import uuid

import pytest
from fastapi.testclient import TestClient

from older_cycle import decided, older_rules, one_step
from veilback.jobs import apply_migrations
from veilback.web import repo_assistant, repo_cycles, repo_viewlog
from veilback.web.screens import assistant
from veilback.web.screens.report import build_view
from veilback.web.screens.shell import templates
from veilback.web.settings import Settings, load_settings
from veilback.web.web import create_app
from sealed import sealed
from test_surveys_web_shell import STATE, FakeMsal

PG = os.environ.get("VEILBACK_TEST_PG_DSN")
pytestmark = pytest.mark.skipif(not PG, reason="VEILBACK_TEST_PG_DSN not set")

PEOPLE = {  # who: (manager, department, scope)
    "ann": ("mgr", "Dev", None), "bob": ("mgr", "Dev", None), "cat": ("boss", "Dev", None),
    "dan": ("boss", "Small", None), "mgr": (None, "Lead", None), "boss": (None, "Lead", None),
    "hr": (None, "People", "surveys_hr"), "exec": (None, "Board", "surveys_exec"),
    "adm": (None, "People", "surveys_admin"), "box": (None, "People", "surveys_ninebox"),
    "key": (None, "People", "surveys_key_holder"), "eve": (None, "Other", None)}
REVIEWED = ("ann", "bob", "cat", "dan")
VIEWERS = ("ann", "mgr", "hr", "exec", "adm", "box", "key", "eve")
WORDS = ("zzSELF", "zzMANAGER", "zzPEER", "zzTHEME", "zzOPEN", "zzREASON", "zzOPENQUESTION")


def mail(who):
    return f"{who}@x.test"


def payload(seed):
    def cell(mean, n, band=None):
        return {"shown": True, "mean": mean, "n": n, **({"band": band} if band else {})}

    groups = {"self": cell(4.0 + seed / 10, 1), "manager": cell(3.0 + seed / 10, 1), "peer": cell(3.5, 4, "mixed"),
              "report": {"shown": False}}
    themes = {"peer": {"src": "ai", "items": [{"title": "zzTHEME", "summary": "zzTHEME", "count": 4}]}}
    return {"questions": [
        {"question": "q1", "groups": groups, "average": cell(3.6, 5),
         "comments": {"self": ["zzSELF"], "manager": ["zzMANAGER"], "peer": ["zzPEER"]}, "themes": themes},
        {"question": "q2", "groups": {"peer": {"shown": True, "n": 4}}, "comments": {"peer": ["zzOPEN"]}}],
        "total": {"groups": groups, "average": cell(3.6, 5)}, "ai": {"hidden_some": True}}


@pytest.fixture(params=[False, True], ids=["older", "new"])
def rules(request, env):
    """A test of rights, privacy, figures or letters runs for a cycle of before 0190 and for a new one."""
    env.new_rules = request.param
    return request.param


both_rules = pytest.mark.usefixtures("rules")


class Env:
    def __init__(self, db, dsn):
        self.db, self.dsn = db, dsn
        self.new_rules = False  # what `cycle` launches by; the `rules` fixture runs a test under both
        for who, (manager, _, scope) in PEOPLE.items():
            db.execute("INSERT INTO directory (work_email, display_name, manager_email, department, person_key) "
                       "VALUES (%s, %s, %s, %s, %s)", (mail(who), who.title(), manager and mail(manager),
                                                        PEOPLE[who][1], "k-" + who))
            if scope:
                db.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, %s, %s)",
                           (mail(who), scope, "k-" + who))

    def web(self):
        conn = self.db.__class__.connect(self.dsn, autocommit=True, row_factory=self.db.row_factory)
        conn.execute("SET ROLE surveys_web")
        return conn

    def cycle(self, stage="released", level="full", switch=True, view="full", hr=True, steps=False, new_rules=None):
        """stage: draft | launched | closed (reports written, not published) | published | released. `steps` = launched from
        0120 on: HR checks a report first; else a cycle of an earlier version."""
        cid = self.db.execute(
            "INSERT INTO cycle (name, status, report_access_level, assistant_access, manager_report_view, hr_sees_comments, free_text)"
            " VALUES (%s, 'draft', %s, %s, %s, %s, true) RETURNING id",
            (f"TEST {stage} {uuid.uuid4().hex[:4]}", level, switch, view, hr)).fetchone()["id"]
        for position, (qid, scored) in enumerate((("q1", True), ("q2", False)), 1):
            self.db.execute("INSERT INTO cycle_question (cycle_id, question_id, position, text, has_comment, scored) "
                            "VALUES (%s, %s, %s, %s, true, %s)",
                            (cid, qid, position, "Question one" if scored else "zzOPENQUESTION", scored))
        if stage == "draft":
            return cid
        for who in REVIEWED:
            for reviewer, role in ((who, "self"), (PEOPLE[who][0], "manager")):
                self.db.execute("INSERT INTO participant (cycle_id, reviewer, reviewee, role, approved) "
                                "VALUES (%s, %s, %s, %s, true)", (cid, mail(reviewer), mail(who), role))
        new_rules = self.new_rules if new_rules is None else new_rules
        if new_rules and self.new_rules:  # HR reads scores only from the cycle's own list (0191)
            self.db.execute("INSERT INTO cycle_hr_viewer (cycle_id, person_key) VALUES (%s, 'k-hr')", (cid,))
        if new_rules:
            decided(self.db, cid)  # as the launch page requires: each one's manager receives the report
        with contextlib.nullcontext() if new_rules else older_rules(self.db):
            self.db.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
        # a test with the `older` fixture around a new-rules run would silently test the old rules
        assert not new_rules or self.db.execute("SELECT owner_rules FROM cycle WHERE id = %s", (cid,)).fetchone()["owner_rules"],\
            "asked for new rules inside `older_rules`"
        if not steps:
            one_step(self.db, cid)
        if stage == "launched":
            return cid
        self.db.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
        for seed, who in enumerate(REVIEWED):
            email = mail(who)
            self.db.execute(
                "INSERT INTO report (cycle_id, reviewee, payload, calibrated, calibration_reason, department) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (cid, email, sealed(self.db, cid, email, payload(seed)), sealed(self.db, cid, email, 3.9, "calibrated"),
                 sealed(self.db, cid, email, "zzREASON", "calibration_reason"), PEOPLE[who][1]))
        if steps and stage in ("published", "released"):
            self.db.execute("UPDATE report SET checked_at = now(), checked_by = %s WHERE cycle_id = %s", (mail("hr"), cid))
        if stage in ("published", "released"):
            self.db.execute("UPDATE report SET released_at = now() WHERE cycle_id = %s", (cid,))
        if stage == "released":
            self.db.execute("INSERT INTO published_counts (cycle_id, destroyed) VALUES (%s, 8)", (cid,))
            self.db.execute("UPDATE cycle SET status = 'released' WHERE id = %s", (cid,))
        return cid

    def connect_assistant(self, who, days=30, account=None):
        secret = "svy_test_" + uuid.uuid4().hex
        with self.web() as conn:
            assert repo_assistant.create(conn, "k-" + who, *(account or (None, None)), "test", secret, days)
        return secret

    def views(self):
        return [(r["actor"], r["detail"]) for r in self.db.execute(
            "SELECT actor, detail FROM cycle_audit WHERE action = 'report_view' ORDER BY id").fetchall()]


@pytest.fixture
def env(monkeypatch):
    import psycopg
    from psycopg.conninfo import make_conninfo
    from psycopg.rows import dict_row

    name = "vb_asst_" + uuid.uuid4().hex[:8]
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


def app_of(env, on=True, test_mode=True, msal=None):
    settings = Settings("postgresql://surveys_web@h/surveys_dev", "", "t", "", "s" * 32, "http://testserver",
                        test_mode=test_mode, assistant=on)
    if test_mode:
        return create_app(settings, connect=env.web)
    return create_app(settings, connect=env.web, msal_app=msal)


def session(app, who):
    client = TestClient(app, follow_redirects=False)
    client.get("/app/login")
    token = re.search(r'name="csrf" value="([^"]+)"', client.get("/app/login").text).group(1)
    assert client.post("/app/test-login", data={"email": mail(who), "csrf": token}).status_code == 303
    return client


def csrf_of(client):
    return re.search(r'name="csrf" value="([^"]+)"', client.get("/app/account").text).group(1)


def rpc(app, secret, method, params=None, msg_id=1, raw=None):
    client = TestClient(app, follow_redirects=False)  # a fresh client: no cookie
    body = raw if raw is not None else json.dumps(
        {"jsonrpc": "2.0", "id": msg_id, "method": method, **({"params": params} if params is not None else {})})
    headers = {"Authorization": f"Bearer {secret}"} if secret else {}
    return client.post("/app/assistant", content=body, headers={**headers, "Content-Type": "application/json"})


def call(app, secret, tool, **args):
    response = rpc(app, secret, "tools/call", {"name": tool, "arguments": args})
    assert response.status_code == 200 and "set-cookie" not in response.headers, response.status_code
    result = response.json()["result"]
    return None if result["isError"] else result["structuredContent"], response.text


def context_of(browser, path):
    """What the screen handed to its template (the test banner middleware drops TestClient's own copy)."""
    seen = []
    real = templates.TemplateResponse
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(templates, "TemplateResponse", lambda *a, **kw: seen.append(a[2]) or real(*a, **kw))
        assert browser.get(path).status_code == 200
    return seen[-1]


def screen_rows(page):
    """The figure cells of the report page's score table, as words."""
    table = re.search(r'<div class="tablewrap"><table>(.*?)</table>', page, re.S).group(1)
    out = []
    for row in re.findall(r"<tr([^>]*)>(.*?)</tr>", table, re.S)[1:]:
        cells = [re.sub(r'<div class="small" id="calibrated">.*?</div>', "", c, flags=re.S)
                 for c in re.findall(r"<td>(.*?)</td>", row[1], re.S)]
        words = [" ".join(html.unescape(re.sub(r"<[^>]+>", " ", c)).split()) for c in cells]
        out.append(words if "competency" in row[0] else words[1:])
    return out


def tool_rows(data):
    def word(c):
        return c.get("text") or " ".join(x for x in (c["value"], c.get("band")) if x)

    def line(f):
        team = [word(f["team_average"])] if "team_average" in f else []
        diff = [f["difference"] or "—"] if has_diff else []
        return [word(f["average"]), *team, *(word(f["groups"][g["key"]]) for g in data["groups"]), *diff]

    every = [*(q for s in data["sections"] for q in s["questions"]), data["total"]]
    has_diff = any(f["difference"] for f in every[:-1])
    out = []
    for s in data["sections"]:
        if s["competency"]:
            out.append(line(s["competency_figures"]))
        out += [line(q) for q in s["questions"]]
    return [*out, line(data["total"])]


ALLOWED_KEYS = {"notice", "cycle", "cycle_id", "name", "person", "published", "updated", "left_company", "groups", "key",
                "title", "n", "anonymous", "sections", "competency", "competency_figures", "questions", "question",
                "average", "difference", "team_average", "status", "value", "band", "text", "total", "after_calibration",
                "self", "manager", "peer", "report", "reports", "columns", "departments", "department", "hidden",
                "values", "departments_shown", "departments_hidden", "strong", "weak", "competencies", "gaps",
                "mean", "gap", "lowest", "highest", "warning"}


def keys_of(value):
    if isinstance(value, dict):
        return set(value) | set().union(*(keys_of(v) for v in value.values()), set())
    return set().union(*(keys_of(v) for v in value), set()) if isinstance(value, list) else set()


def clean(data, text):
    assert not [w for w in WORDS if w in text], text
    assert keys_of(data) <= ALLOWED_KEYS, keys_of(data) - ALLOWED_KEYS


@both_rules
@pytest.mark.parametrize("stage", ["draft", "launched", "closed", "published", "released"])
def test_for_every_viewer_and_stage_a_tool_gives_what_the_screen_gives_and_no_more(env, stage):
    cid = env.cycle(stage)
    app = app_of(env)
    for who in VIEWERS:
        browser, secret = session(app, who), env.connect_assistant(who)
        for person in ("ann", "cat"):
            page = browser.get(f"/app/reports/{cid}/{mail(person)}")
            others = not env.new_rules  # in a new cycle an assistant answers only about the person's own report
            tools = [("report", {"cycle": str(cid), "person": mail(person)}, others and who == "hr")]
            if who == person:
                tools.append(("my_report", {"cycle": str(cid)}, True))
            if (who, person) == ("mgr", "ann"):
                tools.append(("team_report", {"cycle": str(cid), "person": mail(person)}, others))
            for tool, args, has_tool in tools:
                data, text = call(app, secret, tool, **args)
                clean(data, text)
                assert (data is not None) == (has_tool and page.status_code == 200), (who, person, tool, page.status_code)
                if data is None:
                    assert "3." not in json.loads(text)["result"]["content"][0]["text"]
                    continue
                assert tool_rows(data) == screen_rows(page.text), (who, person, tool)
                assert data["person"] == {"name": person.title(), "person": mail(person)}
                assert data["after_calibration"] == "3.9" and data["cycle"]["cycle_id"] == str(cid)
                assert data["published"] in data["notice"]
        shows = stage == "released" and who in ("hr", "exec") and not env.new_rules  # nothing about others there
        for tool in ("heatmap", "cycle_summary"):
            data, text = call(app, secret, tool, cycle=str(cid))
            clean(data, text)
            assert (data is not None) == shows, (who, tool)
        if shows:
            data, _ = call(app, secret, "heatmap", cycle=str(cid))
            context = context_of(browser, f"/app/heatmap?cycle={cid}")
            assert data["columns"] == context["heat_head"]
            assert [(d["department"], d["reports"], d["hidden"], [v.get("value") for v in d["values"]])
                    for d in data["departments"]] == \
                   [(t["team"], t["n"], t["hidden"], [c and c["text"] for c in t["cells"]]) for t in context["heat"]]
            small = next(d for d in data["departments"] if d["department"] == "Small")
            assert small == {"department": "Small", "reports": None, "hidden": True, "values": []}
            digest, _ = call(app, secret, "cycle_summary", cycle=str(cid))
            seen = context_of(browser, f"/app/heatmap?tab=sum&cycle={cid}")["summary"]
            assert (digest["reports"], digest["departments_shown"], digest["departments_hidden"]) == \
                   (seen["reports"], seen["teams"], seen["hidden_teams"])
            for key in ("strong", "weak"):
                assert digest[key] == [{"title": x["title"], "mean": x["mean"]} for x in seen[key]]
            assert digest.get("competencies", []) == [{"title": x["title"], "mean": x["mean"]} for x in seen["plain"]]
            assert [(x["title"], x["gap"]) for x in digest["gaps"]] == [(x["title"], x["gap"]) for x in seen["gaps"]]


@both_rules
def test_the_lists_hold_only_what_the_report_list_holds(env):
    cid = env.cycle("released")
    off = env.cycle("released", switch=False)
    low = env.cycle("released", level="share")
    app = app_of(env)
    want = {"ann": (["ann"], [], None), "mgr": ([], ["ann", "bob"], None), "hr": ([], [], list(REVIEWED)),
            "eve": ([], [], None), "exec": ([], [], None)}
    if env.new_rules:  # an assistant answers only about the person's own report
        want = {who: (own, [], None) for who, (own, _, _) in want.items()}
    for who, (own, team, every) in want.items():
        secret = env.connect_assistant(who)
        data, text = call(app, secret, "my_reports")
        assert [r["cycle_id"] for r in data["reports"]] == [str(cid)] * len(own)
        clean(data, text)
        data, text = call(app, secret, "team_reports")
        assert sorted(r["person"] for r in data["reports"]) == [mail(p) for p in team]
        assert {r["cycle_id"] for r in data["reports"]} <= {str(cid)}
        clean(data, text)
        data, text = call(app, secret, "cycle_reports", cycle=str(cid))
        assert (data and sorted(r["person"] for r in data["reports"])) == (every and sorted(map(mail, every)))
        clean(data, text)
    hr = env.connect_assistant("hr")
    for closed in (off, low, uuid.uuid4()):
        for tool, args in (("cycle_reports", {}), ("report", {"person": mail("ann")}), ("heatmap", {}),
                           ("cycle_summary", {}), ("my_report", {}), ("team_report", {"person": mail("ann")})):
            assert call(app, hr, tool, cycle=str(closed), **args)[0] is None


@both_rules
@pytest.mark.parametrize("level,switch", [("view", True), ("share", True), ("full", False)])
def test_a_cycle_below_full_or_switched_off_gives_nothing_to_anybody(env, level, switch):
    cid = env.cycle("released", level=level, switch=switch)
    app = app_of(env)
    for who, tool, args in (("ann", "my_report", {}), ("mgr", "team_report", {"person": mail("ann")}),
                            ("hr", "report", {"person": mail("ann")}), ("exec", "heatmap", {})):
        secret = env.connect_assistant(who)
        assert session(app, who).get(f"/app/reports/{cid}/{mail('ann')}").status_code == (403 if who == "exec" else 200)
        assert call(app, secret, tool, cycle=str(cid), **args)[0] is None
        for listing in ("my_reports", "team_reports"):
            assert call(app, secret, listing)[0]["reports"] == []


@both_rules
def test_a_person_who_left_is_read_only_by_hr_and_their_own_connection_dies(env):
    cid = env.cycle("released")
    app = app_of(env)
    ann, mgr, hr = (env.connect_assistant(w) for w in ("ann", "mgr", "hr"))
    args = {"cycle": str(cid), "person": mail("ann")}
    others = not env.new_rules  # in a new cycle an assistant answers about nobody else, HR included
    assert bool(call(app, mgr, "team_report", **args)[0]) is others
    env.db.execute("DELETE FROM directory_grant WHERE person_key = 'k-ann'")
    env.db.execute("DELETE FROM directory WHERE person_key = 'k-ann'")
    assert rpc(app, ann, "ping").status_code == 401
    assert call(app, mgr, "team_report", **args)[0] is None
    assert [r["person"] for r in call(app, mgr, "team_reports")[0]["reports"]] == ([mail("bob")] if others else [])
    left = call(app, hr, "report", **args)[0]
    assert left["left_company"] is True if others else left is None


def test_no_such_person_and_not_yours_are_the_same_answer_and_cost(env, monkeypatch):
    cid = env.cycle("released")
    app = app_of(env)
    mgr, eve = env.connect_assistant("mgr"), env.connect_assistant("eve")
    opened = []
    from veilback.web import repo_report
    real = repo_report.get_report
    monkeypatch.setattr(repo_report, "get_report", lambda *a: opened.append(a) or real(*a))
    for secret, tool in ((mgr, "team_report"), (eve, "report"), (eve, "team_report")):
        theirs = call(app, secret, tool, cycle=str(cid), person=mail("cat"))[1]
        nobody = call(app, secret, tool, cycle=str(cid), person=mail("nobody"))[1]
        assert theirs == nobody
        assert call(app, secret, tool, cycle="not-a-cycle", person=mail("cat"))[1] == nobody
    assert opened == []  # a refusal never reads or decrypts a report


def test_revoked_expired_wrong_and_cookie_only_are_refused_alike(env, caplog):
    cid = env.cycle("released")
    app = app_of(env)
    caplog.set_level(logging.DEBUG)
    secret, old = env.connect_assistant("ann"), env.connect_assistant("ann")
    env.db.execute("UPDATE assistant_connection SET expires_at = now() - interval '1 second' WHERE secret_hash = %s",
                   (repo_assistant.secret_hash(old),))
    browser = session(app, "ann")
    cookie_only = browser.post("/app/assistant", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
    answers = [rpc(app, s, "ping") for s in (old, "svy_wrong", None, "x" * 500)] + [cookie_only]
    assert {(a.status_code, a.content) for a in answers} == {(401, b"")}
    assert call(app, secret, "my_report", cycle=str(cid))[0]
    row = context_of(browser, "/app/account")["assistant"]["connections"]
    assert len(row) == 1 and row[0]["last_used_at"]
    data = {"csrf": csrf_of(browser), "action": "revoke", "connection": str(row[0]["id"])}
    other = session(app, "eve")
    other.post("/app/account/assistant", data={**data, "csrf": csrf_of(other)})
    assert rpc(app, secret, "ping").status_code == 200  # only one's own
    assert browser.post("/app/account/assistant", data=data).status_code == 303
    assert rpc(app, secret, "ping").status_code == 401
    assert secret not in caplog.text and "3.9" not in caplog.text


@both_rules
def test_rights_are_read_on_every_call(env):
    cid = env.cycle("released")
    app = app_of(env)
    secret = env.connect_assistant("hr")
    assert bool(call(app, secret, "report", cycle=str(cid), person=mail("ann"))[0]) is not env.new_rules
    assert bool(call(app, secret, "heatmap", cycle=str(cid))[0]) is not env.new_rules  # no tool about others there
    env.db.execute("DELETE FROM directory_grant WHERE person_key = 'k-hr'")
    assert call(app, secret, "report", cycle=str(cid), person=mail("ann"))[0] is None
    assert call(app, secret, "heatmap", cycle=str(cid))[0] is None


@both_rules
def test_stale_rights_leave_only_what_a_session_keeps(env):
    cid = env.cycle("released")
    msal = FakeMsal()
    app = app_of(env, test_mode=False, msal=msal)
    hr, mgr = env.connect_assistant("hr"), env.connect_assistant("mgr")
    for kind in ("directory", "grants"):
        env.db.execute("INSERT INTO sync_status (sync_type, last_success_at) VALUES (%s, now() - interval '3 days') "
                       "ON CONFLICT (sync_type) DO UPDATE SET last_success_at = excluded.last_success_at", (kind,))
    args = {"cycle": str(cid), "person": mail("ann")}
    for tool, a in (("report", args), ("cycle_reports", {"cycle": str(cid)}), ("heatmap", {"cycle": str(cid)})):
        assert call(app, hr, tool, **a)[0] is None
    # a manager holds no scope: a session keeps the report page, and so does the assistant (of an older cycle)
    others = not env.new_rules
    assert bool(call(app, mgr, "team_report", **args)[0]) is others
    env.db.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_hr', 'k-mgr')", (mail("mgr"),))
    assert call(app, mgr, "team_report", **args)[0] is None
    assert call(app, mgr, "team_reports")[0]["reports"] == []
    env.db.execute("UPDATE sync_status SET last_success_at = now()")
    assert bool(call(app, hr, "report", **args)[0]) is others
    assert bool(call(app, hr, "heatmap", cycle=str(cid))[0]) is others


def test_a_connection_made_by_an_account_follows_it_like_a_session(env):
    env.db.execute("INSERT INTO person_source (source_id, person_key) VALUES ('s-ann', 'k-ann')")
    env.db.execute("INSERT INTO person_identity (tenant_id, account_id, person_key) VALUES ('t', 'a', 'k-ann')")
    app = app_of(env)
    secret = env.connect_assistant("ann", account=("t", "a"))
    assert rpc(app, secret, "ping").status_code == 200
    env.db.execute("DELETE FROM person_identity")  # HR unbound the account
    assert rpc(app, secret, "ping").status_code == 401


@both_rules
def test_every_opening_of_another_persons_report_is_logged_first_and_no_row_means_no_data(env):
    cid = env.cycle("released")
    app = app_of(env)
    hr, ann = env.connect_assistant("hr"), env.connect_assistant("ann")
    call(app, ann, "my_report", cycle=str(cid))
    assert env.views() == []  # one's own report is not logged, as on the screen
    if env.new_rules:  # nobody else's report is answered at all, so there is no opening to log
        assert call(app, hr, "report", cycle=str(cid), person=mail("ann"))[0] is None and env.views() == []
        return
    assert call(app, hr, "report", cycle=str(cid), person=mail("ann"))[0]
    [(actor, detail)] = env.views()  # no «comparison» row: the earlier cycle is not read
    assert actor == mail("hr") and detail.startswith("report 360 assistant; report ")
    with env.web() as conn:
        assert [(r["screen"], r["person"]) for r in repo_viewlog.openings(conn, cid)] == [("Асистент", "Ann")]
    env.db.execute("REVOKE INSERT ON cycle_audit FROM surveys_web")
    data, text = call(app, hr, "report", cycle=str(cid), person=mail("bob"))
    assert data is None and "3.9" not in text and "Question one" not in text


def test_off_means_no_route_no_account_section_and_no_switch(env):
    cid = env.cycle("draft", switch=False)
    app = app_of(env, on=False)
    secret = env.connect_assistant("adm")
    assert rpc(app, secret, "ping").status_code == 404
    browser = session(app, "adm")
    assert 'id="assistant"' not in browser.get("/app/account").text
    assert browser.post("/app/account/assistant", data={"csrf": csrf_of(browser), "action": "create"}).status_code == 404
    assert 'name="assistant_access"' not in browser.get(f"/app/admin/cycles/{cid}").text
    assert load_settings({"SURVEYS_TEST_MODE": "1", "SURVEYS_BASE_URL": "http://localhost:1", "SURVEYS_SESSION_SECRET": "s",
                          "SURVEYS_WEB_DATABASE_URL": "postgresql://surveys_web@h/surveys_dev"}).assistant is False


def test_the_switch_is_saved_in_a_draft_and_frozen_after_launch(env):
    cid = env.cycle("draft", switch=False)
    browser = session(app_of(env), "adm")
    assert 'name="assistant_access"' in browser.get(f"/app/admin/cycles/{cid}").text
    data = {"csrf": csrf_of(browser), "name": "TEST x", "q_text": ["Question one"], "action": "save",
            "assistant_access": "1", "free_text": "1"}
    assert browser.post(f"/app/admin/cycles/{cid}", data=data).status_code == 303
    with env.web() as conn:
        assert repo_cycles.get_cycle(conn, cid)["assistant_access"] is True
    env.db.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
    with env.web() as conn:
        with pytest.raises(Exception, match="only while it is a draft"):
            conn.execute("UPDATE cycle SET assistant_access = false WHERE id = %s", (cid,))


def test_the_account_page_creates_three_shows_the_secret_once_and_keeps_only_its_hash(env):
    app = app_of(env)
    browser = session(app, "ann")
    page = browser.get("/app/account").text
    assert 'id="assistant"' in page and "зовнішнього сервісу" in page
    data = {"action": "create", "name": "laptop", "days": "90"}
    assert browser.post("/app/account/assistant", data=data).status_code == 403  # no CSRF token
    data["csrf"] = csrf_of(browser)
    for bad in ({"days": "91"}, {"days": "0"}, {"days": "x"}, {"name": " "}, {"name": "n" * 101}):
        assert browser.post("/app/account/assistant", data={**data, **bad}).status_code == 400
    made = [browser.post("/app/account/assistant", data=data) for _ in range(4)]
    assert [m.status_code for m in made] == [200, 200, 200, 409]
    secret = re.search(r'id="assistant-secret">([^<]+)<', made[0].text).group(1)
    assert rpc(app, secret, "ping").status_code == 200
    assert secret not in browser.get("/app/account").text
    stored = env.db.execute("SELECT * FROM assistant_connection").fetchall()
    assert len(stored) == 3 and secret not in str(stored)
    with pytest.raises(Exception, match="assistant_connection_90_days"):
        env.db.execute("UPDATE assistant_connection SET expires_at = created_at + interval '91 days'")


def test_the_protocol_answers_and_its_limits(env, monkeypatch):
    app = app_of(env)
    secret = env.connect_assistant("ann")
    hello = rpc(app, secret, "initialize", {"protocolVersion": "2025-03-26"}).json()["result"]
    assert hello["protocolVersion"] == "2025-03-26" and hello["capabilities"] == {"tools": {}}
    tools = rpc(app, secret, "tools/list").json()["result"]["tools"]
    assert [t["name"] for t in tools] == ["my_reports", "my_report", "team_reports", "team_report", "cycle_reports",
                                          "report", "heatmap", "cycle_summary"]
    assert all(t["annotations"] == {"readOnlyHint": True} for t in tools)
    assert rpc(app, secret, "ping").json() == {"jsonrpc": "2.0", "id": 1, "result": {}}
    note = rpc(app, secret, None, raw='{"jsonrpc":"2.0","method":"notifications/initialized"}')
    assert (note.status_code, note.content) == (202, b"")
    for raw, code in (("{", -32700), ("[1]", -32600), ('{"jsonrpc":"2.0","id":{},"method":"ping"}', -32600)):
        assert rpc(app, secret, None, raw=raw).json()["error"]["code"] == code
    assert rpc(app, secret, "resources/list").json()["error"]["code"] == -32601
    for params in ({"name": "nope"}, {"name": "my_report"}, {"name": "my_reports", "arguments": {"x": "1"}},
                   {"name": "my_report", "arguments": {"cycle": 1}},
                   {"name": "my_report", "arguments": {"cycle": "a\u0000"}}):
        assert rpc(app, secret, "tools/call", params).json()["error"]["code"] == -32602
    assert rpc(app, secret, None, raw="x" * (assistant.MAX_BODY + 1)).status_code == 413
    used = 0
    while rpc(app, secret, "ping").status_code == 200:
        used += 1
        assert used <= assistant.RATE_CALLS
    assert rpc(app, secret, "ping").status_code == 429


def test_two_managers_are_named_by_role_only():
    """The page's column headers name both managers; a reviewer's name is never given to the assistant."""
    seen = {"shown": True, "mean": 3.0, "n": 1}
    groups = {"self": seen, "manager": seen, "manager2": seen}
    payload = {"questions": [{"question": "q1", "groups": groups, "average": seen}],
               "total": {"groups": groups, "average": seen}}
    view = build_view(payload, [("q1", "Question one")], False, names={"manager": "zzONE", "manager2": "zzTWO"})
    assert "zzONE" in view["group_titles"]["manager"]  # the page does name them
    out = assistant.report_data({"report": {"reviewee": "a@x.test", "reviewee_name": "A", "released_at": None},
                                 "view": view, "cal": None})
    assert [g["key"] for g in out["groups"]] == ["self", "manager", "manager2", "peer", "report"]
    assert "zz" not in json.dumps(out, ensure_ascii=False)


def test_the_limit_is_per_connection_and_per_minute(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(assistant.time, "monotonic", lambda: now[0])
    limiter = assistant.Limiter(calls=2, seconds=60)
    assert [limiter.allow("a") for _ in range(3)] == [True, True, False] and limiter.allow("b")
    now[0] = 60.0
    assert limiter.allow("a")
