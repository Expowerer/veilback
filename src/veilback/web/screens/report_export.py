"""Export of one published 360 report: a CSV file and a print view (the browser saves it as PDF).

Both are made from the report page itself: the page's own endpoint runs first, so the access check, the «published
only» rule and the viewer-filtered data are the page's, not a copy of them. The export only re-formats what that
endpoint handed to its template (CSV) or the HTML it rendered (print). On top of the page's check: the file and the print view exist only at
`report_access_level` `full`, for everyone, the person the report is about included; the comparison with an earlier
cycle is in them only if that earlier cycle is at `full` too. Each export writes one audit row; it says
whose report it was by the report's `audit_ref` (migration 0084), never by a name or an address."""
import csv
import io
import re
import uuid

from fastapi import Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from veilback.core.report_blocks import chosen
from veilback.i18n import tr
from veilback.web import holders, repo_viewlog, report_address

PAGE_PATH = report_address.ROUTE
AUDIT_ACTION = "report_export"  # migration 0067
TOO_FEW = "Недостатньо відповідей, щоб показати анонімно (потрібно щонайменше 3)"
NOT_ASKED = "не питали"
NO_ANSWERS = "Немає відповідей, які можна показати."
NOT_ANONYMOUS = "не анонімно"
FORMULA_DIFFERS = ("Оцінки цих двох циклів пораховано за різними правилами (формула або ваги груп), тому різницю не "
                   "показано.")
KINDS = {"ai": "перефразовано ШІ", "quote": "цитата (ШІ недоступний)", "sample": "зразок (не ШІ)"}
# a spreadsheet reads a cell that starts with one of these as a formula (the last four: full-width = + - @)
FORMULA_START = ("=", "+", "-", "@", "\t", "\r", "\n", "\uff1d", "\uff0b", "\uff0d", "\uff20")
# the same inside a text, after a separator or line break: a spreadsheet that splits the cell there would run the rest
FORMULA_INSIDE = re.compile("([,;\t\r\n] *)(?=[=+\\-@\uff1d\uff0b\uff0d\uff20])")
PRINT_CSS = '<link rel="stylesheet" href="/app/static/css/report_print.css">'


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
    n = view["group_n"][group]
    title = view["group_titles"][group]
    if n is None or group == "self":
        return title
    return f"{title} (n={n}{', ' + tr(NOT_ANONYMOUS) if group in ('manager', 'manager2') and n == 1 else ''})"


def block_title(block) -> str:
    n = block.get("n")
    return block["title"] + (f" (n={n})" if n and block["group"] != "self" else "")


def question_text(q) -> str:
    return f"{q['title']}: {q['text']}" if q.get("title") else q["text"]


class Figure(str):
    """A figure this module wrote itself: a negative difference keeps its sign and needs no formula guard."""


def diff_score(value) -> Figure:
    return Figure("" if value is None else number(value))


def _change(p):
    return [number(p["before"]), number(p["now"]), diff_score(p["diff"])] if p["known"] else [p.get("state") or tr("немає даних")]


