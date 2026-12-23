"""360 report page (scorecard unit `report-page`): the reviewee's own view, the manager view (R2) and the HR
view (R3) of one RELEASED report. It shows only what `veilback/core/aggregate.py` published into `report.payload`
(A1-A8): per group a mean, n and band; a hidden group says only "hidden" (no n). Comments are stripped here
unless the viewer's right includes them. No raw answers exist for this app (R5). The radar is server-side SVG
(no JS, no third-party code; the CSP forbids inline style, so colours come from classes)."""
import math
import uuid
from urllib.parse import quote

from fastapi import Depends, Form, HTTPException, Path, Request
from fastapi.responses import RedirectResponse

from veilback.core import competency, trend
from veilback.core.report_blocks import chosen
from veilback.core.tips import tips
from veilback.core.team_average import team_average
from veilback.i18n import tr
from veilback.web.settings import share_links_on
from veilback.web import repo_report, repo_share, repo_viewlog, testkeys
from veilback.web.screens.receipt import receipt_context
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

HR_SCOPE = "surveys_hr"
GROUPS = ("self", "manager", "peer", "report")  # A7 fixed group order
ALL_GROUPS = ("self", "manager", "manager2", "peer", "report")
MANAGERS = ("manager", "manager2")  # each a labelled single answer when one person holds the role
GROUP_TITLES = {"self": "Самооцінка", "manager": "Керівник", "manager2": "Другий керівник", "peer": "Колеги",
                "report": "Підлеглі"}
BAND_TITLES = {"agree": "оцінки збігаються", "mixed": "думки різняться", "split": "думки розділились"}
RADAR_SIZE, RADAR_R = 320, 110
RADAR_PAD, LABEL_LEN = 130, 22  # room beside the chart for the axis names; longer ones are cut
THEME_LABELS = {"ai": "Теми сформовано ШІ", "sample": "Зразок тем для тесту (не ШІ)"}
SHORT_LEN = 60


ACCESS_LEVELS = {  # cycle.report_access_level (migration 0050, lane S): title + what it does to the report view
    "view": ("Лише перегляд у порталі", "Керівник і HR бачать оцінки, але не коментарі, навіть якщо налаштування циклу їх дозволяють. "
                     "Працівник бачить свій звіт повністю. Передати, завантажити чи надрукувати звіт не може ніхто."),
    "share": ("Перегляд і передавання", "Діють налаштування циклу: який звіт бачить керівник і чи бачить HR коментарі. "
                     "Звіт можна передати, але не можна завантажити чи надрукувати."),
    "full": ("Перегляд, передавання й експорт", "Діють налаштування циклу: який звіт бачить керівник і чи бачить HR коментарі. "
                     "Хто бачить звіт, той може його завантажити й надрукувати."),
}

ACCESS_LEVELS_NO_SHARE = {  # report links off for the whole deployment
    "view": ("Лише перегляд у порталі", "Керівник і HR бачать оцінки, але не коментарі, навіть якщо налаштування циклу їх дозволяють. "
                     "Працівник бачить свій звіт повністю. Завантажити чи надрукувати звіт не може ніхто."),
    "share": ("Перегляд за налаштуваннями", "Діють налаштування циклу: який звіт бачить керівник і чи бачить HR коментарі. "
                     "Звіт не можна завантажити чи надрукувати."),
    "full": ("Перегляд і експорт", ACCESS_LEVELS["full"][1]),
}

SHARE_OFF = ("Посилання на звіти вимкнено", "Доступ до звітів за посиланням вимкнено, тому це посилання не відкривається.")


def access_levels(share_links) -> dict:
    return ACCESS_LEVELS if share_links else ACCESS_LEVELS_NO_SHARE


SHARE_MESSAGES = {  # ?share=<code>: a fixed text only, the address bar cannot put words on the page
    "ok": "Доступ відкрито.", "withdrawn": "Доступ забрано.", "already": "Ця людина вже має доступ від вас.",
    "recipient": "Цій людині не можна передати звіт. Виберіть іншу людину зі списку."}


