"""'Система' (mock system.html): service state for the admin. Every row has a real source: the database (a live
`SELECT 1`), the installed package version, the notification outbox (status counts only) and the age of the last
successful directory and grants sync (grants are a copy refreshed by a job; a stale copy is shown as such). A row
with no source is not shown. Opens for `surveys_admin` (the only admin scope that exists; RULES C1). Nothing here
touches answers or reports (no key share)."""
import time
from importlib import metadata

from fastapi import Depends, HTTPException, Request

from veilback.i18n import tr
from veilback.web.screens import score_settings
from veilback.web import cycle_access
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

ADMIN_SCOPE = "surveys_admin"
SYNCS = (("directory", "Копія довідника"), ("grants", "Копія прав доступу"))


def package_version() -> str:
    try:
        return metadata.version("veilback")
    except metadata.PackageNotFoundError:
        return tr("невідома")


def outbox_counts(conn) -> dict:
    """Mails waiting / failed in the notification outbox (the web role may read only its status and kind columns).
    Reminders are left out: they go to people with an open form, so their number would say how many have not finished;
    so are the sign-in codes of outside reviewers: one in the queue says that the guest is signing in now."""
    row = conn.execute(
        """SELECT count(*) FILTER (WHERE status = 'pending') AS pending,
                  count(*) FILTER (WHERE status = 'failed') AS failed
             FROM notify_outbox WHERE kind NOT IN ('deadline_near', 'reminder_manual', 'reminder_admin', 'reopened',
                                                         'guest_code')""").fetchone()
    return {"pending": int(row["pending"]), "failed": int(row["failed"])}


def age_label(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 1:
        return tr("щойно")
    if minutes < 120:
        return tr("{n} хв тому", n=minutes)
    hours = minutes // 60
    return tr("{n} год тому", n=hours) if hours < 48 else tr("{n} дн. тому", n=hours // 24)

def cycle_counts(conn, actor=None):
    """Total / active (launched) / finished (closed, released) / draft cycles."""
    row = conn.execute(
        """SELECT count(*) AS total,
                  count(*) FILTER (WHERE status = 'launched') AS active,
                  count(*) FILTER (WHERE status IN ('closed', 'released')) AS finished,
                  count(*) FILTER (WHERE status = 'draft') AS draft
             FROM cycle WHERE trial_owner IS NULL AND (%(actor)s::text IS NULL OR administers(%(actor)s, id))""", {"actor": actor}).fetchone()
    return {k: int(row[k]) for k in ("total", "active", "finished", "draft")}


def real_cycles_row(mode, real_cycles) -> dict:
    """The deployment switch for real launches: a setting, not a health check, so it has its own chip."""
    if mode != "real":
        return {"name": tr("Реальні цикли"), "ok": True, "chip": tr("вимкнено"),
                "detail": tr("тестовий режим: реальні цикли неможливі")}
    return {"name": tr("Реальні цикли"), "ok": True, "chip": tr("увімкнено") if real_cycles else tr("вимкнено"),
            "detail": tr("запуск дозволено в налаштуваннях сервера") if real_cycles else
                      tr("запуск вимкнено в налаштуваннях сервера; уже запущені реальні цикли можна завершити")}


def health_rows(conn, repo, max_age_seconds):
    t0 = time.perf_counter()
    conn.execute("SELECT 1").fetchone()
    ms = max(1, round((time.perf_counter() - t0) * 1000))
    rows = [{"name": tr("База даних"), "ok": True, "detail": tr("час відповіді {ms} мс", ms=ms)},
            {"name": tr("Версія пакета"), "ok": True, "detail": package_version(),
             **({"chip": tr("невідома")} if package_version() == tr("невідома") else {})}]
    box = outbox_counts(conn)
    rows.append({"name": tr("Черга сповіщень"), "ok": box["failed"] == 0,
                 "detail": tr("{pending} у черзі, {failed} із помилкою", pending=box["pending"], failed=box["failed"])})
    ages = repo.sync_ages(conn)
    for key, name in SYNCS:
        age = ages.get(key)
        if age is None:
            rows.append({"name": tr(name), "ok": False, "detail": tr("ще не синхронізовано")})
        else:
            fresh = age <= max_age_seconds
            rows.append({"name": tr(name), "ok": fresh,
                         "detail": tr("остання синхронізація {age}", age=age_label(age)) + ("" if fresh else tr(", копія застаріла"))})
    return rows


def register(app, repo, get_conn, signed_in_email, test_mode, max_age_seconds=86400, mode="test",
             real_cycles=False):
    def show(request, conn, scores, status=200):
        return templates.TemplateResponse(request, "system.html", {
            "counts": cycle_counts(conn, cycle_access.reader(request)), "scores": scores, "csrf": csrf_token(request),
            "health": health_rows(conn, repo, max_age_seconds) + [real_cycles_row(mode, real_cycles)], "test_mode": test_mode},
            status_code=status)

    score_settings.register(app, repo, get_conn, signed_in_email, show)

    @app.get("/app/system")
    def system_page(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if ADMIN_SCOPE not in repo.get_scopes(conn, email):
            raise HTTPException(status_code=403, detail="not allowed")
        request.state.reader = email
        return show(request, conn, score_settings.context(conn, request))
