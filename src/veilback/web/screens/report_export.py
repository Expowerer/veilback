"""Export of one published 360 report: a CSV file and a print view (the browser saves it as PDF).

Both are made from the report page itself: the page's own endpoint runs first, so the access check, the «published
only» rule and the viewer-filtered data are the page's, not a copy of them. The export only re-formats what that
endpoint handed to its template (CSV) or the HTML it rendered (print). On top of the page's check: the file and the print view exist only at
`report_access_level` `full`, for everyone, the person the report is about included; the comparison with an earlier
cycle is in them only if that earlier cycle is at `full` too. Each export writes one audit row; it says
whose report it was by the report's `audit_ref` (migration 0084), never by a name or an address.

In a cycle with the rules of 0190 there is a CSV only with the switch `files_within_rights` (0330): then the file holds
what this reader's page shows (HR on the list: the total and the competencies, without the comment summaries), says who
made it and when, is refused while viewing or acting as somebody, and several reports of one cycle go into one file."""
import csv
import datetime
import html
import io
import re
import uuid
from zoneinfo import ZoneInfo

from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from veilback.core.report_blocks import chosen
from veilback.i18n import tr
from veilback.web import holders, repo_viewlog, report_address, report_files

PAGE_PATH = report_address.ROUTE
AUDIT_ACTION = "report_export"  # migration 0067
TOO_FEW = "Недостатньо відповідей, щоб показати анонімно (потрібно щонайменше 3)"
NOT_ASKED = "не питали"
NO_ANSWERS = "Немає відповідей, які можна показати."
NOT_ANONYMOUS = "не анонімно"
FORMULA_DIFFERS = "Оцінки цих двох циклів рахували по-різному, тому різницю не показуємо."
KINDS = {"ai": "переписано ШІ", "quote": "слова автора", "sample": "приклад тексту"}
# a spreadsheet reads a cell that starts with one of these as a formula (the last four: full-width = + - @)
FORMULA_START = ("=", "+", "-", "@", "\t", "\r", "\n", "\uff1d", "\uff0b", "\uff0d", "\uff20")
# the same inside a text, after a separator or line break: a spreadsheet that splits the cell there would run the rest
FORMULA_INSIDE = re.compile("([,;\t\r\n] *)(?=[=+\\-@\uff1d\uff0b\uff0d\uff20])")
PRINT_CSS = '<link rel="stylesheet" href="/app/static/css/report_print.css">'
MANY_PATH = "/app/report-files/{cycle_id}"
MAX_REPORTS, MAX_BYTES = 200, 5_000_000
TOO_BIG = "Файл завеликий. Виберіть менше звітів."
ONLY_OPENED = "У файлі лише звіти, які вам відкрито."
MADE_BY = "Файл зробили"
MAIN = '<main class="page">'


def safe(value) -> str:
    text = "" if value is None else str(value)
    lead = "'" if text.startswith(FORMULA_START) else ""
    return lead + FORMULA_INSIDE.sub(r"\1'", text)


def number(text) -> str:
    return str(text).replace(".", ",")  # a Ukrainian Excel reads «4.2» as a date, «4,2» as a number


def score(cell) -> str:
    """One table cell in the page's words; a number only for a shown cell."""
    if cell.get("asked", True) is False:
        return tr(NOT_ASKED)
    if cell.get("shown") is True:
        return number(cell["text"]) + (f" ({cell['band']})" if cell.get("band") else "")
    if cell.get("short"):
        return tr("Недостатньо даних")
    if cell.get("silent"):
        return tr("немає відповіді")
    return tr("немає") if cell.get("none") else tr(TOO_FEW)


def team_score(cell) -> str:
    return number(cell["text"]) if cell["shown"] else tr("замало людей")


def column(view, group) -> str:
    title = view["group_titles"][group]
    if group in ("manager", "manager2") and view["group_n"][group] == 1:
        return f"{title} ({tr(NOT_ANONYMOUS)})"
    return title


def question_text(q) -> str:
    return f"{q['title']}: {q['text']}" if q.get("title") else q["text"]


class Figure(str):
    """A figure this module wrote itself: a negative difference keeps its sign and needs no formula guard."""


def diff_score(value) -> Figure:
    return Figure("" if value is None else number(value))


def _change(p):
    return [number(p["before"]), number(p["now"]), diff_score(p["diff"])] if p["known"] else [p.get("state") or tr("немає даних")]


def hr_cell(cell) -> str:
    """The words of the HR page of scores (hr_scores.html)."""
    if cell.get("shown"):
        return number(cell["text"])
    if cell.get("none"):
        return tr("не рахується")
    return tr("не питали") if cell.get("asked", True) is False else tr("замало відповідей")


