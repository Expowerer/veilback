"""The web side of the comment summaries (core/comment_summary.py): which form fields a cycle has, who reads a summary
and what the launch says. Runs as `surveys_web`. The summaries themselves are made by the aggregate job and stored in the
report payload; nothing here can change them.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Mapping, Sequence

from veilback.core import comment_summary as cs
from veilback.core.blind_ballot import key_role
from veilback.i18n import tr

NONE_LINE = "Узагальнення коментарів немає."  # one line for every reason: too few authors, a refusal, a failure, AI off


def fields_apply(cycle: Mapping[str, Any]) -> bool:
    """The form follows the summary rules: a launched cycle that has them, or a draft that gets them at its launch."""
    return bool(cycle.get("free_text")) and (bool(cycle.get("owner_rules")) or cycle.get("status") == "draft")


def _fields(questions: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    return cs.collected((q.get("question_id"), q.get("competency"), q.get("scored") is not False) for q in questions)


def form_questions(cycle: Mapping[str, Any], role: str, questions: Sequence[Mapping[str, Any]]):
    """(the questions of one role's form, True when the summary rules apply to it). With them a text field stands under
    every question whose text is read: peers and direct reports, a competency with a scale question, the AI switched on.
    Nothing else is collected: no field, and an open question without one is left out."""
    if not fields_apply(cycle):
        return list(questions), False
    # with the summaries rule (0333) a manager writes too: shown signed, as written
    writes = key_role(role) in cs.SOURCE_ROLES or bool(cycle.get("comments_rule")) and role in ("manager", "manager2")
    read = _fields(questions) if writes and cycle.get("ai_paraphrase") else {}
    out = [{**q, "has_comment": q.get("question_id") in read} for q in questions]
    return [q for q in out if q["has_comment"] or q.get("scored") is not False], True


def shown_roles(cycle: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]) -> dict[int, list[str]]:
    """Row number of an open question -> the asked roles whose form shows it (`form_questions`, the one rule). With the
    comments off a form has no field for it at all."""
    out: dict[int, list[str]] = {i: [] for i, r in enumerate(rows) if r.get("scored") is False}
    if not out or not cycle.get("free_text"):
        return out
    for role in dict.fromkeys(role for r in rows for role in r.get("roles", ())):
        mine = [{"question_id": i, "competency": r.get("competency"), "scored": r.get("scored")}
                for i, r in enumerate(rows) if role in r.get("roles", ())]
        for q in form_questions(cycle, role, mine)[0]:
            if q["question_id"] in out:
                out[q["question_id"]].append(role)
    return out


def dropped(cycle: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]) -> dict[int, str]:
    """Row number -> the warning at an open question whose text some (or every) asked role never writes. `rows` = the
    editor's questions with their `roles`."""
    out: dict[int, str] = {}
    seen = shown_roles(cycle, rows)
    open_rows = list(seen)
    if not open_rows:
        return out
    if not cycle.get("free_text"):
        return {i: tr("Це відкрите питання не збиратиме відповідей: вільний текст вимкнено.") for i in open_rows}
    if not fields_apply(cycle):
        return out
    named = {"peer": tr("колеги"), "report": tr("підлеглі")}
    for i in open_rows:
        asked = rows[i].get("roles", ())
        heard = [role for role in named if role in seen[i]]
        if not cycle.get("ai_paraphrase"):
            why = tr("узагальнення ШІ вимкнено, тому тексти не збираються")
        elif not any(role in cs.SOURCE_ROLES for role in asked):
            why = tr("тексти пишуть лише колеги й підлеглі")
        elif not heard:
            why = tr("немає компетенції, у якій для тієї самої ролі є питання з оцінкою")
        else:
            if len(heard) < len(asked):
                out[i] = tr("Це відкрите питання побачать не всі, кого позначено: лише {who}.",
                            who=", ".join(named[role] for role in heard))
            continue
        out[i] = tr("Це відкрите питання не потрапить у жодну форму: {why}.", why=why)
    return out


def settings(conn, cycle_id) -> dict | None:
    if conn is None:
        return None
    return conn.execute("SELECT owner_rules, free_text, ai_paraphrase, summaries_for_hr, status, kind, originals_until, "
                        "rule_on(id, 'comments_summary') AS comments_rule FROM cycle WHERE id = %s", (cycle_id,)).fetchone()


def may_read(cycle: Mapping[str, Any], *, own: bool, recipient: bool, is_hr: bool) -> bool:
    """The person and the recipients always read the same text. HR only when the cycle said so before its launch."""
    return own or recipient or (is_hr and cycle.get("summaries_for_hr") is True)


def report_view(payload: Any, questions: Sequence[Mapping[str, Any]]) -> dict[str, dict]:
    """competency key -> what stands beside its scores, for every competency whose comments are collected: the summary,
    or the one neutral line. `questions` = the rows of the cycle's form."""
    stored = payload.get("summaries") if isinstance(payload, dict) else None
    stored = stored if isinstance(stored, dict) else {}
    out = {}
    for where in set(_fields(questions).values()):
        got = stored.get(where) if isinstance(stored.get(where), dict) else {}
        text = got.get("text") if isinstance(got.get("text"), str) else ""
        out[where] = {"text": text or None, "src": got.get("src"), "none": tr(NONE_LINE)}
    signed = payload.get("signed_comments") if isinstance(payload, dict) else None
    for where, roles in (signed if isinstance(signed, dict) else {}).items():
        if where in out:
            out[where]["signed"] = [{"second": role == "manager2", "text": roles[role]}
                                    for role in ("manager", "manager2") if roles.get(role)]
    return out


def for_report(conn, cycle: Mapping[str, Any], report: Mapping[str, Any], questions, *, own: bool, recipient: bool,
               is_hr: bool) -> dict[str, dict]:
    """{} = this reader sees no summary block at all."""
    if not may_read(cycle, own=own, recipient=recipient, is_hr=is_hr):
        return {}
    return report_view(report.get("payload"), questions)


def save_draft(conn, cycle_id, summaries_for_hr: bool, originals: str | None = None) -> None:
    """`originals` = the date box of the pilot comparison: None = the page had none (stored value stays)."""
    if conn is not None:
        conn.execute("UPDATE cycle SET summaries_for_hr = %s WHERE id = %s AND status = 'draft'",
                 (bool(summaries_for_hr), cycle_id))
        if originals is not None:
            conn.execute("UPDATE cycle SET originals_until = %s WHERE id = %s AND status = 'draft'",
                         (parse_date(originals), cycle_id))


ORIGINALS_DATE = "Дата видалення оригіналів: після дедлайну, не пізніше ніж за рік."
ORIGINALS_NEEDS = ("Оригінали зберігаються лише разом із підсумком ШІ: увімкніть коментарі та «ШІ переписує "
                   "коментарі» або приберіть дату.")


def parse_date(text: str | None) -> date | None:
    try:
        return date.fromisoformat((text or "").strip())
    except ValueError:
        return None


def originals_problem(text: str | None, free_text: bool, ai: bool, closes=None, today: date | None = None) -> str | None:
    """Why the date of the pilot comparison cannot be stored; None = fine (also: none given)."""
    if not (text or "").strip():
        return None
    if not (free_text and ai):
        return ORIGINALS_NEEDS
    until, today = parse_date(text), today or date.today()
    if until is None or not today < until <= today + timedelta(days=366) or (closes and until <= closes.date()):
        return ORIGINALS_DATE
    return None


def launch_problem(conn, cycle_id) -> str | None:
    """The same for a draft about to be launched; the database checks it again (0333)."""
    row = conn.execute(
        """SELECT originals_until, free_text, ai_paraphrase, closes_at, rule_on(id, 'comments_compare') AS compare,
                  rule_on(id, 'comments_summary') AS summary FROM cycle WHERE id = %s""", (cycle_id,)).fetchone()
    if not row or not (row["originals_until"] and row["compare"] and row["summary"]):
        return None
    return originals_problem(row["originals_until"].isoformat(), row["free_text"], row["ai_paraphrase"], row["closes_at"])


NO_KEY = ("Цикл збирає коментарі, а для сервісу ШІ не задано ключ: узагальнити їх буде нічим, і звіти не відкриються. Попросіть "
          "того, хто обслуговує сервер, задати ключ, або вимкніть «Вільний текст (коментарі)» в налаштуваннях циклу.")


def key_missing(conn, cycle: Mapping[str, Any]) -> bool:
    """This draft needs summaries, and the process that opens the reports said in the last minutes that it has no AI key
    (0242). No word from it, or an old one, does not stop the launch: the opening checks again."""
    if conn is None or not (cycle.get("free_text") and cycle.get("ai_paraphrase")):
        return False
    if conn.execute("SELECT 1 FROM ai_service_status WHERE NOT ready AND last_seen > now() - interval '10 minutes'").fetchone() is None:
        return False
    return bool(_fields(conn.execute("SELECT question_id, competency, scored FROM cycle_question WHERE cycle_id = %s",
                                     (cycle["id"],)).fetchall()))


def launch_note(conn, cycle: Mapping[str, Any]) -> dict | None:
    """What the launch page says about a draft with free text; None = nothing to say."""
    if cycle.get("status") != "draft" or cycle.get("kind", "360") != "360" or conn is None:
        return None
    row = settings(conn, cycle["id"])
    if not row or not row["free_text"]:
        return None
    questions = conn.execute("SELECT question_id, competency, scored, title, text FROM cycle_question "
                             "WHERE cycle_id = %s ORDER BY position", (cycle["id"],)).fetchall()
    read = _fields(questions)
    return {"ai": row["ai_paraphrase"], "for_hr": row["summaries_for_hr"],
            "signed": row.get("comments_rule"),
            "kept_until": row.get("originals_until") if row.get("comments_rule") and conn.execute(
                "SELECT rule_on(%s, 'comments_compare') AS yes", (cycle["id"],)).fetchone()["yes"] else None,
            "left_out": [q["title"] or q["text"] for q in questions if q["question_id"] not in read]}