def groups_of(payload) -> tuple:
    """The groups of one published report: with `manager2` only when the person had a second manager."""
    total = payload.get("total") if isinstance(payload, dict) else None
    found = total.get("groups") if isinstance(total, dict) else None
    return ALL_GROUPS if isinstance(found, dict) and "manager2" in found else GROUPS


def access(is_own, is_manager, scopes, view, hr_sees_comments, level="share"):
    """Who sees what. None = no right at all. Otherwise `{"comments": bool}`: the most permissive of the viewer's
    relations (own report: comments; manager: R2 `full` only; HR: R3 setting only). Figures are always shown.
    `level` (cycle.report_access_level) only NARROWS: below `share` the manager and HR lose comments; it never opens
    anything the R2/R3 settings keep closed, and never touches the person's own report. An unknown value narrows."""
    comments = []
    narrowed = level not in ("share", "full")
    if is_own:  # decided by PERSON (repo_report.is_reviewee), never by comparing address text
        comments.append(True)
    if is_manager:
        comments.append(view == "full" and not narrowed)  # R2: anything else (incl. an unknown value) is the summary default
    if HR_SCOPE in scopes:
        comments.append(hr_sees_comments is True and not narrowed)  # R3
    return {"comments": any(comments)} if comments else None


def _cell(raw, group):
    """One published cell -> display values. A hidden or malformed cell carries no number at all (A1)."""
    raw = raw if isinstance(raw, dict) else {}
    mean = raw.get("mean")
    if raw.get("shown") is not True or isinstance(mean, bool) or not isinstance(mean, (int, float)):
        return {"shown": False, "asked": False} if raw.get("asked") is False else {"shown": False}
    n = raw.get("n")
    band = raw.get("band")
    return {"shown": True, "mean": mean, "text": f"{mean:.1f}", "cls": f"s{min(5, max(1, round(mean)))}",
            "n": n if isinstance(n, int) and not isinstance(n, bool) else None,
            "single": group == "self" or (group in MANAGERS and n == 1),  # A3: a labelled single answer
            "band": tr(BAND_TITLES[band]) if band in BAND_TITLES else None}


def calibrated_view(value, reason=None):
    """V7: the HR-calibrated overall value as a display chip, or None when not calibrated."""
    if value is None or isinstance(value, bool):
        return None
    v = float(value)
    return {"text": f"{v:.1f}", "cls": f"s{min(5, max(1, round(v)))}", "reason": reason or None}


def _cells(raw_groups, assigned=None, groups=GROUPS):
    """`assigned` = {role: assigned raters} or None (unknown). A hidden group with 0 ASSIGNED raters is `none` («немає»)."""
    raw_groups = raw_groups if isinstance(raw_groups, dict) else {}
    out = {g: _cell(raw_groups.get(g), g) for g in groups}
    for g, cell in out.items():
        if assigned is not None and g != "self" and not cell["shown"] and assigned.get(g, 0) == 0:
            cell["none"] = True
        # a group of one person without a score: nobody is being protected, the person just has not answered
        elif assigned is not None and not cell["shown"] and cell.get("asked", True) and (
                g == "self" or (g in MANAGERS and assigned.get(g) == 1)):
            cell["silent"] = True
    return out


