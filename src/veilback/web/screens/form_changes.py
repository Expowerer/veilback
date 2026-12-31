"""PRT-20 / PRT-21, switch `form_changes` (migration 0328): take a colleague off a launched list or cancel a wrong form.
One person asks with a reason; the reviewee's manager, HR of the cycle or its additional approver (somebody else)
confirms. A confirmed cancel is
taken back the same way until the deadline. Every right is decided by the database; this screen and its SQL never read
whether a form was sent, so every answer is the same for every form."""
import uuid

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from veilback.core.rule_switches import is_on
from veilback.i18n import tr
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

PATH = "/app/form-changes"
REASONS = {"not_worked": "Не працювали разом", "wrong_person": "Обрано не ту людину",
           "wrong_role": "Неправильно вказано, ким людина є", "other": "Інше"}
DONE = {
    "asked": "Прохання надіслано. Його має підтвердити інша людина: керівник того, кого оцінюють, HR або додатковий погоджувач. Доти анкета працює як раніше.",
    "cancelled": "Прийнято. Якщо відповідь уже надіслано, вона лишиться і буде врахована. Якщо ні, анкета не відкриється, доки її не повернуть. Що з цих двох сталося, не показуємо нікому.",
    "declined": "Прохання знято. Анкета працює як раніше.",
    "back_asked": "Прохання повернути анкету надіслано. Його має підтвердити інша людина. Доти анкета лишається прибраною.",
    "restored": "Анкету повернуто. Якщо відповідь уже надіслано, вона враховується, як і раніше. Якщо ні, її знову можна заповнити до дедлайну. Людині прийде короткий лист.",
    "back_declined": "Прохання знято. Анкета лишається прибраною.",
}
REFUSED = {
    "status": "Цю анкету зараз не можна змінити: оновіть сторінку.",
    "deadline": "Дедлайн уже минув: нічого не змінюється.",
    "reason": "Оберіть причину. Примітка: не довше 200 символів.",
    "twice": "Про цю анкету вже є прохання, або її вже скасовано.",
    "own": "Підтвердити має інша людина, не та, що просила.",
    "changed": "Прохання змінилися, поки ви їх переглядали. Оновіть сторінку.",
    "note": "Напишіть, чому повертаєте анкету: не довше 200 символів.",
}


def rights(conn, cycle_id, me: str) -> dict:
    """{reviewee lower case: 'confirm' | 'ask'} for this reader; empty with the switch off or after the launch ended."""
    rows = conn.execute(
        "SELECT x.who, form_change_right(%(c)s, x.who, %(me)s) AS r FROM (SELECT DISTINCT lower(reviewee) AS who "
        "FROM participant WHERE cycle_id = %(c)s AND role = 'self') x", {"c": cycle_id, "me": me}).fetchall()
    return {r["who"]: r["r"] for r in rows if r["r"]}


def has_work(conn, cycle_id, me: str) -> bool:
    return conn is not None and bool(rights(conn, cycle_id, me))


def waiting_count(conn, cycle_id, me: str) -> int:
    """How many requests this reader can confirm now: asked by somebody else, not yet confirmed, before the deadline."""
    mine = [who for who, right in rights(conn, cycle_id, me).items() if right == "confirm"] if conn is not None else []
    if not mine:
        return 0
    return conn.execute(
        "SELECT count(*) AS n FROM cancelled_form f JOIN cycle c ON c.id = f.cycle_id WHERE f.cycle_id = %s "
        "AND (f.confirmed_at IS NULL OR f.back_requested_by IS NOT NULL) AND c.closes_at > clock_timestamp() "
        "AND lower(COALESCE(f.back_requested_by, f.requested_by)) <> %s "
        "AND lower(f.reviewee) = ANY(%s)", (cycle_id, me, mine)).fetchone()["n"]


def someone_else(conn, cycle_id, me: str, reviewees) -> set:
    """The reviewees whose change somebody other than this reader could confirm. The right itself is asked of the
    database; the candidates are the manager, the HR list and the additional approver of the cycle."""
    return {r["who"] for r in conn.execute(
        """SELECT DISTINCT t.who FROM unnest(%(who)s::text[]) t(who)
             JOIN LATERAL (
                  SELECT lower(p.reviewer) AS email FROM participant p
                   WHERE p.cycle_id = %(c)s AND p.role = 'manager' AND lower(p.reviewee) = t.who
                   UNION SELECT lower(c.late_approver) FROM cycle c WHERE c.id = %(c)s
                   UNION SELECT lower(d.work_email) FROM cycle_hr_viewer v JOIN directory d ON d.person_key = v.person_key
                          WHERE v.cycle_id = %(c)s) x ON x.email IS NOT NULL AND x.email <> %(me)s
            WHERE form_change_right(%(c)s, t.who, x.email) = 'confirm'""",
        {"who": list(reviewees), "c": cycle_id, "me": me}).fetchall()}