def hr_rows(ctx):
    """The CSV rows of the HR page of scores: total, competencies, level. Never a comment or a summary."""
    yield [tr("Звіт"), ctx["person"]]
    yield [tr("Цикл"), ctx["cycle_name"]]
    if ctx.get("acted_note"):
        yield [tr("Увага"), ctx["acted_note"]]
    yield []
    yield [tr("Компетенція"), tr("Оцінка"), tr("Рівень")]
    for title, cell in [*ctx["topics"], (tr("Загалом"), ctx["total"])]:
        yield [title, hr_cell(cell), (cell.get("level") or "") if cell.get("shown") else ""]


def rows_of(ctx):
    """The CSV rows from the report page's own template context."""
    if "topics" in ctx:
        yield from hr_rows(ctx)
        return
    report, view, cal = ctx["report"], ctx["view"], ctx["cal"]
    groups = list(view["group_titles"])
    yield [tr("Звіт"), report["reviewee_name"]]
    yield [tr("Цикл"), report["cycle_name"]]
    yield [tr("Опубліковано"), report["released_at"].strftime("%d.%m.%Y")]
    if report.get("corrected_at"):
        yield [tr("Оновлено"), report["corrected_at"].strftime("%d.%m.%Y")]
    if ctx.get("no_anonymity"):
        yield [tr("Увага"), ctx["no_anonymity"]]
    if ctx.get("acted_note"):
        yield [tr("Увага"), ctx["acted_note"]]
    if report.get("summary"):
        yield [tr("Загальний опис"), report["summary"]]
    yield []
    team, rules = view["team"], view.get("scoring")
    diff = view["has_diff"]

    def group_score(cell):  # under 0330 the file says the level of a group figure too, as the page does
        level = cell.get("level") if ctx.get("files_new") and cell.get("shown") else None
        return f"{score(cell)} · {level}" if level else score(cell)

    def figures(label, row):
        return [label, score(row["average"]), *([row["average"].get("level", "")] if rules else []), *([team_score(row["team"])] if team else []),
                *(group_score(row["cells"][g]) for g in groups), *([diff_score(row["diff"])] if diff else [])]

    yield [tr("Компетенція"), tr("Середнє"), *([tr("Рівень")] if rules else []), *([tr("Середнє команди")] if team else []), *(column(view, g) for g in groups),
           *([tr("Різниця: самооцінка мінус середнє")] if diff else [])]
    for s in view["sections"]:
        if s["name"]:
            yield figures(tr("Компетенція: {name}", name=s["name"]), s["head"])
        elif view["grouped"] and s["rows"]:
            yield [tr("Інші питання")]
        for r in s["rows"]:
            yield figures(f"{r['n']}. {question_text(r)}", r)
    yield figures(tr("Загалом"), view["total"])
    if view.get("median"):
        yield [tr("Типова оцінка у відділі"), number(view["median"])]
    if rules:
        yield [tr("Ваги груп"), *(f"{title}: {weight}" for title, weight in rules["weights"])]
    if cal:
        yield [tr("Узгоджена оцінка"), number(cal["text"])]
        if cal.get("reason"):  # the page gives it to HR only
            yield [tr("Причина узгодженої оцінки (бачить лише HR)"), cal["reason"]]
    past = view["trend"]
    if past:
        yield []
        yield [tr("Попередній цикл"), past["cycle_name"]]
        yield [tr(FORMULA_DIFFERS)] if past["differs"] else [tr("Компетенція"), tr("Було"), tr("Стало"), tr("Зміна")]
        for s in past["sections"]:
            if s["name"]:
                yield [tr("Компетенція: {name}", name=s["name"]), *_change(s["head"])]
            for r in s["rows"]:
                yield [f"{r['n']}. {r['label']}", *_change(r)]
        for r in past["gone"]:
            yield [tr("Компетенція: {name}", name=r["name"]), *_change(r)]
        if past["total"]:
            yield [tr("За спільними компетенціями ({n})", n=past["total"]["topics"]), *_change(past["total"])]
    blocks = ctx.get("blocks") or chosen(None)  # no setting = every block
    recs = ctx.get("recs")
    if recs and recs["shown"] and "tips" in blocks:
        yield []
        yield [tr("Рекомендації"), tr("Дія")]
        for t in recs["shown"]:
            for line in t["lines"]:
                yield [t["title"] or tr("Загальна рекомендація"), line]
    if "tips" in blocks and view["tips"] and not report.get("report_check"):  # 0165
        yield []
        yield [tr("Поради для розвитку"), tr("Дія"), tr("Як зрозуміти, що виходить")]
        for t in view["tips"]:
            for action in t["actions"]:
                yield [t["name"], action, t["sign"]]
    if summaries := ctx.get("summaries"):  # in a file only under 0330, or for the HR reader of an opened report
        yield []
        yield [tr("Компетенція"), tr("Узагальнення коментарів"), tr("Позначка")]
        for s in view["sections"]:
            if s["name"] and (got := summaries.get(s["name"].casefold())):
                mark = tr("приклад тексту") if got["src"] == "sample" else tr("складено ШІ")
                yield [s["name"], got["text"] or got["none"], mark if got["text"] else ""]
    if "comments" not in blocks:
        return
    yield []
    if not ctx["comments_allowed"]:
        yield [tr("У цьому звіті лише оцінки, без коментарів.")]
        return
    if view.get("hidden_some"):
        yield [tr("Частину коментарів не показано, щоб захистити авторів.")]
    yield [tr("Компетенція"), tr("Група"), tr("Коментар"), tr("Позначка")]
    for q in view["comments"]:
        if not q["blocks"]:  # an open question: the same line whether nobody answered or too few did
            yield [question_text(q), "", tr(NO_ANSWERS), ""]
        for b in q["blocks"]:
            themes = b.get("themes")
            for t in themes["items"] if themes else []:
                yield [q["text"], b["title"], f"{t['title']}. {t['summary']}",
                       tr("{label}; коментарів у темі: {n}", label=themes["label"], n=t["count"])]
            single = tr(NOT_ANONYMOUS) if b["single"] and b["group"] != "self" else ""
            for entry in b["entries"]:
                marks = ", ".join(m for m in (single, tr(KINDS.get(entry["kind"], ""))) if m)
                yield [question_text(q), b["title"], entry["text"], marks]
    if not view["comments"]:
        yield [tr("Коментарів немає.")]


