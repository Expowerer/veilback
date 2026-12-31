"""'Результати циклу' (calibration, release; mock results.html). The heatmap and 9-box moved to screens/heatmap.py. Figures
come only from `report.payload` (A1-A8, already aggregated; the raw answers are gone, R5). Tabs are plain links (?tab=), no
script. Calibration/release writes follow `cycle_kind.step_refusal` (V6):
a real cycle in real mode, a test cycle in test / dev. After release only a recalibration is possible:
a new report version with a mandatory reason (V3, Q5); there is no un-publish. No cycle = an empty page, no demo data."""
import uuid
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from zoneinfo import ZoneInfo

import psycopg.errors
from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool

from veilback.i18n import tr
from veilback.web.settings import share_links_on
from veilback.web import cycle_access, cycle_frame, repo_act_as, report_files, report_seal, repo_calibrate, repo_report, repo_viewlog, repo_report_check, repo_team_report
from veilback.web.labels import status_chip
from veilback.web.screens.cycle_export import available as export_available
from veilback.web.screens.heatmap import HEAT_SCOPES
from veilback.web.screens import report_access, report_check, report_followup
from veilback.web.screens.report import _cell, access_levels, total_cell
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token
from veilback.core.aggregate import MIN_K
from veilback.core.cycle_kind import step_refusal
from veilback.core.cycle_summary import calibration_hints
from veilback.core.rounding import fmt1
from veilback.core.run_mode import mode_for

HR_SCOPES = {"surveys_admin", "surveys_hr"}  # the mock's "hr-only" tabs
WRITE_SCOPE = "surveys_hr"  # V1: only HR calibrates and releases
MAX_REASON = 200
REASON_NEEDED = ("Поки ви редагували, звіт уже опублікували: зміна опублікованої оцінки потребує причини. Нічого не "
                 "збережено. Додайте причину й збережіть ще раз.")
TABS = (("cal", "Калібрування", {WRITE_SCOPE}),("rel", "Публікація й доступ", HR_SCOPES))  # heatmap + 9-box: screens/heatmap.py


CANCEL_PENDING = "Скасування циклу вже замовлено: доступ не змінюється."


def latest_cycle(conn, cycle_id=None):
    """The chosen (or most recent) closed/released cycle that has aggregated reports, or None."""
    return conn.execute(
        """SELECT c.id, c.name, c.status, c.owner_rules, c.real_run, c.report_access_level, c.manager_report_view, c.hr_sees_comments, c.report_check, c.ack_enabled FROM cycle c
            WHERE c.status IN ('closed', 'released') AND c.access_closed_at IS NULL AND c.trial_owner IS NULL
              AND EXISTS (SELECT 1 FROM report r WHERE r.cycle_id = c.id)
              AND (%s::uuid IS NULL OR c.id = %s::uuid)
            ORDER BY c.launched_at DESC NULLS LAST, c.id LIMIT 1""", (cycle_id, cycle_id)).fetchone()


def result_cycles(conn):
    """Every cycle `latest_cycle` can return (closed/released with aggregated reports), newest first: the switcher."""
    return conn.execute(
        """SELECT c.id, c.name, c.status FROM cycle c
            WHERE c.status IN ('closed', 'released') AND c.access_closed_at IS NULL AND c.trial_owner IS NULL
              AND EXISTS (SELECT 1 FROM report r WHERE r.cycle_id = c.id)
            ORDER BY c.launched_at DESC NULLS LAST, c.id""").fetchall()