def forms(conn, cycle_id, reviewees) -> list:
    """The colleague and direct-report forms about these people, with a request or cancellation. Nothing about answers."""
    return conn.execute(
        """SELECT lower(p.reviewee) AS reviewee, lower(p.reviewer) AS reviewer, p.role,
                  COALESCE(e.display_name, p.reviewee) AS reviewee_name, COALESCE(d.display_name, p.reviewer) AS name,
                  f.reason, f.note, f.requested_by, f.confirmed_at IS NOT NULL AS cancelled,
                  COALESCE(a.display_name, f.requested_by) AS asked_name,
                  f.back_note, f.back_requested_by, COALESCE(b.display_name, f.back_requested_by) AS back_name
             FROM participant p
             LEFT JOIN directory d ON lower(d.work_email) = lower(p.reviewer)
             LEFT JOIN directory e ON lower(e.work_email) = lower(p.reviewee)
             LEFT JOIN cancelled_form f ON (f.cycle_id, f.reviewee, f.reviewer, f.role)
                                         = (p.cycle_id, p.reviewee, p.reviewer, p.role)
             LEFT JOIN directory a ON lower(a.work_email) = f.requested_by
             LEFT JOIN directory b ON lower(b.work_email) = f.back_requested_by
            WHERE p.cycle_id = %s AND p.approved AND p.role IN ('peer', 'report') AND lower(p.reviewee) = ANY(%s)
              AND NOT EXISTS (SELECT 1 FROM external_reviewer x WHERE x.cycle_id = p.cycle_id AND x.email = lower(p.reviewer))
            ORDER BY reviewee_name, reviewee, name""", (cycle_id, list(reviewees))).fetchall()


def group_sizes(conn, cycle_id) -> dict:
    """{(reviewee, role): forms in force} of the colleague and direct-report groups, outside reviewers included."""
    return {(r["reviewee"], r["role"]): r["n"] for r in conn.execute(
        "SELECT lower(reviewee) AS reviewee, role, count(*) AS n FROM participant WHERE cycle_id = %s AND approved "
        "AND role IN ('peer', 'report') AND NOT form_cancelled(cycle_id, reviewee, reviewer, role) GROUP BY 1, 2",
        (cycle_id,)).fetchall()}


def register(app, get_conn, signed_in_email) -> None:
    def page(request, conn, email, cycle_id, error=None, status_code=200, typed=None):
        me = email.lower()
        mine = rights(conn, cycle_id, me)
        if not mine:  # switch off, not running, or nothing of this reader: as if there were no such page
            raise HTTPException(status_code=404)
        cycle = conn.execute("SELECT id, name, closes_at, closes_at <= clock_timestamp() AS past FROM cycle WHERE id = %s",
                             (cycle_id,)).fetchone()
        groups, sizes, others = {}, group_sizes(conn, cycle_id), someone_else(conn, cycle_id, me, mine)
        for r in forms(conn, cycle_id, mine):
            g = groups.setdefault(r["reviewee"], {"reviewee": r["reviewee"], "name": r["reviewee_name"],
                                                  "confirm": mine[r["reviewee"]] == "confirm",
                                                  "other": r["reviewee"] in others, "rows": []})
            g["rows"].append(dict(r, own=r["requested_by"] == me, back_own=r["back_requested_by"] == me,
                                  size=sizes.get((r["reviewee"], r["role"]), 0),
                                  reason_text=tr(REASONS[r["reason"]]) if r["reason"] else ""))
        done = DONE.get(request.query_params.get("done"))
        return templates.TemplateResponse(request, "form_changes.html", {
            "csrf": csrf_token(request), "cycle": cycle, "groups": list(groups.values()), "small": is_on(conn, cycle_id, "small_groups"),
            "reasons": {k: tr(v) for k, v in REASONS.items()}, "done": done and tr(done), "error": error,
            "typed": typed or {}},
            status_code=status_code)

    def parse(value) -> uuid.UUID:
        try:
            return uuid.UUID(value or "")
        except ValueError:
            raise HTTPException(status_code=404) from None

    @app.get(PATH)
    def show(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        return page(request, conn, email, parse(request.query_params.get("cycle")))

    async def act(request, conn, email, sql, extra, done, refused=REFUSED):
        form = await request.form()
        cycle_id = parse(form.get("cycle"))

        def write():
            with conn.transaction():
                return conn.execute(sql, (cycle_id, form.get("reviewee") or "", form.get("reviewer") or "", email,
                                          *extra(form))).fetchone()["code"]

        code = await run_in_threadpool(write)
        if code == "denied":
            raise HTTPException(status_code=403, detail="not allowed")
        if code != "ok":  # what was typed is shown again
            typed = {k: form.get(k) or "" for k in ("reviewee", "reviewer", "role", "reason", "note")}
            return await run_in_threadpool(page, request, conn, email, cycle_id,
                                           tr(refused.get(code, refused["status"])), 409, typed)
        return RedirectResponse(f"{PATH}?cycle={cycle_id}&done={done(form)}", status_code=303)

    @app.post(PATH + "/ask")
    async def ask(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        return await act(request, conn, email, "SELECT ask_form_cancel(%s, %s, %s, %s, %s, %s, %s) AS code",
                         lambda f: (f.get("reason") or "", f.get("note") or "", f.get("role") or ""), lambda f: "asked")

    @app.post(PATH + "/decide")
    async def decide(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        return await act(request, conn, email, "SELECT decide_form_cancel(%s, %s, %s, %s, %s, %s) AS code",
                         lambda f: (f.get("yes") == "1", f.get("role") or ""),
                         lambda f: "cancelled" if f.get("yes") == "1" else "declined")

    @app.post(PATH + "/undo/ask")
    async def undo_ask(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        return await act(request, conn, email, "SELECT ask_form_restore(%s, %s, %s, %s, %s, %s) AS code",
                         lambda f: (f.get("note") or "", f.get("role") or ""), lambda f: "back_asked",
                         {**REFUSED, "reason": REFUSED["note"], "twice": REFUSED["changed"]})

    @app.post(PATH + "/undo/decide")
    async def undo_decide(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        return await act(request, conn, email, "SELECT decide_form_restore(%s, %s, %s, %s, %s, %s) AS code",
                         lambda f: (f.get("yes") == "1", f.get("role") or ""),
                         lambda f: "restored" if f.get("yes") == "1" else "back_declined")
