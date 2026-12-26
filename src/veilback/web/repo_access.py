"""SQL of «Хто бачить звіти» (cycles with the rules of 0190-0192). Runs as `surveys_web`; every write is for a draft, and
the database refuses it after the launch. People are kept by person key."""
from veilback.web.holders import system_people
from veilback.web.repo_cycles import _audit, _is_draft

_REVIEWED = """SELECT p.reviewee_l AS reviewee, COALESCE(d.display_name, p.reviewee_l) AS name, d.person_key,
                      p.manager, p.second
                 FROM (SELECT lower(reviewee) AS reviewee_l,
                              bool_or(role = 'manager' AND lower(reviewer) <> lower(reviewee)) AS manager,
                              bool_or(role = 'manager2') AS second
                         FROM participant WHERE cycle_id = %s GROUP BY lower(reviewee)) p
                 LEFT JOIN LATERAL (SELECT display_name, person_key FROM directory
                                     WHERE lower(work_email) = p.reviewee_l ORDER BY work_email LIMIT 1) d ON true
                ORDER BY name, reviewee"""


def hr_people(conn, cycle_id) -> list[dict]:
    """Everybody who holds the HR right today or is on the list of the cycle: {key, name, listed, holds}. Addresses of
    `SURVEYS_SYSTEM_PEOPLE` are not offered, so the list refuses them."""
    away = {r["k"] for r in conn.execute("SELECT person_key AS k FROM directory WHERE lower(work_email) = ANY(%s)",
                                         (sorted(system_people()),)).fetchall()}
    rows = conn.execute(
        """SELECT k.person_key AS key, COALESCE(min(d.display_name), k.person_key) AS name,
                  EXISTS (SELECT 1 FROM cycle_hr_viewer v WHERE v.cycle_id = %(c)s AND v.person_key = k.person_key) AS listed,
                  EXISTS (SELECT 1 FROM directory_grant g WHERE g.person_key = k.person_key AND g.scope = 'surveys_hr') AS holds
             FROM (SELECT person_key FROM directory_grant WHERE scope = 'surveys_hr' AND person_key IS NOT NULL
                   UNION SELECT person_key FROM cycle_hr_viewer WHERE cycle_id = %(c)s) k
             LEFT JOIN directory d ON d.person_key = k.person_key
            GROUP BY k.person_key ORDER BY 2, 1""", {"c": cycle_id}).fetchall()
    return [r for r in rows if r["key"] not in away]


def protected_keys(conn, cycle_id) -> set[str]:
    """Who is protected: the stored rows, and in a draft also those the launch will add."""
    return {r["k"] for r in conn.execute(
        """SELECT person_key AS k FROM cycle_protected_person WHERE cycle_id = %(c)s
           UNION SELECT v.person_key FROM cycle_hr_viewer v JOIN cycle c ON c.id = v.cycle_id
                  WHERE v.cycle_id = %(c)s AND c.status = 'draft'
           UNION SELECT g.person_key FROM directory_grant g JOIN cycle c ON c.id = %(c)s AND c.status = 'draft'
                  WHERE g.scope = 'surveys_hr' AND g.person_key IS NOT NULL""", {"c": cycle_id}).fetchall()}


def added_keys(conn, cycle_id) -> set[str]:
    """The people the administrator added to the protected ones."""
    return {r["person_key"] for r in conn.execute(
        "SELECT person_key FROM cycle_protected_person WHERE cycle_id = %s", (cycle_id,)).fetchall()}


def person_of(conn, email) -> str | None:
    """The person key of a signed-in address, or None (an administrator who is not in the directory)."""
    row = conn.execute("SELECT person_key FROM directory WHERE lower(work_email) = lower(%s) ORDER BY work_email LIMIT 1",
                       (email,)).fetchone()
    return row["person_key"] if row else None


def filled_by(conn, cycle_id) -> set[str]:
    """Who wrote on the access page of this cycle (person keys)."""
    return {r["k"] for r in conn.execute("SELECT access_filled_by(%s) AS k", (cycle_id,)).fetchall()}


def approval_cleared(conn, cycle_id) -> bool:
    """There was an approval, and a later change took it away (0217)."""
    return conn.execute(
        "SELECT 1 FROM cycle c WHERE c.id = %s AND c.status = 'draft' AND c.access_confirmed_at IS NULL AND EXISTS ("
        "SELECT 1 FROM cycle_audit a WHERE a.cycle_id = c.id AND a.detail LIKE 'approver of the access choice:%%')",
        (cycle_id,)).fetchone() is not None


def facts(conn, cycle_id) -> dict:
    """What the launch card shows and the approver's letter says (`access_facts`, 0193)."""
    return conn.execute("SELECT access_facts(%s) AS f", (cycle_id,)).fetchone()["f"]


