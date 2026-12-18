"""'Результати циклу' (calibration, release; mock results.html). The heatmap and 9-box moved to screens/heatmap.py. Figures
come only from `report.payload` (A1-A8, already aggregated; the raw answers are gone, R5). Tabs are plain links (?tab=), no
script. Calibration/release writes are not built: demo data (test mode only) or disabled."""
import uuid
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import psycopg.errors
from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool

from veilback.web import repo_calibrate, repo_report
from veilback.web.demo import results as demo
from veilback.web.screens.heatmap import HEAT_SCOPES
from veilback.web.screens.report import _cell
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token
from veilback.core.cycle_kind import is_test_cycle
from veilback.core.rounding import fmt1

HR_SCOPES = {"surveys_admin", "surveys_hr"}  # the mock's "hr-only" tabs
WRITE_SCOPE = "surveys_hr"  # V1: only HR calibrates and releases
TEST_ONLY = "Лише для тестових циклів у POC"
MAX_REASON = 200
TABS = (("cal", "Калібрування", {WRITE_SCOPE}),("rel", "Публікація й доступ", HR_SCOPES))  # heatmap + 9-box: screens/heatmap.py


def latest_cycle(conn, cycle_id=None):
    """The chosen (or most recent) closed/released cycle that has aggregated reports, or None."""
    return conn.execute(
        """SELECT c.id, c.name, c.status FROM cycle c
            WHERE c.status IN ('closed', 'released') AND EXISTS (SELECT 1 FROM report r WHERE r.cycle_id = c.id)
              AND (%s::uuid IS NULL OR c.id = %s::uuid)
            ORDER BY c.launched_at DESC NULLS LAST, c.id LIMIT 1""", (cycle_id, cycle_id)).fetchone()


def load(conn, cycle_id):
    questions = conn.execute("SELECT question_id, text FROM cycle_question WHERE cycle_id = %s ORDER BY position",
                             (cycle_id,)).fetchall()
    reports = conn.execute(
        """SELECT r.reviewee, COALESCE(d.display_name, r.reviewee) AS name, d.department, r.released_at, r.payload,
                  r.calibrated, r.calibration_reason, r.acknowledged_at
             FROM report r LEFT JOIN directory d ON lower(d.work_email) = lower(r.reviewee)
            WHERE r.cycle_id = %s ORDER BY name""", (cycle_id,)).fetchall()
    return questions, reports


def load_unanswered(conn, cycle_id):
    """Assigned reviewees with no report row (0 valid submissions, the job wrote none): participation-level info, like progress."""
    return conn.execute(
        """SELECT p.reviewee, COALESCE(d.display_name, p.reviewee) AS name
             FROM participant p LEFT JOIN directory d ON lower(d.work_email) = lower(p.reviewee)
            WHERE p.cycle_id = %s AND NOT EXISTS (SELECT 1 FROM report r WHERE r.cycle_id = p.cycle_id AND r.reviewee = p.reviewee)
            GROUP BY p.reviewee, d.display_name ORDER BY name""", (cycle_id,)).fetchall()


NO_ANSWERS = "немає відповідей"


def unanswered_rows(people):
    """Calibration rows for reviewees without a report: all cells hidden, a visible «немає відповідей» note, so that
    "release all" is not silently partial. Not part of the calibration state (no report to calibrate or release)."""
    hidden = {"shown": False}
    return [{"reviewee": p["reviewee"], "locked": False, "name": f"{p['name']} ({NO_ANSWERS})", "calc_value": None,
             "self": hidden, "manager": hidden, "peer": hidden, "calc": hidden, "calibrated": None, "reason": ""}
            for p in people]


def _payload(report):
    return report["payload"] if isinstance(report["payload"], dict) else {}


def calibration(reports):
    out = []
    for r in reports:
        total = _payload(r).get("total")
        total = total if isinstance(total, dict) else {}
        g = total.get("groups") if isinstance(total.get("groups"), dict) else {}
        calc = _cell(total.get("average"), "avg")
        cal = r.get("calibrated")
        out.append({"reviewee": r["reviewee"], "locked": r.get("released_at") is not None, "name": r["name"],
                    "calc_value": _calc_value(_payload(r)),
                    "self": _cell(g.get("self"), "self"), "manager": _cell(g.get("manager"), "manager"),
                    "peer": _cell(g.get("peer"), "peer"), "calc": calc,
                    "calibrated": fmt1(cal) if cal is not None else None, "reason": r.get("calibration_reason") or ""})
    return out