def load(conn, cycle_id):
    questions = conn.execute("SELECT question_id, text FROM cycle_question WHERE cycle_id = %s ORDER BY position",
                             (cycle_id,)).fetchall()
    reports = conn.execute(
        """SELECT r.reviewee, COALESCE(d.display_name, r.reviewee) AS name, d.department, r.released_at, r.reviewee_person, r.payload,
                  r.calibrated, r.calibration_reason, r.calibrated_at,
                  coalesce((SELECT display_name FROM directory WHERE lower(work_email) = lower(r.calibrated_by)),
                           r.calibrated_by) AS calibrated_by, """ + repo_report.ACKNOWLEDGED + """ AS acknowledged_at, r.access_manager, report_default_manager(r.cycle_id, r.reviewee) AS dir_manager,
                  r.access_manager2, c.recipients_fixed, c.owner_rules,
                  (SELECT string_agg(COALESCE(m.display_name, x.person_key), ', ' ORDER BY x.role)
                     FROM report_recipient x LEFT JOIN directory m ON m.person_key = x.person_key
                    WHERE x.cycle_id = r.cycle_id AND x.reviewee = lower(r.reviewee)) AS chosen_names,
                  (SELECT string_agg(COALESCE(m.display_name, m.work_email), ', ' ORDER BY m.work_email = r.access_manager2)
                     FROM directory m WHERE lower(m.work_email) IN (r.access_manager, r.access_manager2)) AS opened_by,
                  (SELECT o.manager_email FROM report_access_override o
                    WHERE o.cycle_id = r.cycle_id AND o.reviewee = lower(r.reviewee)) AS override_manager,
                  (SELECT m.display_name FROM directory m WHERE lower(m.work_email) = COALESCE(
                      CASE WHEN r.released_at IS NOT NULL THEN r.access_manager ELSE
                           (SELECT o.manager_email FROM report_access_override o
                             WHERE o.cycle_id = r.cycle_id AND o.reviewee = lower(r.reviewee)) END,
                      CASE WHEN r.released_at IS NULL THEN report_default_manager(r.cycle_id, r.reviewee) END)
                    ORDER BY m.work_email LIMIT 1) AS access_name
             FROM report r JOIN cycle c ON c.id = r.cycle_id
             LEFT JOIN directory d ON lower(d.work_email) = lower(r.reviewee)
            WHERE r.cycle_id = %s AND """ + repo_report.OPEN_REPORT + " ORDER BY name", (cycle_id,)).fetchall()
    if reports:
        seal = report_seal.for_cycle(conn, cycle_id)
        reports = [seal.open_row(r, r["reviewee"]) for r in reports]
    return questions, reports


def hide_own(conn, reports, email):
    """The reader's own report, while it is not open to them, without its figures (one row, no payload)."""
    me = repo_report.own_key(conn, email)
    return [{**r, "payload": {}, "calibrated": None, "calibration_reason": None}
            if r["released_at"] is None and (r["reviewee"].lower() == email.lower() or (me and r["reviewee_person"] == me))
            else r for r in reports]


def _number(text):
    return int(text) if text and text.isascii() and text.isdigit() and len(text) < 6 else None


def load_unanswered(conn, cycle_id):
    """Assigned reviewees with no report row (0 valid submissions, the job wrote none): participation-level info, like progress."""
    return conn.execute(
        """SELECT p.reviewee, COALESCE(d.display_name, p.reviewee) AS name
             FROM participant p LEFT JOIN directory d ON lower(d.work_email) = lower(p.reviewee)
            WHERE p.cycle_id = %s AND NOT EXISTS (SELECT 1 FROM report r WHERE r.cycle_id = p.cycle_id AND r.reviewee = p.reviewee)
            GROUP BY p.reviewee, d.display_name ORDER BY name""", (cycle_id,)).fetchall()


def load_managers(conn, cycle_id):
    """The assigned manager of every reviewee who has exactly one: only then is the report's manager figure that
    person's own."""
    return conn.execute(
        """SELECT m.reviewee, m.role, COALESCE((SELECT d.display_name FROM directory d
                                                 WHERE lower(d.work_email) = m.manager
                                                 ORDER BY d.work_email LIMIT 1), m.manager) AS name, m.manager
             FROM (SELECT lower(reviewee) AS reviewee, role, min(lower(reviewer)) AS manager FROM participant
                    WHERE cycle_id = %s AND role IN ('manager', 'manager2') AND approved
                    GROUP BY lower(reviewee), role HAVING count(*) = 1) m""", (cycle_id,)).fetchall()


def manager_hints(reports, load_assigned):
    """Calibration hints from the «Керівник» column of the calibration table (HR only): shown figures only.
    `load_assigned` () -> `load_managers` rows; not asked for when there are too few figures for any hint."""
    figures = []
    for r in reports:
        total = _payload(r).get("total")
        groups = total.get("groups") if isinstance(total, dict) else None
        for role in ("manager", "manager2"):  # each manager's own figure counts for that manager
            cell = _cell(groups.get(role) if isinstance(groups, dict) else None, role)
            if cell["shown"]:
                figures.append(((r["reviewee"].lower(), role), cell["mean"]))
    if len(figures) < MIN_K:
        return None
    managers = load_assigned()
    by_reviewee = {(m["reviewee"], m.get("role", "manager")): m for m in managers}
    names = {m["manager"]: m["name"] for m in managers}
    hints = calibration_hints((by_reviewee[who]["manager"], mean) for who, mean in figures if who in by_reviewee)
    if hints:
        for row in hints["rows"]:
            row["name"] = names[row["manager"]]
    return hints