def _journal(conn, cycle_id, actor, what, old, new):
    """The chosen keys, old and new, in as many rows as they need (one row holds 200 characters)."""
    text = f"{what}: {', '.join(old) or '-'} -> {', '.join(new) or '-'}"
    for at in range(0, len(text), 200):
        _audit(conn, cycle_id, actor, text[at:at + 200])


def directory(conn) -> list[dict]:
    return conn.execute(
        "SELECT person_key AS key, min(display_name) AS name FROM directory WHERE person_key IS NOT NULL "
        "GROUP BY person_key ORDER BY 2, 1").fetchall()


def recipients(conn, cycle_id) -> list[dict]:
    """One row per reviewed person: what was decided (draft) — {reviewee, name, key, manager, second (are they in the
    cycle), decided, first, other, named: [keys], protected}."""
    choice = {r["reviewee"]: r for r in conn.execute(
        "SELECT reviewee, open_first, open_second FROM manager_recipient_choice WHERE cycle_id = %s", (cycle_id,)).fetchall()}
    named: dict[str, list] = {}
    for r in conn.execute("SELECT reviewee, person_key FROM report_recipient_named WHERE cycle_id = %s ORDER BY person_key",
                          (cycle_id,)).fetchall():
        named.setdefault(r["reviewee"], []).append(r["person_key"])
    protected = protected_keys(conn, cycle_id)
    out = []
    for r in conn.execute(_REVIEWED, (cycle_id,)).fetchall():
        c = choice.get(r["reviewee"])
        out.append({"reviewee": r["reviewee"], "name": r["name"], "key": r["person_key"], "manager": r["manager"],
                    "second": r["second"], "decided": c is not None, "first": bool(c and c["open_first"]),
                    "other": bool(c and c["open_second"]), "named": named.get(r["reviewee"], []),
                    "protected": r["person_key"] in protected})
    return out


def _lock_draft(conn, cycle_id) -> bool:
    """Writes wait for a launch or see it: the cycle row is locked while it is a draft."""
    return _is_draft(conn, cycle_id)


def save_hr_list(conn, cycle_id, keys, approver, actor) -> str:
    """The list and who approved it (a person key of the directory, never the actor's own), in one step.
    'ok' | 'not_draft' | 'noright' (somebody without the HR right) | 'name' (no such approver, or the actor)."""
    keys = sorted(set(keys))
    with conn.transaction():
        if not _lock_draft(conn, cycle_id):
            return "not_draft"
        allowed = {p["key"] for p in hr_people(conn, cycle_id) if p["holds"]}
        if not set(keys) <= allowed:
            return "noright"
        name = {d["key"]: d["name"] for d in directory(conn)}.get(approver)
        if name is None or approver == person_of(conn, actor):
            return "name"
        old = [r["person_key"] for r in conn.execute(
            "SELECT person_key FROM cycle_hr_viewer WHERE cycle_id = %s ORDER BY person_key", (cycle_id,)).fetchall()]
        before = conn.execute("SELECT access_confirmed_person AS k FROM cycle WHERE id = %s", (cycle_id,)).fetchone()["k"]
        # a row that stays keeps who put it there
        conn.execute("DELETE FROM cycle_hr_viewer WHERE cycle_id = %s AND NOT person_key = ANY(%s)", (cycle_id, keys))
        # a change of the list clears the approval (0217): it is written anew below, in the same step
        for key in keys:
            if key not in old:
                conn.execute("INSERT INTO cycle_hr_viewer (cycle_id, person_key, added_by) VALUES (%s, %s, %s)",
                             (cycle_id, key, actor))
        conn.execute("UPDATE cycle SET access_confirmed_by = (SELECT display_name FROM directory WHERE person_key = %s "
                     "ORDER BY work_email LIMIT 1), access_confirmed_person = %s, access_confirmed_actor = %s, "
                     "access_confirmed_at = now() WHERE id = %s", (approver, approver, actor, cycle_id))
        _journal(conn, cycle_id, actor, "HR list of the reports", old, keys)
        _journal(conn, cycle_id, actor, "approver of the access choice", [before] if before else [], [approver])
    return "ok"