def rows_of(ctx):
    """The CSV rows from the report page's own template context."""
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

    def figures(label, row):
        return [label, score(row["average"]), *([row["average"].get("level", "")] if rules else []), *([team_score(row["team"])] if team else []),
                *(score(row["cells"][g]) for g in groups), *([diff_score(row["diff"])] if diff else [])]

    yield [tr("Тема"), tr("Середнє"), *([tr("Рівень")] if rules else []), *([tr("Середнє команди")] if team else []), *(column(view, g) for g in groups),
           *([tr("Різниця: самооцінка мінус інші")] if diff else [])]
    for s in view["sections"]:
        if s["name"]:
            yield figures(tr("Компетенція: {name}", name=s["name"]), s["head"])
        elif view["grouped"] and s["rows"]:
            yield [tr("Інші питання")]
        for r in s["rows"]:
            yield figures(f"{r['n']}. {question_text(r)}", r)
    yield figures(tr("Загалом"), view["total"])
    if view.get("median"):
        yield [tr("Медіана відділу"), number(view["median"])]
    if rules:
        yield [tr("Ваги груп"), *(f"{title}: {weight}" for title, weight in rules["weights"])]
    if cal:
        yield [tr("Після калібрування"), number(cal["text"])]
        if cal.get("reason"):  # the page gives it to HR only
            yield [tr("Причина калібрування (бачить лише HR)"), cal["reason"]]
    past = view["trend"]
    if past:
        yield []
        yield [tr("Попередній цикл"), past["cycle_name"]]
        yield [tr(FORMULA_DIFFERS)] if past["differs"] else [tr("Тема"), tr("Було"), tr("Стало"), tr("Зміна")]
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
        yield [tr("Поради для розвитку"), tr("Дія"), tr("Ознака, що це працює")]
        for t in view["tips"]:
            for action in t["actions"]:
                yield [t["name"], action, t["sign"]]
    if "comments" not in blocks:
        return
    yield []
    if not ctx["comments_allowed"]:
        yield [tr("Це версія звіту без коментарів: тільки оцінки.")]
        return
    if view.get("hidden_some"):
        yield [tr("У цьому циклі частину коментарів приховано, щоб захистити авторів.")]
    yield [tr("Тема"), tr("Група"), tr("Коментар"), tr("Позначка")]
    for q in view["comments"]:
        if not q["blocks"]:  # an open question: the same line whether nobody answered or too few did
            yield [question_text(q), "", tr(NO_ANSWERS), ""]
        for b in q["blocks"]:
            themes = b.get("themes")
            for t in themes["items"] if themes else []:
                yield [q["text"], block_title(b), f"{t['title']}. {t['summary']}",
                       tr("{label}; коментарів у темі: {n}", label=themes["label"], n=t["count"])]
            single = tr(NOT_ANONYMOUS) if b["single"] and b["group"] != "self" else ""
            for entry in b["entries"]:
                marks = ", ".join(m for m in (single, tr(KINDS.get(entry["kind"], ""))) if m)
                yield [question_text(q), block_title(b), entry["text"], marks]
    if not view["comments"]:
        yield [tr("Коментарів немає.")]


def to_csv(ctx) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";", quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    for row in rows_of(ctx):
        writer.writerow([v if isinstance(v, Figure) else safe(v) for v in row])
    return out.getvalue().encode("utf-8-sig")  # BOM: Excel then reads Cyrillic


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
        kw["request"].state.for_export = True  # an earlier cycle below `full` is left out of the comparison
        page = report_page(**kw)  # 403 / 404
        # «Перегляд, передавання й експорт»: the level is the page's own context; a missing or unknown level refuses
        # 0120: a report the person has not got yet stays on the screen
        if page.context["report"].get("report_access_level") != "full" or page.context["report"].get("released_at") is None:
            raise HTTPException(status_code=403, detail="not allowed")
        return page

    def audit(conn, request, cycle_id, email, what, ref):
        """Under view-as the actor is the REAL signed-in person and the detail names the viewed one."""
        what = f"{what}; report {ref}"  # before the view-as text: the cut to 200 never drops it
        actor, suffix = repo_viewlog.actor_of(request, email)
        holders.audit(conn, cycle_id, AUDIT_ACTION, actor, f"report 360 {what}{suffix}"[:200])

    @app.get(PAGE_PATH + "/export.csv")
    def export_csv(cycle_id: uuid.UUID, request: Request, reviewee: str = Depends(whose),
                   email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        page = export_page(cycle_id=cycle_id, reviewee=reviewee, request=request, email=email, conn=conn)
        if page.context["report"].get("owner_rules"):  # 0190: no file with a person's scores, for anybody
            raise HTTPException(status_code=403, detail="not allowed")
        data = to_csv(page.context)
        audit(conn, request, cycle_id, email, "csv", page.context["report"]["audit_ref"])
        return Response(data, media_type="text/csv; charset=utf-8", headers={  # the name holds a parsed UUID only
            "Content-Disposition": f'attachment; filename="report-360-{cycle_id}.csv"', "Cache-Control": "no-store"})

    @app.get(PAGE_PATH + "/print")
    def print_view(cycle_id: uuid.UUID, request: Request, reviewee: str = Depends(whose),
                   email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        page = export_page(cycle_id=cycle_id, reviewee=reviewee, request=request, email=email, conn=conn)
        html = printable(page.body.decode("utf-8"))
        audit(conn, request, cycle_id, email, "print", page.context["report"]["audit_ref"])
        return HTMLResponse(html)
