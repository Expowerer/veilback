"""The file of a whole published cycle (HR). A cycle launched under the rules of 0190: the anonymous summary, the
department map as the screen shows it (from four people per department, no number of reports, no names, no personal figure, no report of HR
staff). An older cycle: one line per person and question, competency and total, figures only.

Each person's figures are made by the report page's own view builder from the same published payload, so a hidden
group is as hidden here as there. No comments, no calibration reason, no team column, no reviewer name. The export
follows the rule of one report's export: only a cycle whose access level is `full`. Each download writes one audit
row (migration 0101). Not available while viewing as another person."""
import csv
import io
import uuid

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response

from veilback.core import scoring
from veilback.i18n import tr
from veilback.web import cycle_access, holders, repo_act_as, repo_heatmap, repo_report, report_seal, testkeys
from veilback.web.screens import heatmap, report_export
from veilback.web.screens.report import HR_SCOPE, build_view, groups_of

AUDIT_ACTION = "cycle_export"  # migration 0101
HEAD = ("Особа", "Відділ", "Компетенція", "Тема", "Середнє", "Самооцінка", "Керівник", "Колеги", "Підлеглі",
        "Керівник: не анонімно", "Після калібрування")


def available(cycle) -> bool:
    return bool(cycle) and cycle.get("status") == "released" and cycle.get("report_access_level") == "full"


def load_cycle(conn, cycle_id):
    return conn.execute("SELECT id, name, status, report_access_level, owner_rules FROM cycle "
                        "WHERE id = %s AND access_closed_at IS NULL",
                        (cycle_id,)).fetchone()


def load_reports(conn, cycle_id):
    rows = conn.execute(
        """SELECT r.reviewee, COALESCE(d.display_name, r.reviewee) AS name, r.department, r.payload, r.calibrated
             FROM report r LEFT JOIN directory d ON lower(d.work_email) = lower(r.reviewee)
            WHERE r.cycle_id = %s AND r.released_at IS NOT NULL AND """ + repo_report.CYCLE_OPEN + """
              -- with the new rules the file has departments only: a closed report stays counted (no subtraction)
              AND (r.access_closed_at IS NULL OR EXISTS (SELECT 1 FROM cycle c WHERE c.id = r.cycle_id AND c.owner_rules))
            ORDER BY name, r.reviewee""", (cycle_id,)).fetchall()
    if not rows:
        return []
    seal = report_seal.for_cycle(conn, cycle_id)  # stored encrypted (0095)
    return [seal.open_row(r, r["reviewee"]) for r in rows]


def _value(cell):
    """The bare figure in its own column; a hidden one in the report's words."""
    return report_export.number(cell["text"]) if cell.get("shown") is True else report_export.score(cell)


def person_rows(report, view, second=False, levels=False):
    """The CSV lines of one person, from the view the report page would show HR. `second`: somebody in the cycle has
    two managers, so the file has the second one's column (empty for a person with one). `levels`: the cycle has score
    rules, so the file ends with the level of each topic score and total."""
    def line(competency, title, row, calibrated=""):
        single = tr("так") if any(c.get("shown") is True and c.get("n") == 1
                                  for g, c in row["cells"].items() if g in ("manager", "manager2")) else ""
        return [report["name"], report["department"] or tr("Без відділу"), competency, title, _value(row["average"]),
                *(_value(row["cells"][g]) for g in ("self", "manager")),
                *([_value(row["cells"]["manager2"]) if "manager2" in row["cells"] else ""] if second else []),
                *(_value(row["cells"][g]) for g in ("peer", "report")), single, calibrated,
                *([row["average"].get("level", "")] if levels else [])]

    for section in view["sections"]:
        name = section["name"] or ""
        for row in section["rows"]:
            yield line(name, report_export.question_text(row), row)
        if name:
            yield line(name, tr("Разом за компетенцією"), section["head"])
    cal = report.get("calibrated")
    yield line("", tr("Загалом"), view["total"],
               "" if cal is None else report_export.number(f"{float(cal):.1f}"))


def to_csv(cycle_name, rows, warning=None, second=False, levels=False) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";", quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    head = [[tr("Цикл"), cycle_name], *([[tr("Увага"), warning]] if warning else []), [],
            [tr(h) for h in (*(HEAD if not second else (*HEAD[:7], "Другий керівник", *HEAD[7:])), *(["Рівень"] if levels else []))]]
    for row in [*head, *rows]:
        writer.writerow([report_export.safe(v) for v in row])
    return out.getvalue().encode("utf-8-sig")


def anonymous(conn, cycle, email, warning=None) -> bytes:
    """The department map of one cycle, made by the screen's own functions for this very reader."""
    questions, reports = repo_heatmap.load(conn, cycle["id"], email, False)
    questions, columns = heatmap.topic_columns(questions, reports)
    head, rows = heatmap.by_competency(questions, heatmap.heatmap(questions, columns, heatmap.NEW_K))
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";", quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    lines = [[tr("Цикл"), cycle["name"]], *([[tr("Увага"), warning]] if warning else []),
             [tr("Звіти працівників HR не входять у підсумки.")], [], [tr("Відділ"), *head]]  # no number of reports
    for row in rows:
        cells = [tr("замало даних")] * len(head) if row["hidden"] else [
            report_export.number(c["text"]) if c else tr("замало даних") for c in row["cells"]]
        lines.append([row["team"], *cells])
    for line in lines:
        writer.writerow([report_export.safe(str(v)) for v in line])
    return out.getvalue().encode("utf-8-sig")


def register(app, repo, get_conn, signed_in_email):
    @app.get("/app/results/export.csv")
    def export_cycle(cycle: uuid.UUID, request: Request, email: str = Depends(signed_in_email),
                     conn=Depends(get_conn)):
        if (request.session.get("view_as") or getattr(request.state, "own_report_only", False)
                or HR_SCOPE not in repo.get_scopes(conn, email)):
            raise HTTPException(status_code=403, detail="not allowed")
        found = load_cycle(conn, cycle)
        if found is None or cycle_access.hidden_draft(conn, cycle, found, email):
            raise HTTPException(status_code=404)
        if not available(found):
            raise HTTPException(status_code=403, detail="not allowed")
        warning = " ".join(n for n in (tr(testkeys.NO_ANONYMITY) if testkeys.is_flagged(conn, cycle) else None,
                                       repo_act_as.note(conn, cycle)) if n) or None
        headers = {"Content-Disposition": f'attachment; filename="cycle-360-{cycle}.csv"', "Cache-Control": "no-store"}
        if found.get("owner_rules"):
            data = anonymous(conn, found, email, warning)
            holders.audit(conn, cycle, AUDIT_ACTION, email, "report 360 anonymous summary csv")
            return Response(data, media_type="text/csv; charset=utf-8", headers=headers)
        form = repo_report.get_questions(conn, cycle)
        questions = [(q["question_id"], q["text"]) for q in form]
        meta = {q["question_id"]: q for q in form}
        reports, rows = load_reports(conn, cycle), []
        second = any("manager2" in groups_of(r["payload"]) for r in reports)
        levels = any(scoring.of_report(r["payload"]) for r in reports)
        for report in reports:
            view = build_view(report["payload"], questions, False,
                              repo_report.assigned_roles(conn, cycle, report["reviewee"]), meta)
            rows.extend(person_rows(report, view, second, levels))
        data = to_csv(found["name"], rows, warning, second, levels)
        holders.audit(conn, cycle, AUDIT_ACTION, email, f"report 360 cycle csv; reports: {len(reports)}")
        return Response(data, media_type="text/csv; charset=utf-8", headers=headers)