def radar(rows, sections=(), titles=None):
    """A8: one axis per competency when the form has three or more named ones (their figures are the table's
    competency row), else one per question. A series per group from SHOWN cells only (scale 0-5), plus the «others»
    line = the table's average column. A series with a hidden axis is drawn through its shown points only, never as 0.
    Needs 3+ axes."""
    named = [s for s in sections if s["name"]]
    by_competency = len(named) >= 3
    axes = ([(s["name"], s["name"], s["head"]) for s in named] if by_competency
            else [(f"{r['n']}. {r['short']}", r["short"], r) for r in rows])
    n = len(axes)
    if n < 3:
        return None
    c = RADAR_SIZE / 2

    def point(i, value):
        a = -math.pi / 2 + 2 * math.pi * i / n
        return round(c + RADAR_R * value / 5 * math.cos(a), 1), round(c + RADAR_R * value / 5 * math.sin(a), 1)

    rings = [" ".join(f"{x},{y}" for x, y in (point(i, v) for i in range(n))) for v in (1, 2, 3, 4, 5)]
    spokes = [point(i, 5) for i in range(n)]
    labels = []
    for i, (full, name, _) in enumerate(axes):
        x, y = point(i, 5.6)
        side = "mid" if abs(x - c) < 8 else "start" if x > c else "end"
        cut = name if len(name) <= LABEL_LEN else name[:LABEL_LEN - 1].rstrip() + "…"
        labels.append({"text": cut if by_competency else f"{i + 1}. {cut}", "full": full, "x": x, "y": y, "side": side})
    series = []
    lines = [(g, (titles or {}).get(g) or tr(GROUP_TITLES[g]), [figures["cells"][g] for _, _, figures in axes])
             for g in axes[0][2]["cells"]]
    lines.append(("avg", tr("Інші разом"), [figures["average"] for _, _, figures in axes]))
    for key, title, cells in lines:
        pts = [point(i, cell["mean"]) for i, cell in enumerate(cells) if cell["shown"]]
        if pts:
            series.append({"group": key, "title": title, "closed": len(pts) == n, "points": pts,
                           "path": " ".join(f"{x},{y}" for x, y in pts)})
    return {"size": RADAR_SIZE, "pad": RADAR_PAD, "c": c, "rings": rings, "spokes": spokes, "labels": labels,
            "series": series, "by_competency": by_competency}


def _themes(question, group):
    """The published AI themes of one group, or None; anything malformed is left out."""
    block = question.get("themes")
    block = block.get(group) if isinstance(block, dict) else None
    if not isinstance(block, dict) or block.get("src") not in ("ai", "sample") or not isinstance(block.get("items"), list):
        return None
    items = [t for t in block["items"] if isinstance(t, dict) and isinstance(t.get("title"), str)
             and isinstance(t.get("summary"), str) and type(t.get("count")) is int]
    return {"label": tr(THEME_LABELS[block["src"]]), "items": items} if items else None


OTHER_WORDINGS = (("text_self", "self"), ("text_manager", "manager"), ("text_report", "report"))


def wording(meta) -> dict:
    """The title, hint and the other roles' texts of one question (0075), for the roles it was put to."""
    roles = meta.get("roles") or GROUPS
    return {"title": meta.get("title"), "note": meta.get("note"),
            "others": [(tr(GROUP_TITLES[role]), meta[key]) for key, role in OTHER_WORDINGS if meta.get(key) and role in roles]}


def short_title(title, text) -> str:
    """What a report row shows before the full question is opened: the short title, else the part before a colon,
    else the first words."""
    if title:
        return title
    head, colon, _ = text.partition(":")
    if colon and 0 < len(head.strip()) <= SHORT_LEN:
        return head.strip()
    if len(text) <= SHORT_LEN:
        return text
    cut = text[:SHORT_LEN + 1]
    cut = cut.rsplit(" ", 1)[0] if " " in cut else cut[:SHORT_LEN]
    return cut.rstrip(" ,;:.-") + "…"


def _average_of(payload, qid):
    """The published overall average of one question (`qid` None = the total) in one report, or None when hidden."""
    payload = payload if isinstance(payload, dict) else {}
    if qid is None:
        item = payload.get("total")
    else:
        item = next((q for q in payload.get("questions", []) if isinstance(q, dict) and q.get("question") == qid), None)
    cell = _cell(item.get("average") if isinstance(item, dict) else None, "avg")
    return cell["mean"] if cell["shown"] else None


def _team_cell(team, qid):
    mean = team_average((_average_of(r["payload"], qid), r["known"]) for r in team)
    return {"shown": False} if mean is None else _cell({"shown": True, "mean": mean}, "avg")


def _shown(cell):
    """A competency figure (core/competency.summary) as a display cell."""
    return _cell(cell, "avg") if cell["shown"] else cell


def _diff(value):
    return None if value is None else competency.difference_text(value)