def csv_bytes(rows) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";", quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    for row in rows:
        writer.writerow([v if isinstance(v, Figure) else safe(v) for v in row])
    return out.getvalue().encode("utf-8-sig")  # BOM: Excel then reads Cyrillic


def to_csv(ctx, first=()) -> bytes:
    return csv_bytes([*first, *rows_of(ctx)])


def made_line(email) -> list:
    return [tr(MADE_BY), f"{email}, {datetime.datetime.now(ZoneInfo('Europe/Kyiv')):%d.%m.%Y %H:%M}"]


def marked(page_html: str, line: list) -> str:
    """The printed page with who made it and when, above everything else."""
    return page_html.replace(MAIN, f'{MAIN}<p class="file-by">{html.escape(f"{line[0]}: {line[1]}")}</p>', 1)


def file_response(data: bytes, name: str, media="text/csv; charset=utf-8") -> Response:
    """`name` is built from a parsed UUID or a number only: no person in an address or a file name."""
    if len(data) > MAX_BYTES:
        raise HTTPException(status_code=413, detail=tr(TOO_BIG))
    return Response(data, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}"',
                                                     "Cache-Control": "no-store"})


def audit(conn, request, cycle_id, email, what, ref):
    """Under view-as the actor is the REAL signed-in person and the detail names the viewed one."""
    what = f"{what}; report {ref}"  # before the view-as text: the cut to 200 never drops it
    actor, suffix = repo_viewlog.actor_of(request, email)
    holders.audit(conn, cycle_id, AUDIT_ACTION, actor, f"report 360 {what}{suffix}"[:200])


def printable(html: str) -> str:
    """The report page with every closed section opened (a browser does not print a closed one) and the print styles.
    Comment text is escaped by the template, so it cannot contain a tag these replacements would touch."""
    html = re.sub(r"<details\b(?![^>]*\sopen\b)", "<details open", html)
    return html.replace("</head>", PRINT_CSS + "</head>", 1)