def parse_calibration(form, state):
    """V2: the form's `c:<email>` (value) and `w:<email>` (reason) -> [(reviewee, value|None, reason|None)] for the
    reports of `state` (email -> {calc_value}); a released one becomes a new version in the repo (V3). Raises ValueError."""
    items = []
    for row in state:
        raw = (form.get(f"c:{row['reviewee']}") or "").strip().replace(",", ".")
        reason = (form.get(f"w:{row['reviewee']}") or "").strip()
        if f"c:{row['reviewee']}" not in form:
            continue
        if not raw:
            items.append((row["reviewee"], None, None))
            continue
        try:
            value = Decimal(raw).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        except InvalidOperation:
            raise ValueError(f"{row['name']}: оцінка має бути числом від 1 до 5")
        if not Decimal(1) <= value <= Decimal(5):
            raise ValueError(f"{row['name']}: оцінка має бути від 1 до 5")
        if row["calc_value"] is not None and f"{value:.1f}" == row["calc_value"]:
            items.append((row["reviewee"], None, None))  # equal to the calculated one = no calibration
        elif not reason or len(reason) > MAX_REASON:
            raise ValueError(f"{row['name']}: потрібна причина зміни (до {MAX_REASON} символів)")
        else:
            items.append((row["reviewee"], value, reason))
    return items


def _d(v):
    return {"shown": True, "text": f"{v:.1f}", "cls": f"s{min(5, max(1, round(v)))}"}


def demo_view():
    cal = [{"name": n, "self": _d(s), "manager": _d(m), "peer": _d(p), "calc": _d(c), "calibrated": f"{cb:.1f}", "reason": why}
           for n, s, m, p, c, cb, why in demo.CALIBRATION]
    return cal, [{"name": n, "released": ok} for n, ok in demo.RELEASE]


def _cycle_id(form):
    try:
        return uuid.UUID(str(form.get("cycle")))
    except ValueError:
        raise HTTPException(status_code=400, detail="bad cycle")


def _calc_value(payload):
    total = payload.get("total") if isinstance(payload, dict) else None
    cell = _cell(total.get("average") if isinstance(total, dict) else None, "avg")
    return fmt1(cell["mean"]) if cell["shown"] else None


def write_off(scopes, cycle, test_mode, dev_launch=False):
    """V1/V6: why the calibrate/release controls are off (None = on). Test mode: a TEST name; dev flag: any cycle (K10.1)."""
    if WRITE_SCOPE not in scopes:
        return "лише HR (surveys_hr)"
    if not ((test_mode or dev_launch) and is_test_cycle(cycle["name"], dev_launch)):
        return TEST_ONLY
    if cycle.get("status") != "closed":
        return "цикл уже опубліковано: зміни після публікації не в POC"
    return None


