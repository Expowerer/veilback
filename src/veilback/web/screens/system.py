"""'Система' (mock system.html): service state for the admin. Every row has a real source: the database (a live
`SELECT 1`), the installed package version, the notification outbox (status counts only) and the age of the last
successful directory and grants sync (grants are a copy refreshed by a job; a stale copy is shown as such). A row
with no source is not shown. Opens for `surveys_admin`, and for the security owner
(`surveys_security`) with the anonymity rules alone. Nothing here touches answers or reports (no key share)."""
import time
from importlib import metadata
from zoneinfo import ZoneInfo

import psycopg
from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from veilback.core import rule_switches
from veilback.web.screens import report_problem
from veilback.i18n import tr
from veilback.web.screens import score_settings
from veilback.web import cycle_access, repo_rules
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

ADMIN_SCOPE = "surveys_admin"
# Confirms an anonymity rule for real cycles (0325). Opens this page for the rules alone.
SECURITY_SCOPE = "surveys_security"
# How forms are sent is the system administrator's, not HR's: HR runs cycles with `surveys_admin`, so this needs the
# installation's other high right as well (the one that guards the scoring weights). Without it: not shown, refused.
SYSTEM_SCOPES = {ADMIN_SCOPE, "surveys_scores"}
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
                                                         'guest_code', 'follow_up')""").fetchone()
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


def send_mode(conn) -> dict:
    """The setting for new cycles and its last change."""
    last = conn.execute("SELECT changed_by, changed_at FROM send_mode_log ORDER BY id DESC LIMIT 1").fetchone()
    return {"together": conn.execute("SELECT forms_together AS together FROM send_mode").fetchone()["together"],
            "by": last and last["changed_by"], "at": last and last["changed_at"].astimezone(ZoneInfo("Europe/Kyiv"))}


def register(app, repo, get_conn, signed_in_email, test_mode, max_age_seconds=86400, mode="test",
             real_cycles=False):
    def show(request, conn, scopes):
        scopes = set(scopes)
        system, security = SYSTEM_SCOPES <= scopes, may_confirm(scopes)
        admin = ADMIN_SCOPE in scopes
        rules = {"items": repo_rules.switches(conn), "history": repo_rules.history(conn), "may_turn": system,
                 "may_confirm": security,
                 "compare": security and any(c["code"] == "comments_compare" and c["on"]
                                             for c in repo_rules.switches(conn))} if system or security else None
        return templates.TemplateResponse(request, "system.html", {
            "support_unset": admin and not report_problem.support_address(request.app),
            "sending": send_mode(conn) if system else None, "admin": admin, "rules": rules,
            "saved": request.query_params.get("saved"),
            "counts": cycle_counts(conn, cycle_access.reader(request)) if admin else None, "csrf": csrf_token(request),
            "health": health_rows(conn, repo, max_age_seconds) + [real_cycles_row(mode, real_cycles)] if admin else (),
            "test_mode": test_mode})

    def may_confirm(scopes) -> bool:
        return SECURITY_SCOPE in scopes and not {ADMIN_SCOPE, "surveys_hr"} & set(scopes)

    async def rule_form(request):
        form = await request.form()
        code = str(form.get("code") or "")
        if code not in rule_switches.BY_CODE:
            raise HTTPException(status_code=400, detail="bad request")
        return form, code

    async def change_rule(conn, work):
        try:
            changed = await run_in_threadpool(work)
        except psycopg.errors.InsufficientPrivilege:
            raise HTTPException(status_code=403, detail="not allowed") from None
        except psycopg.Error as e:
            if e.sqlstate != "SV325":  # not ready yet, or the rule changed since the page was opened
                raise
            raise HTTPException(status_code=409, detail="the rule has changed") from None
        return RedirectResponse(f"/app/system?saved={int(changed is not False)}#anonymity-rules", status_code=303)

    @app.post("/app/system/rules/switch")
    async def save_rule_switch(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if not SYSTEM_SCOPES <= set(repo.get_scopes(conn, email)):
            raise HTTPException(status_code=403, detail="not allowed")
        form, code = await rule_form(request)
        value = str(form.get("on") or "")
        if value not in ("0", "1"):
            raise HTTPException(status_code=400, detail="bad request")
        return await change_rule(conn, lambda: repo_rules.turn(conn, email, code, value == "1"))

    @app.post("/app/system/rules/confirm")
    async def save_rule_confirmation(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if not may_confirm(repo.get_scopes(conn, email)):  # «Діяти як…» refuses this address (screens/act_as)
            raise HTTPException(status_code=403, detail="not allowed")
        form, code = await rule_form(request)
        value, version = str(form.get("yes") or ""), str(form.get("version") or "")
        if value not in ("0", "1") or not version.isdigit() or len(version) > 6:
            raise HTTPException(status_code=400, detail="bad request")
        return await change_rule(conn, lambda: repo_rules.confirm(conn, email, code, int(version), value == "1"))

    score_settings.register(app, repo, get_conn, signed_in_email)

    @app.get("/app/system")
    def system_page(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        scopes = repo.get_scopes(conn, email)
        if not {ADMIN_SCOPE, SECURITY_SCOPE} & set(scopes):
            raise HTTPException(status_code=403, detail="not allowed")
        request.state.reader = email
        return show(request, conn, scopes)

    @app.post("/app/system/send-mode")
    async def save_send_mode(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if not SYSTEM_SCOPES <= set(repo.get_scopes(conn, email)):
            raise HTTPException(status_code=403, detail="not allowed")
        mode = str((await request.form()).get("mode") or "")
        if mode not in ("launch", "together"):
            raise HTTPException(status_code=400, detail="bad request")
        changed = await run_in_threadpool(
            lambda: conn.execute("SELECT send_mode_set(%s, %s) AS changed", (email, mode == "together")).fetchone()["changed"])
        return RedirectResponse(f"/app/system?saved={int(changed)}#send-mode", status_code=303)
