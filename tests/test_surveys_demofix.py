"""Demo fixes: typed setup text is not dropped, pages say what is true in each state, empty states, the results cycle
switcher and right labels. TestClient and fake repos (no DB); the script behaviour runs under node on the real shell.js."""
import datetime
import json
import re
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from veilback.web import repo_nominate, repo_unlock
from veilback.web.screens import account, results
from veilback.web.settings import SURVEYS_SCOPES
from test_surveys_cycle_setup import client, cycles, msal, sign_in  # noqa: F401  (fixtures)
from test_surveys_nominate import env as nom_env  # noqa: F401  (fixture)
from test_surveys_unlock import env as unlock_env  # noqa: F401  (fixture)
from test_surveys_launch import env as launch_env  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parent.parent
PERSON = {"work_email": "a@x.test", "display_name": "Ann A", "department": None, "manager": None,
          "directory_manager": None, "manager_name": None, "reports": 0}

# A minimal DOM for shell.js: one setup form, one participant form, the launch link and the warning.
NODE = r"""
const fs = require("fs");
function el(attrs) {
  return { attrs, hidden: true, on: {}, addEventListener(t, f) { this.on[t] = f; }, scrollIntoView() {},
    hasAttribute(n) { return n in this.attrs; }, getAttribute(n) { return this.attrs[n] ?? null; }, setAttribute() {},
    classList: { toggle() {} }, querySelector() { return null; }, querySelectorAll() { return []; } };
}
const out = [];
for (const serverUnsaved of [false, true]) {
  const setup = el(serverUnsaved ? { "data-unsaved": "" } : {}), other = el({}), link = el({}), warn = el({});
  let typed = "a";
  global.window = {};
  global.localStorage = { getItem() { return null; } };
  global.FormData = function () { return [["q_text", typed]]; };
  global.document = { readyState: "complete", documentElement: el({}), getElementById() { return warn; },
    querySelector() { return setup; },
    querySelectorAll(s) { return s === "form[data-needs-saved]" ? [other] : s === "a[data-needs-saved]" ? [link] : []; } };
  warn.showModal = () => { warn.hidden = false; };
  eval(fs.readFileSync(process.argv[2], "utf8"));
  const run = (target, type) => { let held = false; warn.hidden = true;
    target.on[type]({ preventDefault() { held = true; } }); return [held, !warn.hidden]; };
  const untouched = run(other, "submit");
  typed = "typed question";
  out.push({ serverUnsaved, untouched, form: run(other, "submit"), link: run(link, "click") });
}
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_script_holds_the_other_actions_while_the_settings_form_is_unsaved(tmp_path):
    script = tmp_path / "shell_guard.js"
    script.write_text(NODE, encoding="utf-8")
    r = subprocess.run(["node", str(script), str(ROOT / "src/veilback/web/static/js/shell.js")], capture_output=True,
                       text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr
    clean, shown_unsaved = json.loads(r.stdout)
    assert clean["untouched"] == [False, False]  # nothing typed: the action goes through
    assert clean["form"] == [True, True] and clean["link"] == [True, True]
    assert shown_unsaved["untouched"] == [True, True]  # re-rendered, unsaved values count even before new typing


def test_setup_page_marks_every_action_that_would_drop_typed_text(client, msal, cycles):
    cid = cycles.add("c1")
    cycles.people = (PERSON,)
    token = sign_in(client, msal)
    page = client.get(f"/app/admin/cycles/{cid}").text
    other = [a for a in re.findall(r"<form[^>]*>", page) if re.search(r'/(guest|participants|people[#?][a-z-]*)"', a)]
    assert any("/guest" in f for f in other) and sum("/people#" in f for f in other) >= 5  # step «Учасники»
    assert all("data-needs-saved" in f for f in other)
    assert re.search(r'<a[^>]*data-needs-saved[^>]*/launch"', page)
    assert "data-setup-form>" in page and '<dialog class="window" id="unsaved-warn"' in page
    assert re.search(r'form="setup-form" name="action" value="save"', page)
    added = client.post(f"/app/admin/cycles/{cid}", data={"csrf": token, "name": "c1", "q_text": "Typed", "action": "add"})
    assert "data-setup-form data-unsaved>" in added.text and '>Typed</textarea>' in added.text


def test_guest_button_says_why_it_is_off(client, msal, cycles):
    cid = cycles.add("c1")
    cycles.people = (PERSON,)
    cycles.guest_options = lambda conn, c: []
    sign_in(client, msal)
    page = client.get(f"/app/admin/cycles/{cid}").text
    assert "Усі з довідника вже в циклі" in page and f'/app/nominate?cycle={cid}">«Обрати колег для оцінки»' in page


def test_nominate_without_an_open_cycle_is_an_empty_page(nom_env, monkeypatch):
    client, _, sign = nom_env
    monkeypatch.setattr(repo_nominate, "pick_cycle", lambda conn, cid=None: None)
    monkeypatch.setattr(repo_nominate, "open_cycles", lambda conn, me: [])
    sign("bob@x.test")
    r = client.get("/app/nominate")
    assert r.status_code == 200 and "немає циклу 360°" in r.text and "<form" not in r.text.split("<h1>Обрати")[1]
    assert client.get(f"/app/nominate?cycle={uuid.uuid4()}").status_code == 404  # a named cycle that is not open


def test_results_switcher_lists_cycles_and_tabs_keep_the_choice(client, msal, monkeypatch):
    old, new = uuid.uuid4(), uuid.uuid4()
    names = {new: "TEST new", old: "TEST old"}
    monkeypatch.setattr(results, "result_cycles", lambda conn: [{"id": i, "name": n} for i, n in names.items()])
    monkeypatch.setattr(results.repo_report, "removed_reports", lambda conn, c=None: [])
    monkeypatch.setattr(results, "latest_cycle", lambda conn, c=None: {"id": c or new, "name": names[c or new], "real_run": False})
    monkeypatch.setattr(results, "load", lambda conn, c: ([], []))
    monkeypatch.setattr(results.repo_viewlog, "openings", lambda conn, c: [])
    monkeypatch.setattr(results, "load_unanswered", lambda conn, c: [])
    sign_in(client, msal, "bob@x.test")  # surveys_hr
    page = client.get(f"/app/results?tab=rel&cycle={old}").text
    assert f'href="/app/results?tab=rel&amp;cycle={new}">TEST new' in page
    assert f'cycle={old}" aria-current="true">TEST old' in page and f"tab=cal&amp;cycle={old}" in page
    monkeypatch.setattr(results, "result_cycles", lambda conn: [])
    monkeypatch.setattr(results, "latest_cycle", lambda conn, c=None: None)
    empty = client.get("/app/results?tab=rel").text
    assert "Результатів ще немає" in empty and "лишилися тільки оцінки.</div>" not in empty


def test_unlock_counts_confirmations_only_while_the_window_is_open(unlock_env, monkeypatch):
    client, cycles, _, sign = unlock_env
    window = {"id": uuid.uuid4(), "status": "done", "has_key": True, "expires_at": datetime.datetime(2026, 12, 30),
              "result_message": None, "worker_image": None}
    monkeypatch.setattr(repo_unlock, "last_window", lambda conn, c: window)
    monkeypatch.setattr(repo_unlock, "window_holders",
                        lambda conn, c, w: [{"idx": 1, "name": "H", "received_at": None, "left": False}])
    sign("admin@x.test")
    done = client.get("/app/unlock").text
    assert "результати відкрито" in done and "ключ перевірено" not in done and "очікує" not in done
    window["status"] = "open"
    opened = client.get("/app/unlock").text
    assert "ключ перевірено в <b>0</b>" in opened and "очікує" in opened


def test_launch_page_says_how_long_and_what_has_to_happen_after_closing(launch_env):
    client, cycles, _, sign = launch_env
    sign("admin@x.test")
    page = client.get(f"/app/admin/cycles/{cycles.cycle['id']}/launch").text
    assert "від однієї до кількох хвилин" in page and "Натисніть один раз" in page
    assert "сторінка сама покаже, коли цикл запущено" in page and "однією дією" not in page


def test_every_right_has_a_label():
    assert SURVEYS_SCOPES <= set(account.SCOPE_TITLES)
    assert not [t for s, t in account.SCOPE_TITLES.items() if "surveys_" in t]
