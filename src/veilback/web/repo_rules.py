"""The page and the launch side of the rule switches (migration 0325). A feature does not come here: it asks
`core.rule_switches.is_on`."""
from zoneinfo import ZoneInfo

from veilback.core.rule_switches import BY_CODE, SWITCHES
from veilback.i18n import tr

KYIV = ZoneInfo("Europe/Kyiv")
HR_HOLDERS = "Серед тримачів ключа може бути лише одна людина з HR. Оберіть іншу людину."


def _state(conn) -> dict:
    rows = conn.execute("SELECT code, version, built, is_on, rule_confirmation(code) IS NOT NULL AS confirmed "
                        "FROM rule_switch").fetchall()
    return {r["code"]: r for r in rows}


def switches(conn) -> list[dict]:
    """Every switch of the registry in its order, with its state and the last answer about its current text."""
    state = _state(conn)
    answers = {r["code"]: r for r in conn.execute(
        """SELECT DISTINCT ON (code) code, version, action, actor, at FROM rule_switch_log
            WHERE action IN ('confirm', 'refuse') ORDER BY code, id DESC""").fetchall()}
    out = []
    for s in SWITCHES:
        row, last = state[s.code], answers.get(s.code)
        refused = bool(last and last["action"] == "refuse" and row["is_on"] and last["version"] == row["version"])
        out.append({"code": s.code, "name": tr(s.name), "changes": tr(s.changes), "version": row["version"],
                    "built": row["built"], "on": row["is_on"], "confirmed": row["confirmed"], "refused": refused})
    return out


def history(conn, limit=30) -> list[dict]:
    return [{"name": tr(BY_CODE[r["code"]].name), "action": r["action"], "actor": r["actor"], "at": r["at"].astimezone(KYIV)}
            for r in conn.execute("SELECT code, action, actor, at FROM rule_switch_log ORDER BY id DESC LIMIT %s",
                                  (limit,)).fetchall() if r["code"] in BY_CODE]


def turn(conn, actor, code, on: bool) -> bool:
    return conn.execute("SELECT rule_switch_set(%s, %s, %s) AS changed", (actor, code, on)).fetchone()["changed"]


def confirm(conn, actor, code, version: int, yes: bool) -> None:
    conn.execute("SELECT rule_switch_confirm(%s, %s, %s, %s)", (actor, code, version, yes))


def summaries_on(conn, cycle_id) -> bool:
    """The summaries rule for this cycle (a draft: as it is now): what lets a real cycle collect comments."""
    return bool(conn.execute("SELECT rule_on(%s, 'comments_summary') AS yes", (cycle_id,)).fetchone()["yes"])


def switch_on(conn, code: str) -> bool:
    row = conn.execute("SELECT is_on FROM rule_switch WHERE code = %s", (code,)).fetchone()
    return bool(row and row["is_on"])


def starting_rules(conn) -> list[dict]:
    """What a cycle launched now would start with: the switches that are on."""
    return [s for s in switches(conn) if s["on"]]


def unconfirmed(conn) -> list[str]:
    """Names of the switches that are on and stop a real launch."""
    return [s["name"] for s in starting_rules(conn) if not s["confirmed"]]


def refusal(text: str, names: list[str]) -> str:
    """The refusal of a real launch in the reader's language, naming the rules that are not confirmed."""
    return f"{tr(text)} {tr('Не підтверджено: {names}.', names=', '.join(names))}"


def hr_holders(conn, holder_rows) -> int:
    emails = [h["email"].lower() for h in holder_rows]
    return conn.execute(
        """SELECT count(DISTINCT lower(d.work_email)) AS n FROM directory d
             JOIN directory_grant g ON g.person_key = d.person_key OR lower(g.email) = lower(d.work_email)
            WHERE g.scope = 'surveys_hr' AND lower(d.work_email) = ANY(%s)""", (emails,)).fetchone()["n"]
