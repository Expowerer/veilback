"""A person's own assistant reads the scores that person sees: MCP over HTTP (JSON-RPC), read-only. Registered only
with SURVEYS_ASSISTANT=1; without it no route here exists. Rules: docs/assistant.md.

Nothing is decided here a second time. A report is what the report page's own endpoint handed to its template, the
heat map and the summary are what the heat map screen's endpoint handed to its template, the lists are the report
list's query; the endpoints are called with an empty session. From that context only the figures are copied out,
field by field (an allow list): no comment, theme, open answer, reason or count of them has a path to the answer.
The bearer secret is the only credential: no cookie grants anything here, and no other route loses its CSRF check."""
import json
import logging
import secrets
import threading
import time
import uuid
from collections import deque

from fastapi import Depends, Form, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse, Response

from veilback import i18n
from veilback.i18n import tr
from veilback.web import dev_gate, repo_assistant, repo_report, repo_viewlog
from veilback.web.screens.heatmap import HEAT_SCOPES
from veilback.web.screens.report import GROUP_TITLES, HR_SCOPE, MANAGERS
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

PATH = "/app/assistant"
MAX_BODY = 16 * 1024
RATE_CALLS, RATE_SECONDS = 60, 60
DEFAULT_DAYS = 30
SECRET_PREFIX = "svy_"
PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
NOT_AVAILABLE = "Недоступно: таких даних немає або вони вам не відкриті."
log = logging.getLogger("surveys.assistant")

_CYCLE = {"cycle": {"type": "string", "description": "cycle_id from a list tool"}}
_PERSON = {"person": {"type": "string", "description": "person from a list tool"}}
TOOLS = (  # name, description, arguments
    ("my_reports", "Published 360 reports about you. Scores only.", {}),
    ("my_report", "Your own scores in one cycle.", _CYCLE),
    ("team_reports", "Published reports of your direct reports.", {}),
    ("team_report", "Scores of one of your direct reports in one cycle.", {**_CYCLE, **_PERSON}),
    ("cycle_reports", "All published reports of a cycle (HR reports right).", _CYCLE),
    ("report", "Scores of any person in one cycle (HR reports right).", {**_CYCLE, **_PERSON}),
    ("heatmap", "Department heat map of a released cycle (HR or executive right).", _CYCLE),
    ("cycle_summary", "One-page summary of a released cycle (HR or executive right).", _CYCLE),
)


def tool_list() -> list:
    return [{"name": name, "description": text, "annotations": {"readOnlyHint": True},
             "inputSchema": {"type": "object", "properties": args, "required": list(args), "additionalProperties": False}}
            for name, text, args in TOOLS]


class NotAvailable(Exception):
    """One answer for «no such thing», «not yours», «not published» and «switched off for the cycle»."""


def day(value) -> str | None:
    return value.strftime("%d.%m.%Y") if value else None


def cell(c) -> dict:
    """One published cell in the words of the report page (report_page.html `score`)."""
    if c.get("shown") is True:
        out = {"status": "shown", "value": c["text"]}
        if c.get("band"):
            out["band"] = c["band"]
        if c.get("level"):
            out["level"] = c["level"]
        return out
    if c.get("asked") is False:
        return {"status": "not_asked", "text": "—"}
    if c.get("short"):
        return {"status": "not_enough", "text": tr("Недостатньо даних")}
    if c.get("none"):
        return {"status": "none", "text": tr("немає")}
    if c.get("silent"):
        return {"status": "no_answer", "text": tr("немає відповіді")}
    return {"status": "hidden", "text": tr("приховано")}


def figures(row, view) -> dict:
    out = {"average": cell(row["average"]), "groups": {g: cell(row["cells"][g]) for g in view["group_titles"]},
           "difference": row["diff"] if view["has_diff"] else None}  # no such column on the page otherwise
    if view["team"]:
        out["team_average"] = ({"status": "shown", "value": row["team"]["text"]} if row["team"]["shown"]
                               else {"status": "hidden", "text": tr("замало людей")})
    return out


