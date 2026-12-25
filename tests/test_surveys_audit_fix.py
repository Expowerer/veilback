"""Small rules around anonymity: no changed score on a real cycle, a warning about rated key holders, one plain manager
per person, the hidden-comments line. The database tests need a scratch Postgres (VEILBACK_TEST_PG_ADMIN_URL)."""
import json
import shutil
import subprocess

import pytest

from test_pulse_migrations import admin, dbname  # noqa: F401  (fresh database per module)
from test_surveys_guards import web_conn
from test_surveys_launch import env  # noqa: F401  (fixture: the launch screens on a fake repo)
from test_surveys_two_managers import pg, seed
from test_surveys_answer_form import ROOT
from veilback.jobs import aggregate_destroy
from veilback.jobs.ai_paraphrase import Paraphraser
from veilback.web import holders, repo_calibrate, repo_copy, repo_cycles
from veilback.web.settings import load_settings

BASE = {"SURVEYS_WEB_DATABASE_URL": "postgresql://surveys_web@127.0.0.1/surveys",
        "SURVEYS_SESSION_SECRET": "s" * 32, "SURVEYS_BASE_URL": "https://surveys.test",
        "SURVEYS_ENTRA_TENANT_ID": "11111111-1111-4111-8111-111111111111",
        "SURVEYS_ENTRA_CLIENT_ID": "c", "SURVEYS_ENTRA_CLIENT_SECRET": "s", "SURVEYS_MANUAL_SCORES": "1"}


def test_the_web_app_refuses_to_start_with_manual_scores_in_real_mode():
    with pytest.raises(RuntimeError, match="SURVEYS_MANUAL_SCORES"):
        load_settings(dict(BASE, SURVEYS_RUN_MODE="real"))
    with pytest.raises(RuntimeError, match="SURVEYS_MANUAL_SCORES"):
        load_settings(dict(BASE))  # unset = real
    dev = dict(BASE, SURVEYS_RUN_MODE="dev", SURVEYS_WEB_DATABASE_URL="postgresql://surveys_web@127.0.0.1/surveys_dev")
    assert load_settings(dev).manual_scores is True


@pg
def test_the_score_of_a_real_cycle_is_never_saved(admin, dbname):  # noqa: F811
    cid, who = seed(admin, roles=("manager",), launch=False)
    admin.execute("SET session_replication_role = replica")  # a real launch needs holders; only the flags matter here
    admin.execute("UPDATE cycle SET real_run = true, status = 'closed' WHERE id = %s", (cid,))
    admin.execute("SET session_replication_role = origin")
    with web_conn(dbname) as conn, pytest.raises(repo_calibrate.NotClosed):  # refused before any report is looked at
        repo_calibrate.save_calibration(conn, cid, "hr@x", [(who["a"], 4.5, "why")])


def launch_page(env, monkeypatch, ready=(), frozen=()):
    client, cycles, calls, sign_in = env
    monkeypatch.setattr(holders, "readiness",
                        lambda conn, cid: {"rows": 1, "thin": [], "pending": [], **dict(ready)})
    monkeypatch.setattr(holders, "list_cycle_holders", lambda conn, cid: list(frozen))
    csrf = sign_in("admin@x.test")
    return client, f"/app/admin/cycles/{cycles.cycle['id']}/launch", csrf, cycles, calls


def test_the_launch_page_marks_holders_who_are_rated_and_does_not_refuse(env, monkeypatch):  # noqa: F811
    client, url, csrf, _cycles, calls = launch_page(env, monkeypatch, {"reviewees": {"a@x.test", "b@x.test"}})
    page = client.get(url).text
    assert page.count('data-rated="1"') == 6 and 'id="rated-candidates"' in page
    assert "data-rated-one=" in page and "data-rated-two=" in page
    picks = {"holder1": "a@x.test", "holder2": "b@x.test", "holder3": "c@x.test"}
    assert client.post(url, data={"csrf": csrf, **picks}).status_code == 303 and calls["launch"]


def test_nobody_rated_no_warning(env, monkeypatch):  # noqa: F811
    client, url, _csrf, _cycles, _calls = launch_page(env, monkeypatch, {"reviewees": set()})
    page = client.get(url).text
    assert "rated-candidates" not in page and 'data-rated="1"' not in page


@pytest.mark.parametrize("rated, text", ((0, None), (1, holders.RATED_HOLDER), (2, holders.RATED_HOLDERS)))
def test_a_launched_cycle_says_how_many_of_its_holders_are_rated(env, monkeypatch, rated, text):  # noqa: F811
    frozen = [{"idx": i + 1, "name": f"H{i}", "fingerprint": "ab" * 32, "left": False, "rated": i < rated} for i in range(3)]
    client, url, _csrf, cycles, _calls = launch_page(env, monkeypatch, frozen=frozen)
    cycles.cycle["status"] = "launched"
    page = client.get(url).text
    assert ('id="rated-holders"' in page) == bool(rated)
    if text:
        assert text in page


