"""'Система' (mock system.html): service state for the admin. Counts of cycles are real (table `cycle`); the
database row is a live `SELECT 1`; the rest has no table in the POC and comes from `demo/system.py` in test mode
only (chip 'демо-дані'). Opens for `surveys_admin` (the only admin scope that exists; RULES C1). Nothing here
touches answers or reports (no key share)."""
import time

from fastapi import Depends, HTTPException, Request

from veilback.web.demo import system as demo
from veilback.web.screens.shell import templates

ADMIN_SCOPE = "surveys_admin"


def cycle_counts(conn):
    """Total / active (launched) / finished (closed, released) / draft cycles."""
    row = conn.execute(
        """SELECT count(*) AS total,
                  count(*) FILTER (WHERE status = 'launched') AS active,
                  count(*) FILTER (WHERE status IN ('closed', 'released')) AS finished,
                  count(*) FILTER (WHERE status = 'draft') AS draft
             FROM cycle""").fetchone()
    return {k: int(row[k]) for k in ("total", "active", "finished", "draft")}


def health_rows(conn, test_mode):
    t0 = time.perf_counter()
    conn.execute("SELECT 1").fetchone()
    ms = max(1, round((time.perf_counter() - t0) * 1000))
    rows = [{"name": "База даних", "ok": True, "detail": f"час відповіді {ms} мс", "demo": False}]
    for name, detail in demo.HEALTH if test_mode else ():
        rows.append({"name": name, "ok": True, "detail": detail, "demo": True})
    if not test_mode:
        rows += [{"name": n, "ok": None, "detail": "немає даних", "demo": False}
                 for n in ("Застосунок", "Черга Teams-нагадувань", "Резервні копії", "Пошта-відправник")]
    return rows


def register(app, repo, get_conn, signed_in_email, test_mode):
    @app.get("/app/system")
    def system_page(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if ADMIN_SCOPE not in repo.get_scopes(conn, email):
            raise HTTPException(status_code=403, detail="not allowed")
        return templates.TemplateResponse(request, "system.html", {
            "counts": cycle_counts(conn), "health": health_rows(conn, test_mode), "test_mode": test_mode})