NO_ANSWERS = "немає відповідей"


def unanswered_rows(people):
    """Calibration rows for reviewees without a report: all cells hidden, a visible «немає відповідей» note, so that
    "release all" is not silently partial. Not part of the calibration state (no report to calibrate or release)."""
    hidden = {"shown": False}
    return [{"reviewee": p["reviewee"], "locked": False, "name": f"{p['name']} ({tr(NO_ANSWERS)})", "calc_value": None,
             "self": hidden, "manager": hidden, "peer": hidden, "calc": hidden, "calibrated": None, "reason": "", "no_report": True}
            for p in people]


def _payload(report):
    return report["payload"] if isinstance(report["payload"], dict) else {}


def access_manager(report) -> dict:
    """Who will read (or reads) the report as the manager, and whether HR named that person."""
    released = report.get("released_at") is not None
    if report.get("recipients_fixed"):  # chosen before the launch: nothing to change here
        names = report.get("opened_by") if released and not report.get("owner_rules") else report.get("chosen_names")
        return {"fixed": True, "email": report.get("access_manager"), "name": names, "by_hr": False, "can_reset": False}
    chosen = report.get("access_manager") if released else report.get("override_manager") or report.get("dir_manager")
    by_hr = not released and bool(report.get("override_manager")) and report["override_manager"] != report.get("dir_manager")
    return {"email": chosen, "name": report.get("access_name") or chosen, "by_hr": by_hr,
            "can_reset": by_hr and bool(report.get("dir_manager"))}


KYIV = ZoneInfo("Europe/Kyiv")
MANUAL_OFF = "Ручну зміну оцінок вимкнено в налаштуваннях сервера."
MANUAL_REAL = "У справжньому циклі оцінки вручну не змінюються."


def calibration(reports):
    out = []
    for r in reports:
        total = _payload(r).get("total")
        total = total if isinstance(total, dict) else {}
        g = total.get("groups") if isinstance(total.get("groups"), dict) else {}
        calc = total_cell(_payload(r))
        cal = r.get("calibrated")
        out.append({"reviewee": r["reviewee"], "locked": r.get("released_at") is not None, "name": r["name"],
                    "calc_value": _calc_value(_payload(r)),
                    "self": _cell(g.get("self"), "self"), "manager": _cell(g.get("manager"), "manager"),
                    "manager2": _cell(g.get("manager2"), "manager2") if "manager2" in g else None,
                    "peer": _cell(g.get("peer"), "peer"), "calc": calc,
                    "calibrated": fmt1(cal) if cal is not None else None, "reason": r.get("calibration_reason") or "",
                    "by": r.get("calibrated_by"),
                    "at": r["calibrated_at"].astimezone(KYIV) if r.get("calibrated_at") else None})
    return out


def parse_calibration(form, state):
    """V2: the form's `c:<email>` (value) and `w:<email>` (reason) -> [(reviewee, value|None, reason|None)] for the
    reports of `state` (email -> {calc_value, calibrated}); a released one becomes a new version in the repo (V3). Raises ValueError.
    A released (`locked`) row is only ever CHANGED with a reason (Q5): blank = untouched, the same value = untouched, the
    calculated value = back to calculated (value None, reason kept)."""
    items = []
    for row in state:
        raw = (form.get(f"c:{row['reviewee']}") or "").strip().replace(",", ".")
        reason = (form.get(f"w:{row['reviewee']}") or "").strip()
        if f"c:{row['reviewee']}" not in form:
            continue
        if row.get("locked"):
            if raw:
                items.extend(_locked_item(row, raw, reason))
            continue
        if not raw:
            items.append((row["reviewee"], None, None))
            continue
        value = _value(row, raw)
        if row["calc_value"] is not None and f"{value:.1f}" == row["calc_value"]:
            items.append((row["reviewee"], None, None))  # equal to the calculated one = no calibration
        elif not reason or len(reason) > MAX_REASON:
            raise ValueError(tr("{name}: потрібна причина зміни (до {n} символів)", name=row["name"], n=MAX_REASON))
        else:
            items.append((row["reviewee"], value, reason))
    return items