def report_data(ctx) -> dict:
    """The figures of one report, from the report page's template context."""
    report, view, cal = ctx["report"], ctx["view"], ctx["cal"]
    groups = []
    for key in view["group_titles"]:
        n = view["group_n"][key]
        # the role alone: with two managers the page's header also names each of them, a reviewer name
        group = {"key": key, "title": tr(GROUP_TITLES[key])}
        if n is not None and key != "self":  # the page's column header chip
            group["n"] = n
            if key in MANAGERS and n == 1:
                group["anonymous"] = False
        groups.append(group)
    out = {"person": {"name": report["reviewee_name"], "person": report["reviewee"]},
           "published": day(report["released_at"]), "updated": day(report.get("corrected_at")),
           "left_company": bool(report.get("reviewee_left")), "groups": groups,
           "sections": [{"competency": s["name"],
                         "competency_figures": figures(s["head"], view) if s["name"] else None,
                         "questions": [{"n": r["n"], "question": r["text"], **figures(r, view)} for r in s["rows"]]}
                        for s in view["sections"] if s["rows"]],
           "total": figures(view["total"], view),
           "after_calibration": cal["text"] if cal else None}
    if view.get("scoring"):
        out["weights"] = dict(view["scoring"]["weights"])
    if view.get("median"):
        out["department_median"] = view["median"]
    if notes := [n for n in (ctx.get("no_anonymity"), ctx.get("acted_note")) if n]:
        out["warning"] = " ".join(notes)
    return out


def heat_data(ctx) -> dict:
    """The heat map as the screen shows it, from its template context."""
    blank = {"status": "hidden", "text": tr("замало даних")}
    return {"columns": list(ctx["heat_head"]),
            "departments": [{"department": t["team"], "reports": t["n"], "hidden": t["hidden"],
                             "values": [{"status": "shown", "value": c["text"]} if c else blank for c in t["cells"]]}
                            for t in ctx["heat"]]}


def summary_data(ctx) -> dict:
    """The summary tab: its two ranked lists (title and figure) and its table of differences."""
    digest = ctx["summary"]

    def gap(x):
        out = {"title": x["title"], "gap": x["gap"]}
        if x["gap"] == 0:  # the page says «однаково» and names no department
            return {**out, "mean": x["high"][1]}
        return {**out, "lowest": {"department": x["low"][0], "mean": x["low"][1]},
                "highest": {"department": x["high"][0], "mean": x["high"][1]}}

    return {"departments_shown": digest["teams"], "departments_hidden": digest["hidden_teams"],
            "reports": digest["reports"],
            **{key: [{"title": x["title"], "mean": x["mean"]} for x in digest[key]] for key in ("strong", "weak")},
            # nothing to rank (all shown figures equal): the page has one plain list, so has this answer
            **({"competencies": [{"title": x["title"], "mean": x["mean"]} for x in digest["plain"]]}
               if digest["plain"] else {}),
            "gaps": [gap(x) for x in digest["gaps"]]}


class Limiter:
    """Calls per connection in this process, a sliding minute."""

    def __init__(self, calls=RATE_CALLS, seconds=RATE_SECONDS):
        self.calls, self.seconds = calls, seconds
        self._seen, self._lock = {}, threading.Lock()

    def allow(self, key) -> bool:
        with self._lock:
            now = time.monotonic()
            q = self._seen.setdefault(key, deque())
            while q and now - q[0] >= self.seconds:
                q.popleft()
            if len(q) >= self.calls:
                return False
            q.append(now)
            return True


def account_context(request: Request, conn, email) -> dict:
    """The account page's section; None = no section (setting off, or viewing as someone else)."""
    if not getattr(request.app.state, "assistant", False) or request.session.get("view_as") \
            or getattr(request.state, "act_as", None):
        return {"assistant": None}
    return {"assistant": {"connections": repo_assistant.list_active(conn, email), "max": repo_assistant.MAX_ACTIVE,
                          "days": DEFAULT_DAYS, "max_days": repo_assistant.MAX_DAYS}}


