"""Fixed input of a cycle with ONE manager per person, and what it turns into: the stored report payload and the CSV
of the report page. `tests/fixtures/one_manager_report.json` was written by the code before a person could have two
managers (`python tests/two_manager_golden.py`); it is not to be regenerated to make a test pass."""
import json
import pathlib
import random
from datetime import datetime, timezone

from veilback.core.aggregate import Answer
from veilback.core.report_build import report_payload
from veilback.core.aggregate import aggregate_report
from veilback.web.screens import report, report_export

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "one_manager_report.json"
QUESTIONS = ["q1", "q2", "q3"]


def answers():
    out = []
    for role, scores in (("self", [4]), ("manager", [3]), ("peer", [5, 4, 2, 4]), ("report", [3, 4, 5])):
        for i, s in enumerate(scores):
            out.append(Answer(role, "q1", s, f"{role} comment {i}"))
            out.append(Answer(role, "q2", min(5, s + 1)))
            out.append(Answer(role, "q3", None, f"{role} open {i}"))
    return out


def build() -> dict:
    payload = report_payload(aggregate_report(answers(), questions=QUESTIONS, k=3, manager_count=1,
                                              rng=random.Random(7), unscored={"q3"}))
    meta = {q: {"question_id": q, "text": f"Question {q}", "scored": q != "q3", "competency": None,
                "roles": ["self", "manager", "peer", "report"], "text_manager": f"For the manager {q}"}
            for q in QUESTIONS}
    view = report.build_view(payload, [(q, f"Question {q}") for q in QUESTIONS], True,
                             {"self": 1, "manager": 1, "peer": 4, "report": 3}, meta)
    ctx = {"report": {"reviewee_name": "Person", "cycle_name": "Cycle",
                      "released_at": datetime(2026, 1, 2, tzinfo=timezone.utc)},
           "view": view, "cal": None, "blocks": None, "comments_allowed": True, "by_author": False}
    return {"payload": payload, "view": json.loads(json.dumps(view, default=str)),
            "csv": [[str(v) for v in row] for row in report_export.rows_of(ctx)]}


def dump(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=1) + "\n"


if __name__ == "__main__":
    FIXTURE.write_text(dump(build()), encoding="utf-8")
