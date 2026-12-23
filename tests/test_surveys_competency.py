"""0093: competencies, required questions, the self-minus-others difference. The database test needs
VEILBACK_TEST_PG_ADMIN_URL (as in test_surveys_testkeys.py)."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from veilback.core import competency, question_file
from veilback.web import repo_copy, repo_cycles, repo_report
from veilback.web.screens import answer_form
from veilback.web.screens.cycle_setup import parse_form, validate
from veilback.web.screens.report import build_view
from veilback.web.screens.report_export import to_csv
from test_surveys_question_wording import ROLES, Form
from test_surveys_testkeys import ADMIN_URL, conns, db, dbname  # noqa: F401  (fixtures)
from test_surveys_testkeys_walk import ADMIN, as_, make_app, seed_cycle

HIDDEN = {"shown": False}


def shown(mean, n=3):
    return {"shown": True, "mean": mean, "n": n}


def payload():
    def q(qid, self_, peer, avg):
        return {"question": qid, "groups": {"self": self_, "manager": HIDDEN, "peer": peer, "report": HIDDEN},
                "average": avg, "comments": {}}

    return {"questions": [q("q1", shown(5, 1), shown(4.2), shown(4.2)),
                          q("q2", shown(2, 1), shown(3.0), shown(3.0)),
                          q("q3", shown(3, 1), HIDDEN, HIDDEN),
                          q("q4", shown(4, 1), shown(4.3), shown(4.3))],
            "total": {"question": "TOTAL", "average": shown(3.8),
                      "groups": {"self": shown(3.5), "manager": HIDDEN, "peer": shown(3.8), "report": HIDDEN}}}


FORM = [("q1", "A?"), ("q2", "B?"), ("q3", "C?"), ("q4", "D?")]
META = {"q1": {"competency": "Команда"}, "q3": {"competency": " команда "}, "q4": {"competency": "Команда"},
        "q2": {}}


def test_a_competency_figure_and_the_difference_use_only_figures_already_shown():
    view = build_view(payload(), FORM, False, meta=META)
    team, rest = view["sections"]
    assert team["name"] == "Команда" and [r["text"] for r in team["rows"]] == ["A?", "C?", "D?"]
    assert [r["n"] for r in view["rows"]] == [1, 2, 3, 4] and rest["name"] is None and rest["head"] is None
    assert team["head"]["cells"]["peer"]["mean"] == 4.3  # (4.2 + 4.3) / 2: the hidden q3 is not in it
    assert team["head"]["average"]["mean"] == 4.3 and not team["head"]["cells"]["manager"]["shown"]
    assert team["head"]["cells"]["self"]["mean"] == 4.0
    assert [r["diff"] for r in view["rows"]] == ["+0.8", None, "\u22120.3", "\u22121.0"]  # q1, q3, q4, q2
    # q3 has a self score and no others' average: neither figure of the two is comparable
    assert team["head"]["diff"] is None and view["total"]["diff"] is None and view["has_diff"]


def test_the_difference_of_a_summary_needs_the_same_rows_on_both_sides():
    a, b = shown(4.0), shown(3.5)
    assert competency.difference(a, b, [(a, b)]) == 0.5 and competency.difference(a, b, [(a, HIDDEN)]) is None
    assert competency.difference(a, HIDDEN) is None and competency.difference_text(0.0) == "0.0"
    assert competency.summary([HIDDEN, {"shown": False, "asked": False}]) == {"shown": False}
    assert competency.summary([{"shown": False, "asked": False}]) == {"shown": False, "asked": False}


def test_no_competency_keeps_the_old_order_and_one_block():
    view = build_view(payload(), FORM, False)
    assert not view["grouped"] and [r["text"] for r in view["rows"]] == ["A?", "B?", "C?", "D?"]
    assert [s["name"] for s in view["sections"]] == [None]


def test_the_csv_carries_competencies_and_a_negative_difference_as_it_is():
    ctx = {"report": {"reviewee_name": "Ann", "cycle_name": "TEST",
                      "released_at": __import__("datetime").date(2026, 1, 2)},
           "view": build_view(payload(), FORM, False, meta={**META, "q1": {"competency": "=cmd"}}), "cal": None,
           "comments_allowed": False}
    text = to_csv(ctx).decode("utf-8-sig")
    assert '"\u22120,3"' in text and '"+0,8"' in text and "\"'\u22120" not in text
    assert "Компетенція: =cmd" in text and "Інші питання" in text


def test_json_and_csv_import_keep_competency_and_required_and_old_files_still_load():
    items, errors = question_file.parse_json(json.dumps(
        {"questions": [{"text": "A?", "competency": "Команда", "required": True}, {"text": "B?"}]}))
    assert not errors and items[0]["competency"] == "Команда" and items[0]["required"] is True
    assert "required" not in items[1] and "competency" not in items[1]
    assert question_file.parse_json(question_file.dump_json(items))[0] == items
    assert '"required"' not in question_file.dump_json(items[1:])
    items, errors = question_file.parse_csv("text,competency,required\nA?,Команда,так\nB?,,\n")
    assert not errors and items[0]["required"] is True and "required" not in items[1]
    assert question_file.parse_json('{"questions": [{"text": "A?", "required": "yes"}]}')[1]
    assert question_file.parse_csv("text,required\nA?,може\n")[1]


def test_the_setup_form_reads_the_competency_and_the_required_box():
    values = parse_form(Form(name="c", q_text=["A?", "B?"], q_competency=["", "Команда"], q_required=["1"]))
    first, second = values["rows"]
    assert "competency" not in first and "required" not in first
    assert second["competency"] == "Команда" and second["required"] is True
    long = parse_form(Form(name="c", q_text=["A?"], q_competency=["x" * 101]))
    assert "Компетенція" in validate({**long, "closes_raw": ""})


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_browser_counts_a_score_or_cannot_rate_as_an_answer(tmp_path: Path):
    source = Path(answer_form.__file__).parents[1] / "static" / "js" / "answer_form.js"
    code = source.read_text(encoding="utf-8")
    start = code.index("export function missingRequired")
    script = tmp_path / "m.mjs"
    script.write_text(code[start:code.index("\n}\n", start) + 3] + """