def _value(row, raw):
    try:
        value = Decimal(raw).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        raise ValueError(tr("{name}: оцінка має бути числом від 1 до 5", name=row["name"]))
    if not Decimal(1) <= value <= Decimal(5):
        raise ValueError(tr("{name}: оцінка має бути від 1 до 5", name=row["name"]))
    return value


def _locked_item(row, raw, reason):
    """Recalibration of a released report (Q5): [] when nothing changes, else one item that always carries a reason."""
    value = _value(row, raw)
    if f"{value:.1f}" == (row.get("calibrated") or row["calc_value"]):
        return []
    if not reason or len(reason) > MAX_REASON:
        raise ValueError(tr("{name}: потрібна причина зміни після публікації (до {n} символів)", name=row["name"], n=MAX_REASON))
    back_to_calc = row["calc_value"] is not None and f"{value:.1f}" == row["calc_value"]
    return [(row["reviewee"], None if back_to_calc else value, reason)]


def viewing_as(request) -> bool:
    """Looking at the portal as another person: the whole-cycle CSV is refused then, so it is not offered."""
    return bool(request.session.get("view_as"))


def _cycle_id(form):
    try:
        return uuid.UUID(str(form.get("cycle")))
    except ValueError:
        raise HTTPException(status_code=400, detail="bad cycle")


def _calc_value(payload):
    """The calculated total as the change-by-hand form compares it: one decimal, the step of its list of values."""
    cell = total_cell(payload)
    return fmt1(cell["mean"]) if cell["shown"] else None


def write_off(scopes, cycle, mode):
    """V1/V6: why the calibrate/release controls are off (None = on). V6 is the same `step_refusal` the POST routes use."""
    if WRITE_SCOPE not in scopes:
        return tr("лише HR")
    if refusal := step_refusal(cycle, mode):
        return tr(refusal)
    if cycle.get("status") != "closed":
        return tr("цикл уже опубліковано, повторна публікація і відкликання не передбачені")
    return None


def access_card(cycle, share_links=False, hr_opened=False):
    """The read-only card of the results tab: the cycle's access level (set in the draft, locked at launch) and the two
    older settings it narrows. A value outside the known three is shown as the narrowest one, as `report.access` treats it.
    `hr_opened` = a report its person opened to HR shows the comment summaries (both switches of the cycle)."""
    level = cycle.get("report_access_level", "share")
    levels = access_levels(share_links)
    title, text = levels.get(level) or levels["view"]
    text = tr(text)
    if cycle.get("owner_rules"):  # 0300
        text += " " + tr("Людина, про яку звіт, може на обмежений час відкрити свій звіт одному фахівцю HR або своєму керівникові.")
    if hr_opened:
        text += " " + tr("Фахівець HR, якому відкрили звіт, бачить і узагальнення коментарів.")
    return {"title": tr(title), "text": text,
            "manager": tr("повний") if cycle.get("manager_report_view") == "full" else tr("стислий"),
            "hr_comments": cycle.get("hr_sees_comments") is True,
            "older_settings": not cycle.get("owner_rules")}  # 0190: who reads is chosen on the access page instead


def cal_write_off(scopes, cycle, mode):
    """Why saving a calibration is off. Same gates as `write_off`, except that a `released` cycle stays open: there it is a
    recalibration (a new report version with a reason), never an un-publish."""
    if cycle.get("status") == "released":
        cycle = {**cycle, "status": "closed"}
    return write_off(scopes, cycle, mode)


