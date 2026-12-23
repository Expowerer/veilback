"""Browser-check fixes of the report screens: competency columns of the heat map and «немає відповіді»."""
from veilback.web.screens import heatmap, report, report_export


def _cell(text):
    return {"text": text, "cls": "h3"} if text else None


def test_heat_columns_are_competencies_made_of_the_shown_cells_only():
    questions = [{"text": "a", "competency": "Team"}, {"text": "b", "competency": "Team"},
                 {"text": "c", "competency": None}, {"text": "d", "competency": "Code"}]
    heat = [{"team": "A", "n": 3, "hidden": False, "cells": [_cell("4.0"), _cell(None), _cell("3.0"), _cell(None)]},
            {"team": "B", "n": None, "hidden": True, "cells": []}]
    head, rows = heatmap.by_competency(questions, heat)
    assert head == ["Team", "Code", "c"]
    assert [c and c["text"] for c in rows[0]["cells"]] == ["4.0", None, "3.0"]
    assert rows[1]["cells"] == []


def test_one_person_group_without_a_score_says_no_answer():
    cells = report._cells({}, {"self": 1, "manager": 1, "manager2": 1, "peer": 1}, report.ALL_GROUPS)
    assert [g for g, c in cells.items() if c.get("silent")] == ["self", "manager", "manager2"]
    assert cells["report"].get("none") is True
    assert report_export.score(cells["manager"]) == "немає відповіді"
    assert not report._cells({}, {"manager": 2}, report.ALL_GROUPS)["manager"].get("silent")
