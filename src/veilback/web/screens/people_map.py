"""The heat map with people as rows. Two pages use it and both show only reports their reader may open: the team report
of a manager and the heat map of HR. The figures are those of the person's own report page (`report.build_view`), nothing
is counted again. Colours: core/fifths.py over the figures of this very map, each with its word."""
from veilback.core.fifths import fifths
from veilback.i18n import tr
from veilback.web.screens.report import build_view, calibrated_view

WORDS = ("внизу", "нижче", "посередині", "вище", "вгорі")  # fifth 1..5: places, not levels («високий» is a level)


def legend() -> list[dict]:
    return [{"cls": f"h{i}", "word": tr(word)} for i, word in enumerate(WORDS, 1)]


def colour(cells) -> None:
    """Give every shown cell of one map ({"mean": ...}, None = no figure) its class and word."""
    shown = [c for c in cells if c]
    for cell, fifth in zip(shown, fifths([c["mean"] for c in shown])):
        cell.update(cls=f"h{fifth}", word=tr(WORDS[fifth - 1]))


def figures(payload, form) -> dict:
    """One report: {"total": its total as a report cell, "columns": [(title, competency or None, cell)]}, the topics of
    the form in the report's order; a question without a competency is a topic of its own."""
    view = build_view(payload, [(q["question_id"], q["text"]) for q in form], False, meta={q["question_id"]: q for q in form})
    columns = []
    for s in view["sections"]:
        columns += ([(s["name"], s["name"], s["head"]["average"])] if s["name"]
                    else [(r["short"], None, r["average"]) for r in s["rows"]])
    return {"total": view["total"]["average"], "columns": columns, "groups": view["total"]["cells"],
            "titles": view["group_titles"]}


def value(cell) -> float | None:
    return cell["mean"] if cell["shown"] else None


def people_map(people, form, by_column=False) -> dict:
    """`people` = [{"name", "payload", "calibrated", "link"}] -> {"head", "rows", "legend"} for `_people_map.html`.
    `by_column` = each column (the total too) has its own colours, else one scale for the whole map."""
    head, rows = [], []
    for p in people:
        got = figures(p["payload"], form)
        head = [title for title, _, _ in got["columns"]]
        rows.append({"name": p["name"], "link": p["link"], "total": got["total"], "cal": calibrated_view(p.get("calibrated")),
                     "cells": [{"text": c["text"], "mean": c["mean"]} if c["shown"] else None for _, _, c in got["columns"]],
                     "columns": got["columns"], "groups": got["groups"], "titles": got["titles"]})
    if by_column:
        for i in range(len(head)):
            colour([r["cells"][i] for r in rows])
        totals = [{"mean": r["total"]["mean"]} if r["total"]["shown"] else None for r in rows]
        colour(totals)
        for r, heat in zip(rows, totals):
            r["heat"] = heat and heat["cls"]
    else:
        colour([c for r in rows for c in r["cells"]])
    return {"head": head, "rows": rows, "legend": legend()}
