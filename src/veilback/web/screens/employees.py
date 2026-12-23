"""«Співробітники»: the read-only copy of the company directory for `surveys_admin` and `surveys_hr`: name, work email,
department, manager, when the copy was last refreshed, and the mismatch list of the last refresh (W6). The source system
is where a person is changed or removed; nothing here writes. No answer, cycle or participation data."""
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Depends, HTTPException, Request

from veilback.i18n import tr
from veilback.web.screens.shell import templates

SCOPES = {"surveys_admin", "surveys_hr"}
REASONS = {
    "never_signed_in": "Ще жодного разу не входив(ла) в сервіс",
    "ambiguous_address": "Одна пошта в кількох активних записах: такої людини в списку немає",
    "no_source_id": "Запис без ідентифікатора: такої людини в списку немає",
}


def people(conn):
    return conn.execute(
        """SELECT d.display_name, d.work_email, d.department, coalesce(m.display_name, d.manager_email) AS manager
             FROM directory d LEFT JOIN directory m ON lower(m.work_email) = lower(d.manager_email)
            ORDER BY d.display_name, d.work_email""").fetchall()


def mismatches(conn):
    return conn.execute("SELECT work_email, display_name, reason FROM directory_mismatch "
                        "ORDER BY reason, display_name, work_email").fetchall()


def synced_at(conn) -> str | None:
    """Time of the last successful directory refresh, Kyiv time (UTC if the tz database is missing), or None."""
    row = conn.execute("SELECT last_success_at FROM sync_status WHERE sync_type = 'directory'").fetchone()
    if row is None:
        return None
    try:
        return tr("{when} (Київ)", when=row["last_success_at"].astimezone(ZoneInfo("Europe/Kyiv")).strftime("%d.%m.%Y %H:%M"))
    except ZoneInfoNotFoundError:
        return row["last_success_at"].strftime("%d.%m.%Y %H:%M UTC")


def register(app, repo, get_conn, signed_in_email):
    @app.get("/app/admin/employees")
    def employees(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if not SCOPES & set(repo.get_scopes(conn, email)):
            raise HTTPException(status_code=403, detail="not allowed")
        return templates.TemplateResponse(request, "employees.html", {
            "people": people(conn), "synced": synced_at(conn),
            "mismatches": [{**r, "why": tr(REASONS.get(r["reason"], r["reason"]))} for r in mismatches(conn)]})