def test_a_draft_with_two_manager_rows_is_an_error_and_does_not_launch(env, monkeypatch):  # noqa: F811
    client, url, csrf, _cycles, calls = launch_page(env, monkeypatch, {"two_managers": ["Ann"], "no_manager": [], "few": []})
    page = client.get(url).text
    assert 'id="two-managers"' in page and "Ann" in page
    picks = {"holder1": "a@x.test", "holder2": "b@x.test", "holder3": "c@x.test"}
    r = client.post(url, data={"csrf": csrf, **picks})
    assert r.status_code == 400 and holders.TWO_MANAGERS.split(":")[0] in r.text and not calls["launch"]


def add_manager(admin, cid, who, name):  # noqa: F811
    admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, 'manager', true)",
                  (cid, who["a"], who[name]))
    admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, 'report', true)",
                  (cid, who[name], who["a"]))


def rows(admin, cid):  # noqa: F811
    return sorted((r[0].split("-")[0], r[1].split("-")[0], r[2]) for r in admin.execute(
        "SELECT reviewee, reviewer, role FROM participant WHERE cycle_id = %s", (cid,)).fetchall())


@pg
def test_two_plain_managers_are_named_not_copied_and_replaced_as_one(admin, dbname):  # noqa: F811
    cid, who = seed(admin, roles=(), launch=False)
    add_manager(admin, cid, who, "m")
    add_manager(admin, cid, who, "c")
    with web_conn(dbname) as conn:
        ready = holders.readiness(conn, cid)
        assert len(ready["two_managers"]) == 1 and who["a"] in ready["reviewees"]
        copy = repo_copy.copy_cycle(conn, cid, "TEST one manager", "reviewed", "adm", 6, False)
        # the copy takes the one manager of the directory; the other row has no mark of a change by hand and is named
        assert rows(admin, copy["id"]) == [("a", "a", "self"), ("a", "m", "manager")]
        assert [(n["was"], n["now"], n["reason"]) for n in repo_copy.not_carried(conn, cid, copy["id"], "adm")] == [
            (who["c"], who["m"], "directory")]
        assert repo_cycles.set_manager(conn, cid, who["a"], who["s"], "adm") == "ok"
        assert holders.readiness(conn, cid)["two_managers"] == []
    # both removed managers took their direct-report rows with them
    assert rows(admin, cid) == [("a", "a", "self"), ("a", "s", "manager")]


class Hides:
    """An outside model that hides the comment "a" and rewrites the rest."""

    def complete(self, system, text, max_tokens=None):
        return ("[[HIDE]]" if json.dumps(text).count("SECRET") else "rewritten"), 1


def report(comment):
    block = {"question": "q", "comments": {"peer": [comment]} if comment else {}}
    return {"questions": [block], "total": {"question": "TOTAL", "comments": {}}}


@pytest.mark.parametrize("with_comments, flagged", ((4, False), (5, True)))
def test_the_hidden_line_needs_five_reports_that_have_comments(with_comments, flagged):
    payloads = [report("SECRET" if i == 0 else f"c{i}") for i in range(with_comments)]
    payloads += [report("") for _ in range(6 - with_comments)]  # six reports either way
    aggregate_destroy.rewrite_comments(Paraphraser(Hides()), payloads)
    assert [p["ai"].get("hidden_some", False) for p in payloads] == [flagged] * 6


CONFIRM = r"""
import { readFileSync } from "node:fs";
import assert from "node:assert/strict";
const shell = readFileSync(JSON.parse(readFileSync(0, "utf8")).root + "/src/veilback/web/static/js/shell.js", "utf8");
function press(rated, answer) {
  const asked = [], seen = [];
  let listener;
  const option = (r) => ({ getAttribute: (n) => (n === "data-rated" && r ? "1" : null) });
  const selects = [0, 1, 2].map((i) => ({ options: [option(i < rated)], selectedIndex: 0 }));
  const form = { getAttribute: (n) => ({ "data-rated-one": "ONE", "data-rated-two": "TWO" })[n] ?? null,
    addEventListener: (_t, f) => { listener = f; }, querySelectorAll: (q) => (q === "select" ? selects : []) };
  const doc = { documentElement: { lang: "en", setAttribute() {}, getAttribute: () => null }, readyState: "complete",
    addEventListener() {}, getElementById: () => null, querySelector: () => null,
    querySelectorAll: (q) => (q === "form[data-rated-one]" ? [form] : []) };
  const window = { localStorage: { length: 0 }, addEventListener() {}, confirm: (t) => { asked.push(t); return answer; },
    location: { pathname: "/app/" } };
  new Function("window", "document", "location", shell)(window, doc, window.location);
  listener({ preventDefault: () => seen.push("prevented"), stopImmediatePropagation: () => seen.push("stopped") });
  return [asked, seen];
}
assert.deepEqual(press(0, false), [[], []]);
assert.deepEqual(press(1, true), [["ONE"], []]);
assert.deepEqual(press(2, false), [["TWO"], ["prevented", "stopped"]]);
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_choosing_a_rated_holder_asks_once_more(tmp_path):
    script = tmp_path / "confirm.mjs"
    script.write_text(CONFIRM, encoding="utf-8")
    r = subprocess.run(["node", str(script)], text=True, capture_output=True, timeout=60,
                       input=json.dumps({"root": ROOT.as_posix()}))
    assert r.returncode == 0, r.stderr[-800:]