def register(app, repo, get_conn, signed_in_email, test_mode=False, dev_launch=False):
    """`dev_launch` (K10.1 dev flag) opens the V writes for every cycle with real sign-in; demo data stays on
    `test_mode` alone."""

    def render_results(request, conn, email, tab, cycle, error=None, entered=None, status=200):
        scopes = repo.get_scopes(conn, email)
        tabs = [(key, title) for key, title, allowed in TABS if scopes & allowed]
        if not tabs:
            raise HTTPException(status_code=403, detail="not allowed")
        if tab == "cal" and WRITE_SCOPE not in scopes:  # R3: unreleased totals are for HR only
            raise HTTPException(status_code=403, detail="not allowed")
        tab = tab if tab in dict(tabs) else tabs[0][0]
        found = latest_cycle(conn, cycle)
        real = None
        if found:
            questions, reports = load(conn, found["id"])
            silent = unanswered_rows(load_unanswered(conn, found["id"])) if WRITE_SCOPE in scopes else []
            cal_rows = calibration(reports) + silent
            for row in cal_rows:  # a refused save keeps what HR typed
                if entered and f"c:{row['reviewee']}" in entered:
                    row["calibrated"] = (entered.get(f"c:{row['reviewee']}") or "").strip().replace(",", ".")
                    row["reason"] = (entered.get(f"w:{row['reviewee']}") or "").strip()
            real = {"cal": cal_rows,
                    "rel": [{"reviewee": r["reviewee"], "name": r["name"], "released": r["released_at"] is not None,
                             "acked": r.get("acknowledged_at") is not None} for r in reports]}
        dcal, drel = demo_view() if test_mode else (None, None)
        ctx = {"tabs": tabs, "tab": tab, "cycle_name": found["name"] if found else (demo.CYCLE_NAME if test_mode else None),
               "cal": real["cal"] if real else dcal, "rel": real["rel"] if real else drel,
               "demo": real is None and test_mode, "csrf": csrf_token(request), "cycle_id": found["id"] if found else None,
               "write_off": None if not real else write_off(scopes, found, test_mode, dev_launch),
               "saved": request.query_params.get("saved"), "heat_link": bool(scopes & HEAT_SCOPES),
               "error": error}
        return templates.TemplateResponse(request, "results.html", ctx, status_code=status)

    @app.get("/app/results")
    def results_page(request: Request, tab: str = "cal", cycle: uuid.UUID | None = None,
                     email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        return render_results(request, conn, email, tab, cycle)

    def hr_cycle(cycle_id, email, conn):
        """The cycle a V write targets, after the scope (V1), TEST (V6) and closed (V3) checks; else 403/404/409."""
        if WRITE_SCOPE not in repo.get_scopes(conn, email):
            raise HTTPException(status_code=403, detail="not allowed")
        cycle = repo_calibrate.get_cycle(conn, cycle_id)
        if cycle is None:
            raise HTTPException(status_code=404)
        if not ((test_mode or dev_launch) and is_test_cycle(cycle["name"], dev_launch)):
            raise HTTPException(status_code=409, detail=TEST_ONLY)
        if cycle["status"] != "closed":
            raise HTTPException(status_code=409, detail="the cycle is not closed")
        return cycle

    def back(cycle_id, tab):
        return RedirectResponse(f"/app/results?tab={tab}&cycle={cycle_id}&saved=1", status_code=303)

    @app.post("/app/results/calibrate")
    async def calibrate(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        form = await request.form()
        cycle_id = _cycle_id(form)
        hr_cycle(cycle_id, email, conn)
        state = await run_in_threadpool(repo_calibrate.list_state, conn, cycle_id)
        rows = [{"reviewee": k, "name": k, "locked": v["released_at"] is not None,
                 "calc_value": _calc_value(v["payload"])} for k, v in state.items()]
        try:
            items = parse_calibration(form, rows)
        except ValueError as e:  # shown on the page with the entered values, not raw JSON
            return await run_in_threadpool(render_results, request, conn, email, "cal", cycle_id, str(e), form, 400)
        try:
            await run_in_threadpool(repo_calibrate.save_calibration, conn, cycle_id, email, items)
        except repo_calibrate.NotClosed:
            raise HTTPException(status_code=409, detail="the cycle is not closed")
        return back(cycle_id, "cal")

    @app.post("/app/results/access")
    async def access_override(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        """R2: HR names the manager who gets report access, before release; audited (V5)."""
        form = await request.form()
        cycle_id = _cycle_id(form)
        hr_cycle(cycle_id, email, conn)
        reviewee, manager = (form.get("reviewee") or "").strip().lower(), (form.get("manager") or "").strip().lower()
        if not reviewee or "@" not in manager[1:]:
            raise HTTPException(status_code=400, detail="reviewee and manager email are required")
        try:
            await run_in_threadpool(repo_report.set_access_override, conn, cycle_id, reviewee, manager, email)
        except psycopg.errors.RaiseException:  # the DB guard: already released
            raise HTTPException(status_code=409, detail="the report is already released")
        return back(cycle_id, "rel")

    @app.post("/app/results/release")
    async def release(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        form = await request.form()
        cycle_id = _cycle_id(form)
        hr_cycle(cycle_id, email, conn)
        reviewee = None if form.get("all") else (form.get("reviewee") or "").strip() or None
        if reviewee is None and not form.get("all"):
            raise HTTPException(status_code=400, detail="reviewee or all is required")
        try:
            await run_in_threadpool(repo_calibrate.release, conn, cycle_id, email, reviewee)
        except repo_calibrate.NotClosed:
            raise HTTPException(status_code=409, detail="the cycle is not closed")
        except repo_calibrate.NotAggregated:
            raise HTTPException(status_code=409, detail="the cycle is not aggregated yet")  # V4 (0022)
        return back(cycle_id, "rel")