def register(app, repo, get_conn, signed_in_email, test_mode=False, dev_launch=False):
    """`dev_launch` (K10.1 dev flag) opens the V writes for every cycle with real sign-in; demo data stays on
    `test_mode` alone. In real mode the writes work on a cycle launched as real."""
    mode = mode_for(test_mode, dev_launch)

    def render_results(request, conn, email, tab, cycle, error=None, entered=None, status=200):
        scopes = repo.get_scopes(conn, email)
        manual = getattr(request.app.state, "manual_scores", False)
        tabs = [(key, tr(title if manual or key != "cal" else "Оцінки")) for key, title, allowed in TABS if scopes & allowed]
        if not tabs:
            raise HTTPException(status_code=403, detail="not allowed")
        if cycle and conn is not None and not cycle_access.administers(conn, email, cycle):
            row = conn.execute("SELECT status, access_closed_at FROM cycle WHERE id = %s", (cycle,)).fetchone()
            if row is None or row["status"] == "draft" or row["access_closed_at"]:  # somebody else's draft is as unknown as none
                raise HTTPException(status_code=404)
        limit = cycle_access.limited(scopes, cycle_access.HR_EXEC_TOO)
        listed = cycle_access.only(conn, email, scopes, result_cycles(conn), cycle_access.HR_EXEC_TOO)
        found = latest_cycle(conn, cycle)
        if limit and found and not cycle_access.administers(conn, email, found["id"]):  # the menu link: the newest of
            found = latest_cycle(conn, listed[0]["id"]) if listed else None             # their own, never of all
        if found and found.get("owner_rules"):  # 0190: no table of people by score
            if tab == "cal":
                raise HTTPException(status_code=403, detail="not allowed")
            tabs = [t for t in tabs if t[0] != "cal"]
            if not tabs:
                raise HTTPException(status_code=403, detail="not allowed")
        if tab is None:  # the menu link: the first tab this person may open
            tab = "cal" if WRITE_SCOPE in scopes and "cal" in dict(tabs) else tabs[0][0]
        if tab == "cal" and WRITE_SCOPE not in scopes:  # R3: unreleased totals are for HR only
            raise HTTPException(status_code=403, detail="not allowed")
        tab = tab if tab in dict(tabs) else tabs[0][0]
        owner = bool(found and found.get("owner_rules"))  # 0190: only names and states
        manual = manual and not owner
        manual = manual and not (found and found.get("real_run"))
        real = None
        unsaid = owner and conn is not None and not repo_report.on_hr_list(conn, email, found["id"])  # no list of names and states
        if found:
            questions, reports = load(conn, found["id"])
            if found.get("report_check"):  # 0120: HR's own report is somebody else's to check: no figure of it before it is open
                reports = hide_own(conn, reports, email)
            silent = unanswered_rows(load_unanswered(conn, found["id"])) if WRITE_SCOPE in scopes else []
            cal_rows = [] if owner else calibration(reports) + silent
            for row in cal_rows:  # a refused save keeps what HR typed
                if entered and f"c:{row['reviewee']}" in entered:
                    row["calibrated"] = (entered.get(f"c:{row['reviewee']}") or "").strip().replace(",", ".")
                    row["reason"] = (entered.get(f"w:{row['reviewee']}") or "").strip()
            hints = manager_hints(reports, lambda: load_managers(conn, found["id"])) if tab == "cal" and manual else None
            real = {"cal": cal_rows, "hints": hints,
                    "rel": [{"reviewee": r["reviewee"], "name": r["name"], "released": r["released_at"] is not None,
                             "acked": r.get("acknowledged_at"), "manager": access_manager(r)} for r in reports] if not unsaid else []}
            if tab == "cal":  # 0096: the table shows every person's scores
                repo_viewlog.record(conn, request, email, found["id"], [r["reviewee"] for r in reports],
                                    repo_viewlog.CALIBRATION)
        for row in (real or {}).get("cal", []):  # the refusal of a calibration names the person, not the address
            if error and error.startswith(f"{row['reviewee']}:"):
                error = row["name"] + error[len(row["reviewee"]):]
        removed = [] if found else [r for r in repo_report.removed_reports(conn, cycle) if cycle or not r["archived_at"]]
        removed = cycle_access.only(conn, email, scopes, removed, cycle_access.HR_EXEC_TOO)
        ctx = {"frame": cycle_frame.build(request, conn, found, "reports") if found and tab == "rel" else None,
               "removed": removed, "can_archive": "surveys_admin" in scopes, "tabs": tabs, "tab": tab, "cycles": [dict(c, status_label=status_chip(c.get("status"))[1]) for c in listed],
               "status": status_chip(found.get("status")) if found else None, "cycle_name": found["name"] if found else None,
               "cal": real["cal"] if real else [], "hints": real["hints"] if real else None, "manual": manual,
               # off: values stored while it was on stay on the table, marked, read only
               "stored": bool(real) and any(r["calibrated"] or r["reason"] for r in real["cal"]),
               "cycle_anonymous": bool(found and found.get("owner_rules")),
               "cycle_csv": WRITE_SCOPE in scopes and export_available(found) and not viewing_as(request),
               "cycle_csv_off": bool(WRITE_SCOPE in scopes and not viewing_as(request) and found and found.get("status") == "released" and not export_available(found)),
               "rel": real["rel"] if real else [],
               "csrf": csrf_token(request), "cycle_id": found["id"] if found else None,
               "write_off": None if not real else write_off(scopes, found, mode),
               "cal_off": None if not real else cal_write_off(scopes, found, mode),
               "recalibrating": bool(found and found.get("status") == "released"),
               "access": access_card(found, share_links_on(request), report_files.hr_full_comments(conn, found["id"])) if found else None,
               "team_intro_link": bool(found) and tab == "rel" and repo_team_report.may_edit_intro(
                   conn, email, scopes, found["id"], getattr(request.app.state, "team_reports", False)),
               "saved": request.query_params.get("saved"), "opened_all": request.query_params.get("all") == "1", "heat_link": bool(scopes & HEAT_SCOPES),
               "check": report_check.cycle_list(conn, found, reports, email, WRITE_SCOPE in scopes, datetime.now(timezone.utc))
               if found and found.get("report_check") and tab == "rel" and not unsaid else None,
               "unsaid": unsaid, "checked_first": bool(found and found.get("report_check")), "is_hr": WRITE_SCOPE in scopes,
               "alone": unsaid and WRITE_SCOPE in scopes and repo_report_check.alone_with_own(conn, found["id"], email),
               "ack_asked": bool(found and found.get("ack_enabled")),
               "marked": _number(request.query_params.get("marked")), "left_unmarked": _number(request.query_params.get("left")),
               "openings": [dict(o, at=o["at"].astimezone(KYIV)) for o in repo_viewlog.openings(conn, found["id"])] if found and tab == "rel" and WRITE_SCOPE in scopes and not unsaid else None,
               "acted_note": repo_act_as.note(conn, found["id"]) if found else None, "error": error,
               "published": report_access.card(conn, found["id"], email) if found and tab == "rel" and not unsaid
               and WRITE_SCOPE in scopes and not step_refusal(found, mode) and not viewing_as(request) else None}
        return templates.TemplateResponse(request, "results.html", ctx, status_code=status)

    @app.get("/app/results")
    def results_page(request: Request, tab: str | None = None, cycle: uuid.UUID | None = None,
                     email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        return render_results(request, conn, email, tab, cycle)

    def hr_cycle(cycle_id, email, conn, recalibration=False):
        """The cycle a V write targets, after the scope (V1), admission (V6) and closed (V3) checks; else 403/404/409.
        `recalibration`: a `released` cycle also passes (a new report version, never a release)."""
        if WRITE_SCOPE not in repo.get_scopes(conn, email):
            raise HTTPException(status_code=403, detail="not allowed")
        cycle = repo_calibrate.get_cycle(conn, cycle_id)
        if cycle is None:
            raise HTTPException(status_code=404)
        if refusal := step_refusal(cycle, mode):
            raise HTTPException(status_code=409, detail=tr(refusal))
        if cycle["status"] != "closed" and not (recalibration and cycle["status"] == "released"):
            raise HTTPException(status_code=409, detail="the cycle is not closed")
        return cycle

    def back(cycle_id, tab, saved=True, bulk=False):
        return RedirectResponse(f"/app/results?tab={tab}&cycle={cycle_id}&saved={int(saved)}{'&all=1' if bulk else ''}",
                                status_code=303)

    @app.post("/app/results/calibrate")
    async def calibrate(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if not getattr(request.app.state, "manual_scores", False):  # also for a hand-made POST
            raise HTTPException(status_code=403, detail=tr(MANUAL_OFF))
        form = await request.form()
        cycle_id = _cycle_id(form)
        target = hr_cycle(cycle_id, email, conn, recalibration=True)
        if target["real_run"]:
            raise HTTPException(status_code=403, detail=tr(MANUAL_REAL))
        if target.get("owner_rules"):  # no table of people by score, so no change by hand either
            raise HTTPException(status_code=403, detail="not allowed")
        state = await run_in_threadpool(repo_calibrate.list_state, conn, cycle_id)
        rows = [{"reviewee": k, "name": k, "locked": v["released_at"] is not None,
                 "calc_value": _calc_value(v["payload"]),
                 "calibrated": fmt1(v["calibrated"]) if v.get("calibrated") is not None else None} for k, v in state.items()]
        try:
            items = parse_calibration(form, rows)
        except ValueError as e:  # shown on the page with the entered values, not raw JSON
            return await run_in_threadpool(render_results, request, conn, email, "cal", cycle_id, str(e), form, 400)
        try:
            changed = await run_in_threadpool(repo_calibrate.save_calibration, conn, cycle_id, email, items)
        except repo_calibrate.ReasonNeeded:  # before NotClosed, its base class: the cycle IS closed here
            return await run_in_threadpool(render_results, request, conn, email, "cal", cycle_id, tr(REASON_NEEDED), form, 409)
        except repo_calibrate.NotClosed:
            raise HTTPException(status_code=409, detail="the cycle is not closed")
        return back(cycle_id, "cal", bool(changed))

    @app.post("/app/results/access")
    async def access_override(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        """R2: HR names the manager who gets report access, before release; audited (V5)."""
        form = await request.form()
        cycle_id = _cycle_id(form)
        if hr_cycle(cycle_id, email, conn).get("cancelling"):
            raise HTTPException(status_code=409, detail=tr(CANCEL_PENDING))
        reviewee, manager = (form.get("reviewee") or "").strip().lower(), (form.get("manager") or "").strip().lower()
        if form.get("action") == "reset":  # back to the directory's manager (the web role may not delete the row)
            manager = await run_in_threadpool(repo_report.directory_manager, conn, reviewee) if reviewee else None
            if not manager:
                raise HTTPException(status_code=400, detail="no manager in the directory")
        else:
            if not reviewee or "@" not in manager[1:]:
                raise HTTPException(status_code=400, detail="reviewee and manager email are required")
            if manager == reviewee:
                raise HTTPException(status_code=400, detail="a person cannot be their own manager")
            if not await run_in_threadpool(repo_report.in_directory, conn, manager):
                raise HTTPException(status_code=400, detail="the manager is not in the directory")
        try:
            await run_in_threadpool(repo_report.set_access_override, conn, cycle_id, reviewee, manager, email)
        except psycopg.errors.RaiseException:  # the DB guard: already released
            raise HTTPException(status_code=409, detail="the report is already released, or who opens it was fixed at launch")
        return back(cycle_id, "rel")

    report_access.register(app, get_conn, signed_in_email, repo, mode)  # 0310

    @app.post("/app/results/release")
    async def release(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        form = await request.form()
        cycle_id = _cycle_id(form)
        target = hr_cycle(cycle_id, email, conn)
        reviewee = None if form.get("all") else (form.get("reviewee") or "").strip() or None
        if reviewee is None and not form.get("all"):
            raise HTTPException(status_code=400, detail="reviewee or all is required")
        unsaid = await run_in_threadpool(repo_report.states_unsaid, conn, email, cycle_id)
        if unsaid and reviewee is not None:  # one report by name: the answer would tell who has none
            raise HTTPException(status_code=403, detail="not allowed")
        if form.get("all") and form.get("confirm") != "1":  # cannot be undone: a page with the count comes first
            n = await run_in_threadpool(repo_report_check.to_open, conn, cycle_id)
            if n or unsaid:  # asked whatever the state: without the page this reader would learn that nothing is checked
                return templates.TemplateResponse(request, "release_confirm.html", {
                    "csrf": csrf_token(request), "cycle_id": cycle_id, "n": None if unsaid else n, "checked_first": target["report_check"]})
        try:
            await run_in_threadpool(report_followup.release, conn, cycle_id, email, reviewee, report_check.figures_of)  # + 0296
        except repo_calibrate.NotChecked:  # before NotClosed, its base class
            raise HTTPException(status_code=409, detail="the report is not checked yet")
        except repo_calibrate.NotClosed:
            raise HTTPException(status_code=409, detail="the cycle is not closed")
        except repo_calibrate.NotAggregated:
            raise HTTPException(status_code=409, detail="the cycle is not aggregated yet")  # V4 (0022)
        return back(cycle_id, "rel", bulk=reviewee is None)