def _competency_head(rows, team: bool):
    """The figures of one competency, made only from the figures its rows show."""
    cells = {g: _shown(competency.summary([r["cells"][g] for r in rows])) for g in rows[0]["cells"]}
    average = _shown(competency.summary([r["average"] for r in rows]))
    pairs = [(r["cells"]["self"], r["average"]) for r in rows]
    head = {"cells": cells, "average": average, "diff": _diff(competency.difference(cells["self"], average, pairs))}
    if team:
        head["team"] = _shown(competency.summary([r["team"] for r in rows]))
    return head


def _mean(cell):
    return cell["mean"] if cell["shown"] else None


def _pair(pair):
    """A matched pair of published figures as the two numbers and the change, or «no data»."""
    if pair is None:
        return {"known": False}
    now, before = pair
    return {"known": True, "now": f"{now:.1f}", "before": f"{before:.1f}", "diff": _diff(trend.change(pair))}


def comparison(sections, previous):
    """The «compared with an earlier cycle» block: the average column of both reports, question by question (same
    text), and per competency over the questions both show. `previous` = {cycle_name, released_at, payload,
    questions=[rows of get_questions]} or None."""
    if not previous:
        return None
    before = [(q["text"], _average_of(previous["payload"], q["question_id"])) for q in previous["questions"]
              if q.get("scored") is not False]
    rows = [r for s in sections for r in s["rows"]]
    pairs = iter(trend.match([(r["text"], _mean(r["average"])) for r in rows], before))
    out = []
    for s in sections:
        got = [next(pairs) for _ in s["rows"]]
        if got:
            out.append({"name": s["name"], "head": _pair(trend.pair_mean(got)) if s["name"] else None,
                        "rows": [{"n": r["n"], "label": r["short"], **_pair(p)} for r, p in zip(s["rows"], got)]})
    return {"cycle_name": previous["cycle_name"], "released_at": previous["released_at"], "sections": out}


def development_tips(sections):
    """core/tips.py over the table's figures: per competency when the form names two or more, else per question."""
    named = [s for s in sections if s["name"]]
    topics = ([(s["name"], s["head"]) for s in named] if len(named) >= 2
              else [(r["short"], r) for s in sections for r in s["rows"]])
    return tips([(name, _mean(f["average"]),
                  None if f["diff"] is None else trend.change((f["cells"]["self"]["mean"], f["average"]["mean"])))
                 for name, f in topics])