def register(app, settings, repo, get_conn, signed_in_email, connect):
    """Call AFTER the report and heat map screens: their endpoints are looked up here."""
    def endpoint(path):
        return next(r.endpoint for r in app.routes if getattr(r, "path", None) == path and "GET" in r.methods)

    report_page = endpoint("/app/reports/{cycle_id}/{reviewee}")
    heatmap_page = endpoint("/app/heatmap")
    limiter = Limiter()

    # -- the account page -------------------------------------------------------------------------------------------
    @app.post("/app/account/assistant")
    def manage(request: Request, action: str = Form(""), name: str = Form(""), days: str = Form(""),
               connection: str = Form(""), email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if request.session.get("view_as"):
            raise HTTPException(status_code=403, detail="not allowed")
        if action == "revoke":
            try:
                repo_assistant.revoke(conn, email, uuid.UUID(connection))
            except ValueError:
                raise HTTPException(status_code=400, detail="bad request") from None
            return RedirectResponse("/app/account", status_code=303)
        name = name.strip()
        number = int(days) if days.isdigit() and len(days) < 4 else 0
        key = repo_assistant.person_key(conn, email)
        if action != "create" or not 0 < len(name) <= 100 or "\x00" in name \
                or not 0 < number <= repo_assistant.MAX_DAYS or not key:
            raise HTTPException(status_code=400, detail="bad request")
        tenant, _, account = str(request.session.get("account") or "").partition(":")
        secret = SECRET_PREFIX + secrets.token_urlsafe(32)
        if not repo_assistant.create(conn, key, tenant or None, account or None, name, secret, number):
            raise HTTPException(status_code=409, detail="too many active connections")
        return templates.TemplateResponse(request, "assistant_secret.html", {
            "csrf": csrf_token(request), "secret": secret, "address": settings.base_url + PATH, "days": number})

    # -- the protocol -----------------------------------------------------------------------------------------------
    def person_of(conn, row):
        """(email, own_only) exactly as a session of this person would get it now, or None."""
        if row["account_id"]:
            email = repo.identity_email(conn, row["tenant_id"], row["account_id"])
            if email and repo_assistant.person_key(conn, email) != row["person_key"]:
                return None
        else:
            email = repo_assistant.email_of(conn, row["person_key"])
        if not email or repo.get_person(conn, email) is None or dev_gate.denied_message(settings, repo, conn, email):
            return None
        stale = bool(repo.get_scopes(conn, email)) and dev_gate.stale_message(settings, repo, conn) is not None
        return email, stale

    def screen(request, email, scopes, own_only, path):
        """The request a screen endpoint gets: this person, no cookie, no session."""
        page = Request({**request.scope, "method": "GET", "path": path, "raw_path": path.encode(),
                        "query_string": b"", "headers": [], "session": {}, "state": {}})
        page.state.scopes = scopes
        page.state.own_report_only = own_only
        page.state.view_via = repo_viewlog.ASSISTANT  # the opening is logged under this screen, before any data
        page.state.no_comparison = True  # one cycle per call: the earlier cycle's figures are not read
        return page

    def listed(row, person: bool) -> dict:
        out = {"cycle_id": str(row["cycle_id"]), "cycle": row["cycle_name"], "published": day(row["released_at"])}
        if person:
            out.update(person=row["reviewee"], name=row["reviewee_name"], left_company=bool(row["reviewee_left"]))
        return out

    def run_tool(request, conn, email, own_only, tool, args) -> dict:
        scopes = set() if own_only else repo.get_scopes(conn, email)
        scores = tr("Лише оцінки, без коментарів.")

        def cycle_of():
            try:
                found = repo_assistant.open_cycle(conn, uuid.UUID(args["cycle"]))
            except ValueError:
                raise NotAvailable from None
            if found is None:
                raise NotAvailable
            return found

        def about(cycle_name, published):
            return tr("Лише оцінки, без коментарів. Цикл «{cycle}», опубліковано {date}.",
                      cycle=cycle_name, date=day(published))

        def visible(is_hr):
            open_ids = repo_assistant.open_cycle_ids(conn)
            return [r for r in repo_report.list_visible(conn, email, is_hr)
                    if r["cycle_id"] in open_ids and r["released_at"] is not None]  # 0120: not before the person has it

        def one_report(cycle, person):
            if not repo_report.is_opened(conn, cycle["id"], person):  # 0120: the screen may already show it to a manager or HR
                raise NotAvailable
            try:
                page = report_page(cycle_id=cycle["id"], reviewee=person, email=email, conn=conn, request=screen(
                    request, email, repo.get_scopes(conn, email), own_only, f"/app/reports/{cycle['id']}/x"))
            except HTTPException:
                raise NotAvailable from None
            data = report_data(page.context)
            return {"notice": about(cycle["name"], page.context["report"]["released_at"]),
                    "cycle": {"cycle_id": str(cycle["id"]), "name": cycle["name"]}, **data}

        if tool in ("my_reports", "team_reports"):
            if tool == "my_reports":
                rows = [listed(r, False) for r in visible(False)
                        if repo_report.is_reviewee(conn, email, r["cycle_id"], r["reviewee"])]
            else:  # stale rights: a session lists only the own report then
                new = repo_assistant.new_rules_ids(conn)  # 0190: nothing about other people
                rows = [] if own_only else [listed(r, True) for r in visible(False) if r["cycle_id"] not in new
                                            and repo_report.is_manager_of(conn, email, r["cycle_id"], r["reviewee"])]
            return {"notice": scores, "reports": rows}
        if tool == "my_report":
            cycle = cycle_of()
            mine = [r for r in repo_report.list_visible(conn, email, False) if r["cycle_id"] == cycle["id"]
                    and repo_report.is_reviewee(conn, email, cycle["id"], r["reviewee"])]
            if not mine:
                raise NotAvailable
            return one_report(cycle, mine[0]["reviewee"])

        def others_cycle():
            """A tool about other people: not available in a cycle of the new rules, whatever the right."""
            found = cycle_of()
            if found["id"] in repo_assistant.new_rules_ids(conn):
                raise NotAvailable
            return found

        if tool == "team_report":
            cycle = others_cycle()
            # the manager's right first: a stranger and a person who does not exist cost the same one query
            if own_only or not repo_report.is_manager_of(conn, email, cycle["id"], args["person"]):
                raise NotAvailable
            return one_report(cycle, args["person"])
        if tool == "report":
            cycle = others_cycle()
            if HR_SCOPE not in scopes:
                raise NotAvailable
            return one_report(cycle, args["person"])
        if tool == "cycle_reports":
            cycle = others_cycle()
            if HR_SCOPE not in scopes:
                raise NotAvailable
            return {"notice": about(cycle["name"], cycle["published"]),
                    "reports": [listed(r, True) for r in visible(True) if r["cycle_id"] == cycle["id"]]}
        cycle = others_cycle()  # heatmap, cycle_summary
        if not scopes & HEAT_SCOPES:
            raise NotAvailable
        ctx = heatmap_page(tab="sum" if tool == "cycle_summary" else "hm", cycle=cycle["id"], email=email, conn=conn,
                           request=screen(request, email, scopes, own_only, "/app/heatmap")).context
        if ctx["cycle_id"] != cycle["id"]:  # the screen has no released reports for it (or shows its demo)
            raise NotAvailable
        return {"notice": about(cycle["name"], cycle["published"]),
                "cycle": {"cycle_id": str(cycle["id"]), "name": cycle["name"]},
                **(summary_data(ctx) if tool == "cycle_summary" else heat_data(ctx))}

    def reply(msg_id, result=None, error=None):
        body = {"jsonrpc": "2.0", "id": msg_id}
        body.update({"error": {"code": error[0], "message": error[1]}} if error else {"result": result})
        return JSONResponse(body)

    def tool_result(data, failed=False):
        out = {"content": [{"type": "text", "text": data if failed else json.dumps(data, ensure_ascii=False)}],
               "isError": failed}
        if not failed:
            out["structuredContent"] = data
        return out

    def handle(request, secret, raw):
        with connect() as conn:
            row = repo_assistant.use(conn, secret) if secret else None
            who = person_of(conn, row) if row else None
            if who is None:
                return Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})
            if not limiter.allow(row["id"]):
                return Response(status_code=429, headers={"Retry-After": str(RATE_SECONDS)})
            try:
                msg = json.loads(raw)
            except (ValueError, RecursionError):
                return reply(None, error=(-32700, "parse error"))
            if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
                return reply(None, error=(-32600, "invalid request"))
            if "id" not in msg:  # a notification: nothing to answer
                return Response(status_code=202)
            msg_id, method = msg["id"], msg["method"]
            if not isinstance(msg_id, (str, int)):
                return reply(None, error=(-32600, "invalid request"))
            params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
            if method == "initialize":
                asked = params.get("protocolVersion")
                return reply(msg_id, {"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
                                      "capabilities": {"tools": {}},
                                      "serverInfo": {"name": "surveys", "version": "1"},
                                      "instructions": "Read-only. 360 review scores the signed-in person may see. "
                                                      "No comments."})
            if method == "ping":
                return reply(msg_id, {})
            if method == "tools/list":
                return reply(msg_id, {"tools": tool_list()})
            if method != "tools/call":
                return reply(msg_id, error=(-32601, "method not found"))
            tool, args = params.get("name"), params.get("arguments", {})
            wanted = next((a for name, _, a in TOOLS if name == tool), None)
            if wanted is None or not isinstance(args, dict) or set(args) != set(wanted) \
                    or not all(isinstance(v, str) and 0 < len(v) <= 320 and "\x00" not in v for v in args.values()):
                return reply(msg_id, error=(-32602, "invalid params"))
            email, own_only = who
            token = i18n.use(repo_assistant.language(conn, row["person_key"]))
            try:
                return reply(msg_id, tool_result(run_tool(request, conn, email, own_only, tool, args)))
            except NotAvailable:
                return reply(msg_id, tool_result(tr(NOT_AVAILABLE), failed=True))
            except Exception as exc:  # no traceback: it could quote figures; a failed log row ends here too
                log.error("assistant tool %s failed: %s", tool, type(exc).__name__)
                return reply(msg_id, tool_result(tr("Дані зараз недоступні. Спробуйте пізніше."), failed=True))
            finally:
                i18n.reset(token)

    @app.post(PATH)
    async def assistant(request: Request):
        raw = b""
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > MAX_BODY:
                return Response(status_code=413)
        scheme, _, secret = request.headers.get("authorization", "").partition(" ")
        secret = secret.strip() if scheme.lower() == "bearer" else ""
        if len(secret) > 200:
            secret = ""
        return await run_in_threadpool(handle, request, secret, raw)