const f = (required, open, picked, text) => ({ required, open, picked, text });
console.log(JSON.stringify(missingRequired([f(true, false, false, "w"), f(true, false, true, ""),
  f(true, true, false, "  "), f(true, true, false, "w"), f(false, false, false, "")])));
""", encoding="utf-8")
    out = subprocess.run(["node", str(script)], capture_output=True, text=True, check=True)
    assert json.loads(out.stdout) == [1, 3]


@db
def test_save_form_copy_and_export_keep_the_competency_and_required(conns):  # noqa: F811
    admin, web, _ = conns
    client = make_app(web, enabled=True)
    cid = seed_cycle(admin, "TEST competency")
    url = f"/app/admin/cycles/{cid}"
    data = {"name": "TEST competency", "roles_form": "1", "q_text": ["Перше?", "Друге?", "Третє?"],
            "q_competency": ["Команда", "", "Команда"], "q_required": ["0", "2"], "q_type": ["score"] * 3,
            "action": "save", **{f"role_{role}": ["0", "1", "2"] for role in ROLES}}
    assert client.post(url, data=data, headers=as_(ADMIN)).status_code == 303
    got = [(q["question_id"], q["competency"], q["required"]) for q in repo_cycles.get_questions(web, cid, "peer")]
    assert got == [("q1", "Команда", True), ("q3", "Команда", True), ("q2", None, False)]
    assert [q["competency"] for q in repo_report.get_questions(web, cid)] == ["Команда", None, "Команда"]
    preview = client.get(f"{url}/preview?role=peer", headers=as_(ADMIN)).text
    assert preview.count('data-required="1"') == 2 and preview.index("Третє?") < preview.index("Друге?")
    assert '<h3 class="competency">Команда</h3>' in preview and '<h3 class="competency">Інші питання</h3>' in preview
    exported = question_file.dump_json(repo_cycles.list_questions(web, cid))
    assert exported.count('"required": true') == 2 and exported.count('"competency": "Команда"') == 2
    done = repo_copy.copy_cycle(web, cid, "TEST competency copy", "none", ADMIN, 5, False)
    assert [(q["competency"], q["required"]) for q in repo_cycles.list_questions(web, done["id"])] == [
        ("Команда", True), (None, False), ("Команда", True)]
    other = seed_cycle(admin, "TEST competency target")
    assert repo_copy.add_questions(web, other, [dict(q) for q in repo_cycles.list_questions(web, cid)],
                                   lambda rows: None) == ("ok", None)
    assert [q["required"] for q in repo_cycles.list_questions(web, other)][-3:] == [True, False, True]