def build_view(payload, questions, include_comments, assigned=None, meta=None, team=None, previous=None, names=None):
    """Published payload + the cycle form -> everything the template shows. `questions` = [(id, text)] in
    form order. Comments are included only when `include_comments` (R2/R3); otherwise they never reach the page.
    `meta` = {id: the question's row} (0075): an open question has no score row and no number, only comments.
    `team` = the other reports of the department (repo_report.team_reports) or None = no team column."""
    payload = payload if isinstance(payload, dict) else {}
    groups = groups_of(payload)
    titles = {g: tr(GROUP_TITLES[g]) for g in groups}
    if "manager2" in groups:  # two managers sign their scores: the name stands with the role
        titles.update({g: f"{titles[g]}: {name}" for g, name in (names or {}).items() if g in MANAGERS and name})
    by_id = {q.get("question"): q for q in payload.get("questions", []) if isinstance(q, dict)}
    rows, comments = [], []
    meta = meta or {}
    form = competency.ordered([{"id": qid, "text": text, "competency": meta.get(qid, {}).get("competency")}
                               for qid, text in questions])
    for item in form:
        qid, text = item["id"], item["text"]
        q = by_id.get(qid, {})
        m = meta.get(qid, {})
        is_open = m.get("scored") is False
        row = {"n": None if is_open else len(rows) + 1, "text": text or qid, **wording(m),
               "cells": _cells(q.get("groups"), assigned, groups), "average": _cell(q.get("average"), "avg")}
        row["short"] = short_title(row["title"], row["text"])
        row["competency"] = item["competency"]
        row["diff"] = _diff(competency.difference(row["cells"]["self"], row["average"]))
        if team is not None:
            row["team"] = _team_cell(team, qid)
        if is_open:  # no figures: the published cell says only shown (with a count) or hidden
            raw = q.get("groups") if isinstance(q.get("groups"), dict) else {}
            for g, cell in row["cells"].items():
                got = raw.get(g) if isinstance(raw.get(g), dict) else {}
                if got.get("shown") is True:
                    n = got.get("n")
                    cell.update(shown=True, n=n, single=g == "self" or (g in MANAGERS and n == 1))
                    cell.pop("none", None)
        else:
            rows.append(row)
        raw_comments = q.get("comments") if include_comments and isinstance(q.get("comments"), dict) else {}
        blocks = []
        for g in groups:
            items = [s for s in raw_comments.get(g, []) if isinstance(s, str)]  # published order: shuffled once (A6)
            marks = (q.get("comment_src") or {}).get(g) if isinstance(q.get("comment_src"), dict) else None
            marks = marks if isinstance(marks, list) and len(marks) == len(items) else []  # P3: "ai" | "quote"
            entries = [{"text": t, "kind": marks[i] if marks and marks[i] in ("ai", "quote", "sample") else None}
                       for i, t in enumerate(items) if t.strip()]
            if not entries:  # nothing written, or a hidden group: no block at all (the score table says which is hidden)
                continue
            cell = row["cells"][g]
            # A3: a lone assigned manager's comment can exist while the score is blank (cell hidden)
            single = cell["single"] if cell["shown"] else g in ("self", *MANAGERS)
            blocks.append({"group": g, "title": titles[g], "texts": [e["text"] for e in entries],
                           "entries": entries, "ai": any(e["kind"] == "ai" for e in entries), "single": single,
                           "themes": _themes(q, g), "n": cell.get("n")})
        if blocks or (is_open and include_comments):  # an open question stays, with one neutral line
            comments.append({"n": row["n"], "open": is_open, "blocks": blocks,
                             **{k: row[k] for k in ("text", "short", "title", "note", "others", "competency")}})
    total = payload.get("total") if isinstance(payload.get("total"), dict) else {}
    # a payload has a not-asked cell exactly when the groups' question sets differ (every role has a question)
    mixed_roles = any(c.get("asked") is False for r in rows for c in r["cells"].values())
    group_n = {}  # the mock puts n in the column header: the largest published n of the group (None = hidden)
    for g in groups:
        ns = [r["cells"][g]["n"] for r in rows if r["cells"][g]["shown"] and r["cells"][g]["n"] is not None]
        group_n[g] = max(ns) if ns else None
    totals = {"cells": _cells(total.get("groups"), assigned, groups), "average": _cell(total.get("average"), "avg")}
    if team is not None:
        totals["team"] = _team_cell(team, None)
    totals["diff"] = _diff(competency.difference(totals["cells"]["self"], totals["average"],
                                                 [(r["cells"]["self"], r["average"]) for r in rows]))
    sections = [{"name": name, "rows": block, "head": _competency_head(block, team is not None) if name else None}
                for name, block in competency.arrange(rows)]
    grouped = any(i["competency"] for i in form)
    by_author = []  # the same blocks, listed under who wrote them; each question keeps its own shuffled list
    for g in groups:
        found = [(q, b) for q in comments for b in q["blocks"] if b["group"] == g]
        if found:
            by_author.append({"title": titles[g], "items": found})
    # no column when there is no figure at all (no department = no team, so no figure either)
    any_team = team is not None and any(r["team"]["shown"] for r in [*rows, totals])
    ai = payload.get("ai") if isinstance(payload.get("ai"), dict) else {}
    return {"hidden_some": bool(include_comments) and ai.get("hidden_some") is True,  # cycle-wide yes/no, no number
            "sections": sections, "grouped": grouped, "trend": comparison(sections, previous),
            "tips": development_tips(sections),
            "has_diff": any(r["diff"] is not None for r in rows), "group_n": group_n, "mixed_roles": mixed_roles, "rows": rows, "total": totals, "team": any_team,
            "by_author": by_author, "no_answers": [q for q in comments if not q["blocks"]],
            "radar": radar(rows, sections, titles), "comments": comments, "group_titles": titles}


