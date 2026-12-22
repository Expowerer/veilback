"""A page whose scripts did not all load: the answer form cannot be sent by the browser itself, library files are cached,
and shell.js reloads the page a limited number of times. No DB; the script runs under node on the real shell.js."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from test_surveys_answer_form import client, form_url, setting  # noqa: F401  (fixtures)

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "src/veilback/web"

NODE = r"""
const src = require("fs").readFileSync(process.argv[2], "utf8");
function visit(store, { typed = false, event = "error", type = "module", storage = true } = {}) {
  const on = {}, timers = [], page = { firstChild: null, box: null, insertBefore(b) { this.box = b; } };
  let reloads = 0;
  const el = { setAttribute() {}, getAttribute() { return null; } };
  global.localStorage = { getItem() { return null; } };
  global.sessionStorage = storage ? { getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = v; },
    removeItem: (k) => { delete store[k]; } } : { getItem() { throw new Error("off"); } };
  global.window = { location: { pathname: "/f", reload() { reloads++; } }, setTimeout(f) { timers.push(f); } };
  global.document = { readyState: "complete", documentElement: el, addEventListener(t, f, c) { if (c) on[t] = f; },
    getElementById() { return page.box; }, querySelector(s) { return s === "main.page" ? page : null; },
    querySelectorAll() { return []; }, createElement() { return { setAttribute() {} }; } };
  eval(src);
  if (typed) on.input({});
  on[event]({ target: { tagName: "SCRIPT", type } });
  timers.forEach((f) => f());
  return { reloads, text: page.box ? page.box.textContent : null };
}
const s = {}, r = {};
r.failing = [1, 2, 3, 4].map(() => visit(s));
r.loaded = visit(s, { event: "load" }); r.left = Object.keys(s).length;
r.typed = visit({}, { typed: true });
r.other = visit({}, { type: "" });
r.noStorage = visit({}, { storage: false });
console.log(JSON.stringify(r));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_a_failed_page_script_reloads_the_page_three_times_and_never_over_typed_values(tmp_path):
    script = tmp_path / "partial.js"
    script.write_text(NODE, encoding="utf-8")
    r = subprocess.run(["node", str(script), str(WEB / "static/js/shell.js")], capture_output=True, text=True,
                       encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert [v["reloads"] for v in out["failing"]] == [1, 1, 1, 0]
    assert "ще раз" in out["failing"][0]["text"] and "оновіть сторінку" in out["failing"][3]["text"]
    assert out["loaded"] == {"reloads": 0, "text": None} and out["left"] == 0  # a full load starts the count again
    for case in ("typed", "noStorage"):
        assert out[case]["reloads"] == 0 and "оновіть сторінку" in out[case]["text"]
    assert out["other"] == {"reloads": 0, "text": None}


def test_send_button_is_off_until_the_script_turns_it_on(client):
    html = client.get(form_url()).text
    assert re.search(r'<button id="af-send"[^>]* disabled>', html)
    assert re.search(r'<button id="pf-send"[^>]* disabled>', (WEB / "templates/pulse_form.html").read_text(encoding="utf-8"))
    assert html.index("/js/shell.js") < html.index("/js/answer_form.js")  # the watcher runs before the script it watches


def test_only_versioned_library_files_are_cached(client):
    lib = client.get("/app/static/vendor/hpke-core-1.10.1/esm/mod.js")
    assert lib.status_code == 200 and lib.headers["cache-control"] == "public, max-age=31536000, immutable"
    for path, status in (("/app/static/js/answer_form.js", 200), ("/app/static/vendor/none.js", 404), (form_url(), 200)):
        r = client.get(path)
        assert (r.status_code, r.headers["cache-control"]) == (status, "no-store"), path