def register(app, get_conn, signed_in_email):
    """Call AFTER `report.register`: the report page's endpoint is looked up here (missing = the app does not start)."""
    report_page = next(r.endpoint for r in app.routes
                       if getattr(r, "path", None) == PAGE_PATH and "GET" in r.methods)
    whose = report_address.reviewee(get_conn, signed_in_email)

    def export_page(**kw):
        """(the page as built for a file, its report row, True = a file under the rules of 0330)."""
        request, email = kw["request"], kw["email"]
        request.state.for_export = True  # an earlier cycle below `full` is left out of the comparison
        page = report_page(**kw)  # 403 / 404
        report = page.context.get("report") or page.context["file_of"]  # the HR page of scores has `file_of`
        # «Перегляд, передавання й експорт»: the level is the page's own context; a missing or unknown level refuses
        # 0120: a report the person has not got yet stays on the screen
        if report.get("report_access_level") != "full" or report.get("released_at") is None:
            raise HTTPException(status_code=403, detail="not allowed")
        new = bool(page.context.get("files_new"))
        if new and repo_viewlog.actor_of(request, email)[1]:  # no file for somebody who views or acts as another
            raise HTTPException(status_code=403, detail="not allowed")
        return page, report, new

    @app.get(PAGE_PATH + "/export.csv")
    def export_csv(cycle_id: uuid.UUID, request: Request, reviewee: str = Depends(whose),
                   email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        page, report, new = export_page(cycle_id=cycle_id, reviewee=reviewee, request=request, email=email, conn=conn)
        if report.get("owner_rules") and not new:  # 0190: no file with a person's scores, for anybody
            raise HTTPException(status_code=403, detail="not allowed")
        data = to_csv(page.context, [made_line(email)] if new else ())
        response = file_response(data, f"report-360-{cycle_id}.csv")
        audit(conn, request, cycle_id, email, "csv", report["audit_ref"])
        return response

    @app.get(PAGE_PATH + "/print")
    def print_view(cycle_id: uuid.UUID, request: Request, reviewee: str = Depends(whose),
                   email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        page, report, new = export_page(cycle_id=cycle_id, reviewee=reviewee, request=request, email=email, conn=conn)
        html_ = printable(page.body.decode("utf-8"))
        audit(conn, request, cycle_id, email, "print", report["audit_ref"])
        return HTMLResponse(marked(html_, made_line(email)) if new else html_)

    return export_page


def register_lists(app, get_conn, signed_in_email, export_page):
    """One file of several reports (0330). Call after `register`, with the `export_page` it returns."""
    def file_lists(conn, request, email) -> list:
        """The cycles of which this reader may make a file of several reports: two or more of other people's."""
        if (conn is None or getattr(request.state, "own_report_only", False)
                or repo_viewlog.actor_of(request, email)[1]):
            return []
        is_hr = "surveys_hr" in app.state.scopes_of(conn, email)
        cycles = {}
        for r in app.state.report_repo.list_visible(conn, email, is_hr):
            if r["released_at"] is None and not is_hr:
                continue
            if app.state.report_repo.is_reviewee(conn, email, r["cycle_id"], r["reviewee"]):
                continue  # one's own report is never a row of a list
            cycles.setdefault(r["cycle_id"], []).append(r)
        return [{"cycle_id": cid, "name": rows[0]["cycle_name"],
                 "reports": sorted(rows, key=lambda r: (r["reviewee_name"].casefold(), r["reviewee"]))}
                for cid, rows in cycles.items() if len(rows) > 1 and report_files.cycle_allows_list(conn, cid)]

    app.state.file_lists = file_lists

    @app.post(MANY_PATH)
    def many(cycle_id: uuid.UUID, request: Request, reviewee: list[str] = Form([]), kind: str = Form("csv"),
             email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        """`reviewee` = the report keys of the chosen ones (none = all of the reader's). One refusal refuses the file."""
        found = next((c for c in file_lists(conn, request, email) if c["cycle_id"] == cycle_id), None)
        if found is None or kind not in ("csv", "print"):
            raise HTTPException(status_code=403, detail="not allowed")
        wanted = set(reviewee)
        rows = [r for r in found["reports"] if not wanted or str(r["link_key"]) in wanted]
        if not rows or (wanted and len(rows) != len(wanted)):
            raise HTTPException(status_code=403, detail="not allowed")
        if len(rows) > MAX_REPORTS:
            raise HTTPException(status_code=413, detail=tr(TOO_BIG))
        line = made_line(email)
        pages = [export_page(cycle_id=cycle_id, reviewee=r["reviewee"], request=request, email=email, conn=conn)
                 for r in rows]
        if kind == "csv":
            out = [line, [tr(ONLY_OPENED)]]
            for page, _, _ in pages:
                out += [[], *rows_of(page.context)]
            response = file_response(csv_bytes(out), f"reports-360-{cycle_id}.csv")
        else:
            bodies = [printable(page.body.decode("utf-8")) for page, _, _ in pages]
            inner = "".join('<section class="file-report">' + b.split(MAIN, 1)[1].rsplit("</main>", 1)[0] + "</section>"
                            for b in bodies)
            start, end = bodies[0].split(MAIN, 1)[0], bodies[0].rsplit("</main>", 1)[1]
            whole = marked(f"{start}{MAIN}<p>{html.escape(tr(ONLY_OPENED))}</p>{inner}</main>{end}", line)
            if len(whole.encode("utf-8")) > MAX_BYTES:
                raise HTTPException(status_code=413, detail=tr(TOO_BIG))
            response = HTMLResponse(whole, headers={"Cache-Control": "no-store"})
        for _, report, _ in pages:
            audit(conn, request, cycle_id, email, f"list {kind}", report["audit_ref"])
        return response