def set_protected(conn, cycle_id, key, on: bool, actor) -> str:
    """An addition to the protected people, or taking it back. 'ok' | 'not_draft' | 'bad'."""
    with conn.transaction():
        if not _lock_draft(conn, cycle_id):
            return "not_draft"
        old = sorted(added_keys(conn, cycle_id))
        if not on:
            conn.execute("DELETE FROM cycle_protected_person WHERE cycle_id = %s AND person_key = %s", (cycle_id, key))
        elif conn.execute("SELECT 1 FROM directory WHERE person_key = %s", (key,)).fetchone() is None:
            return "bad"
        else:
            conn.execute("INSERT INTO cycle_protected_person (cycle_id, person_key) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                         (cycle_id, key))
        _journal(conn, cycle_id, actor, "protected people added by hand", old, sorted(added_keys(conn, cycle_id)))
    return "ok"


def _store_choice(conn, cycle_id, reviewee, first, other):
    conn.execute(
        "INSERT INTO manager_recipient_choice (cycle_id, reviewee, open_first, open_second) VALUES (%s, %s, %s, %s) "
        "ON CONFLICT (cycle_id, reviewee) DO UPDATE SET open_first = EXCLUDED.open_first, open_second = EXCLUDED.open_second",
        (cycle_id, reviewee, first, other))


def managers_for_everybody(conn, cycle_id, actor) -> str:
    """The direct manager of every reviewed person who has one in the cycle; what else was chosen stays."""
    with conn.transaction():
        if not _lock_draft(conn, cycle_id):
            return "not_draft"
        for p in recipients(conn, cycle_id):
            if p["manager"]:
                _store_choice(conn, cycle_id, p["reviewee"], True, p["other"])
        _audit(conn, cycle_id, actor, "report recipients: the direct managers for everybody")
    return "ok"


def decide(conn, cycle_id, reviewee, first: bool, other: bool, named, nobody: bool, actor) -> str:
    """The recipients of one person. 'ok' | 'not_draft' | 'bad' (nothing or a contradiction chosen, an unknown person,
    a manager the cycle does not have) | 'protected' | 'self' (the actor names themself)."""
    named = sorted(set(named))
    with conn.transaction():
        if not _lock_draft(conn, cycle_id):
            return "not_draft"
        person = next((p for p in recipients(conn, cycle_id) if p["reviewee"] == reviewee), None)
        if person is None or nobody == bool(first or other or named):
            return "bad"
        if (first and not person["manager"]) or (other and not person["second"]):
            return "bad"
        if person["protected"] and (other or named):
            return "protected"
        known = {d["key"] for d in directory(conn)} - {person["key"]}
        if not set(named) <= known:
            return "bad"
        new = [key for key in named if key not in person["named"]]  # a row that stays keeps who put it there
        if person_of(conn, actor) in new:
            return "self"
        _store_choice(conn, cycle_id, reviewee, first, other)
        conn.execute("DELETE FROM report_recipient_named WHERE cycle_id = %s AND reviewee = %s AND NOT person_key = ANY(%s)",
                     (cycle_id, reviewee, named))
        for key in new:
            conn.execute("INSERT INTO report_recipient_named (cycle_id, reviewee, person_key, added_by) "
                         "VALUES (%s, %s, %s, %s)", (cycle_id, reviewee, key, actor))
        _journal(conn, cycle_id, actor, f"named recipients about {person['key'] or reviewee}", person["named"], named)
    return "ok"


def anybody_chosen(conn, cycle_id) -> bool:
    """Has anything been decided about who reads the reports of this draft."""
    return conn.execute(
        "SELECT EXISTS (SELECT 1 FROM manager_recipient_choice WHERE cycle_id = %(c)s) "
        "OR EXISTS (SELECT 1 FROM report_recipient_named WHERE cycle_id = %(c)s) "
        "OR EXISTS (SELECT 1 FROM cycle_hr_viewer WHERE cycle_id = %(c)s) AS yes", {"c": cycle_id}).fetchone()["yes"]


def confirmation(conn, cycle_id) -> dict:
    return conn.execute("SELECT access_confirmed_by AS by, access_confirmed_at AS at, access_confirmed_person AS person "
                        "FROM cycle WHERE id = %s", (cycle_id,)).fetchone()


def questions_without_competency(conn, cycle_id) -> list[str]:
    """Scored questions HR of the list will not see (their score would be a figure of one question)."""
    return [r["text"] for r in conn.execute(
        "SELECT text FROM cycle_question WHERE cycle_id = %s AND scored AND coalesce(competency, '') = '' ORDER BY position",
        (cycle_id,)).fetchall()]


def readers(conn, cycle_id, reviewee) -> dict:
    """For the answer form of a launched cycle: {manager, manager2 (bool), named (count), hr (bool)} for one person."""
    roles = [r["role"] for r in conn.execute(
        "SELECT role FROM report_recipient WHERE cycle_id = %s AND reviewee = lower(%s)", (cycle_id, reviewee)).fetchall()]
    # the same for every reviewed person of the cycle, so the form never tells who is protected
    hr = conn.execute("SELECT EXISTS (SELECT 1 FROM cycle_hr_viewer WHERE cycle_id = %s) AS yes",
                      (cycle_id,)).fetchone()["yes"]
    return {"manager": "manager" in roles, "manager2": "manager2" in roles, "named": roles.count("named"), "hr": hr}