def register(app, repo, report_repo, get_conn, signed_in_email):
    """Mounts the routes. `repo` = the web repo (grant copy, W4); `report_repo` = veilback.web.repo_report."""
    def _manager_names(conn, cycle_id, report):
        if "manager2" not in groups_of(report["payload"]):
            return None
        return report_repo.manager_names(conn, cycle_id, report["reviewee"])

    def page(request, name, **ctx):
        return templates.TemplateResponse(request, name, {"csrf": csrf_token(request), **ctx})

    @app.get("/app/reports")
    def report_list(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        own_only = getattr(request.state, "own_report_only", False)  # stale rights copies (dev_gate)
        is_hr = not own_only and HR_SCOPE in repo.get_scopes(conn, email)
        reports = report_repo.list_visible(conn, email, is_hr)
        if own_only:
            reports = [r for r in reports if report_repo.is_reviewee(conn, email, r["cycle_id"], r["reviewee"])]
        scopes = set() if own_only else repo.get_scopes(conn, email)
        removed = [r for r in repo_report.removed_reports(conn) if not r["archived_at"]] if scopes & {HR_SCOPE, "surveys_admin"} else []
        return page(request, "report_list.html", reports=reports, removed=removed, can_archive="surveys_admin" in scopes,
                    shared=[] if own_only or not share_links_on(request) else repo_share.shared_with_me(conn, email))

    @app.post("/app/reports/{cycle_id}/{reviewee}/ack")
    def report_ack(cycle_id: uuid.UUID, reviewee: str, email: str = Depends(signed_in_email),
                   conn=Depends(get_conn)):
        """E1: only the reviewee, on their own released report; CSRF is the app-wide dependency. Idempotent (E2)."""
        if not report_repo.is_reviewee(conn, email, cycle_id, reviewee):
            raise HTTPException(status_code=403, detail="not allowed")
        report_repo.acknowledge(conn, cycle_id, email)
        return RedirectResponse(f"/app/reports/{cycle_id}/{quote(reviewee)}", status_code=303)

    @app.get("/app/reports/{cycle_id}/{reviewee}")
    def report_page(cycle_id: uuid.UUID, reviewee: str, request: Request,
                    email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        report = report_repo.get_report(conn, cycle_id, reviewee)
        # the right is decided from the person's relation to the reviewee first, so a stranger gets the same 403
        # whether or not a report exists
        scopes = set() if getattr(request.state, "own_report_only", False) else repo.get_scopes(conn, email)
        manager = report_repo.is_manager_of(conn, email, cycle_id, reviewee)
        own = report_repo.is_reviewee(conn, email, cycle_id, reviewee)
        if report is None:
            if access(own, manager, scopes, "summary", False) is None:
                raise HTTPException(status_code=403, detail="not allowed")
            raise HTTPException(status_code=404)
        right = access(own, manager, scopes, report["manager_report_view"], report["hr_sees_comments"],
                       report.get("report_access_level", "share"))
        if right is None:
            raise HTTPException(status_code=403, detail="not allowed")
        # 0096: written before anything is shown; the person's own report is not logged
        repo_viewlog.record(conn, request, email, cycle_id, [report["reviewee"]], repo_viewlog.PAGE)
        form = report_repo.get_questions(conn, cycle_id)
        questions = [(q["question_id"], q["text"]) for q in form]
        blocks = chosen(report.get("report_blocks"))
        comments = right["comments"] and "comments" in blocks
        previous = ("trend" in blocks and not getattr(request.state, "no_comparison", False)
                    and report_repo.earlier_report(conn, cycle_id, report["reviewee"], email, HR_SCOPE in scopes)) or None
        # the CSV and the printed page carry figures of the earlier cycle only if that cycle allows export too
        may_export = bool(previous) and previous.get("report_access_level") == "full"
        if previous and not may_export and getattr(request.state, "for_export", False):
            previous = None
        if previous:
            previous = {**previous, "questions": report_repo.get_questions(conn, previous["cycle_id"])}
        # V7: the calibrated value is shown to every viewer; the reason only to HR (R3), never to the person or manager
        cal = calibrated_view(report.get("calibrated"), report.get("calibration_reason") if HR_SCOPE in scopes and not own else None)
        view = build_view(report["payload"], questions, comments,
                          report_repo.assigned_roles(conn, cycle_id, report["reviewee"]),
                          {q["question_id"]: q for q in form},
                          report_repo.team_reports(conn, cycle_id, report["reviewee"], email, HR_SCOPE in scopes),
                          previous, names=_manager_names(conn, cycle_id, report))
        if view["trend"]:  # 0096: the earlier report is opened too
            repo_viewlog.record(conn, request, email, previous["cycle_id"], [previous["reviewee"]], repo_viewlog.COMPARISON)
        return page(request, "report_page.html", report=report, comments_allowed=comments, blocks=blocks, cal=cal,
                    trend_printable=may_export,
                    no_anonymity=tr(testkeys.NO_ANONYMITY) if testkeys.is_flagged(conn, cycle_id) else None,  # test keys (0057)
                    own=own, **receipt_context(request, email),
                    by_author=request.query_params.get("comments") == "author",
                    share=repo_share.section(conn, email, cycle_id, report["reviewee"])
                    if share_links_on(request) and (own or manager) else None,
                    share_message=tr(SHARE_MESSAGES.get(request.query_params.get("share"), "")), view=view)

    @app.post("/app/reports/{cycle_id}/{reviewee}/share")
    def share_report(cycle_id: uuid.UUID, reviewee: str, request: Request, recipient: str = Form(""),
                     email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        """The reviewee or their approved manager, level share / full: decided by the database (0072), 403 otherwise."""
        if not share_links_on(request):
            raise HTTPException(status_code=403, detail="not allowed")
        result = repo_share.share(conn, email, cycle_id, reviewee, recipient.strip())
        if result not in SHARE_MESSAGES:
            raise HTTPException(status_code=403, detail="not allowed")
        return RedirectResponse(f"/app/reports/{cycle_id}/{quote(reviewee)}?share={result}", status_code=303)

    @app.post("/app/reports/{cycle_id}/{reviewee}/share/{share_id}/withdraw")
    def share_withdraw(cycle_id: uuid.UUID, reviewee: str, share_id: int = Path(ge=1, le=2**63 - 1),
                       email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        """The giver or the person the report is about. The share id alone decides; the path only says where to go back."""
        if not repo_share.withdraw(conn, email, share_id):
            raise HTTPException(status_code=403, detail="not allowed")
        return RedirectResponse(f"/app/reports/{cycle_id}/{quote(reviewee)}?share=withdrawn", status_code=303)

    @app.get("/app/shared/{share_id}")
    def shared_report(request: Request, share_id: int = Path(ge=1, le=2**63 - 1),
                      email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        """The recipient: figures without comments, no export, no forms. One audit row per view."""
        if not share_links_on(request):  # before any lookup: the same page for every id, naming nobody
            return templates.TemplateResponse(request, "error.html", {
                "heading": tr(SHARE_OFF[0]), "text": tr(SHARE_OFF[1]), "back": "/app/"}, status_code=403)
        real = request.session.get("email") if request.session.get("view_as") else None
        live = repo_share.open_shared(conn, real or email, share_id, email if real else None)
        report = report_repo.get_report(conn, live["cycle_id"], live["reviewee"]) if live else None
        if report is None:
            raise HTTPException(status_code=403, detail="not allowed")
        cycle_id = live["cycle_id"]
        repo_viewlog.record(conn, request, email, cycle_id, [report["reviewee"]], repo_viewlog.SHARED)  # 0096
        form = report_repo.get_questions(conn, cycle_id)
        view = build_view(report["payload"], [(q["question_id"], q["text"]) for q in form], False,
                          report_repo.assigned_roles(conn, cycle_id, report["reviewee"]),
                          {q["question_id"]: q for q in form})
        return page(request, "report_page.html", report={k: v for k, v in report.items() if k != "payload"},
                    comments_allowed=False, blocks=chosen(report.get("report_blocks")), cal=calibrated_view(report.get("calibrated")), view=view, own=False,
                    no_anonymity=tr(testkeys.NO_ANONYMITY) if testkeys.is_flagged(conn, cycle_id) else None,
                    shared_until=live["expires_at"])
