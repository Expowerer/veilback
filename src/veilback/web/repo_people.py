"""SQL of the «Учасники» screen: the directory choices and removing people from a DRAFT cycle. Runs as
`surveys_web`. Every delete carries its own draft condition, so nothing is removed after launch even if a caller skips
the status check (the trigger of 0015 lets the web role delete a pending colleague of a launched cycle: not here)."""
from veilback.web import repo_groups
from veilback.web.repo_cycles import _audit, _is_draft

_DRAFT = "EXISTS (SELECT 1 FROM cycle c WHERE c.id = p.cycle_id AND c.status = 'draft')"


def directory(conn):
    """The whole directory copy, for `core/people` (a few hundred rows)."""
    return conn.execute(
        "SELECT lower(work_email) AS email, display_name AS name, coalesce(department, '') AS department, "
        "lower(manager_email) AS manager, person_key AS key FROM directory ORDER BY display_name, work_email").fetchall()


groups = repo_groups.listing  # step «Учасники»: «Додати групу»


def recipient_choices(conn, cycle_id) -> dict:
    """reviewee (lower case) -> (the manager opens the report, the second manager does); absent = (True, False)."""
    return {r["reviewee"]: (r["open_first"], r["open_second"]) for r in conn.execute(
        "SELECT reviewee, open_first, open_second FROM manager_recipient_choice WHERE cycle_id = %s",
        (cycle_id,)).fetchall()}


def rows(conn, cycle_id):
    """Every participant row of the cycle with both names, for `core/people.build`."""
    return conn.execute(
        """SELECT p.reviewee, coalesce(e.display_name, p.reviewee) AS reviewee_name, p.reviewer,
                  coalesce(r.display_name, p.reviewer) AS reviewer_name, p.role, p.approved,
                  EXISTS (SELECT 1 FROM external_reviewer x
                           WHERE x.cycle_id = p.cycle_id AND x.email = lower(p.reviewer)) AS outside
             FROM participant p
             LEFT JOIN directory e ON e.work_email = p.reviewee
             LEFT JOIN directory r ON r.work_email = p.reviewer
            WHERE p.cycle_id = %s""", (cycle_id,)).fetchall()


def list_facts(conn, cycle_id) -> tuple[set, tuple]:
    """(the reviewed people whose list of colleagues is approved, the form types no question is asked for, so no such
    form goes out: 0195; empty while there are no questions)."""
    approved = {r["reviewee"].lower() for r in conn.execute(
        "SELECT reviewee FROM peer_list WHERE cycle_id = %s AND approved_by IS NOT NULL", (cycle_id,)).fetchall()}
    asked = {r["role"] for r in conn.execute(
        "SELECT DISTINCT unnest(roles) AS role FROM cycle_question WHERE cycle_id = %s", (cycle_id,)).fetchall()}
    return approved, tuple(r for r in ("self", "manager", "report", "peer") if asked and r not in asked)


def by_hand(conn, cycle_id) -> list[str]:
    """Names of the reviewers of the cycle whom an admin added by hand and the HR system does not have yet (0151): they
    cannot sign in, so they cannot answer."""
    return [r["name"] for r in conn.execute(
        "SELECT DISTINCT d.display_name AS name FROM manual_person h JOIN directory d ON d.person_key = h.person_key "
        "JOIN participant p ON lower(p.reviewer) = lower(d.work_email) WHERE p.cycle_id = %s AND h.joined_at IS NULL "
        "ORDER BY 1", (cycle_id,)).fetchall()]


def remove_people(conn, cycle_id, reviewees, actor):
    """Draft only: reviewed people and every row ABOUT them, in one step. Rows where they review somebody else stay.
    -> the number of people removed, or 'not_draft'."""
    with conn.transaction():
        if not _is_draft(conn, cycle_id):
            return "not_draft"
        gone = conn.execute(
            f"""DELETE FROM participant p WHERE p.cycle_id = %(cid)s AND lower(p.reviewee) = ANY(%(rv)s) AND {_DRAFT}
                  AND EXISTS (SELECT 1 FROM participant s WHERE s.cycle_id = p.cycle_id AND s.role = 'self'
                               AND lower(s.reviewee) = lower(p.reviewee))
             RETURNING p.role""", {"cid": cycle_id, "rv": [r.lower() for r in reviewees]}).fetchall()
        people = sum(1 for r in gone if r["role"] == "self")
        if gone:
            _audit(conn, cycle_id, actor, f"reviewed person removed ({people} people, {len(gone)} rows)")
    return people


def remove_person(conn, cycle_id, reviewee, actor) -> str:
    """'ok' | 'not_draft' | 'no_person'."""
    result = remove_people(conn, cycle_id, [reviewee], actor)
    return result if result == "not_draft" else ("ok" if result else "no_person")


def remove_reviewer(conn, cycle_id, reviewee, reviewer, role, actor) -> str:
    """Draft only: one reviewer row (never `self`: that is the person, see `remove_person`). Removing a manager also
    removes the mirrored direct-report row, as changing the manager does (C8). 'ok' | 'not_draft' | 'no_row'."""
    if role not in ("manager", "manager2", "peer", "report"):
        return "no_row"
    with conn.transaction():
        if not _is_draft(conn, cycle_id):
            return "not_draft"
        sql = (f"DELETE FROM participant p WHERE p.cycle_id = %s AND lower(p.reviewee) = %s AND lower(p.reviewer) = %s "
               f"AND p.role = %s AND {_DRAFT}")
        if not conn.execute(sql, (cycle_id, reviewee.lower(), reviewer.lower(), role)).rowcount:
            return "no_row"
        if role == "manager":
            conn.execute(sql, (cycle_id, reviewer.lower(), reviewee.lower(), "report"))
            conn.execute("DELETE FROM participant p WHERE p.cycle_id = %s AND lower(p.reviewee) = %s AND p.role = 'manager2' "
                         f"AND {_DRAFT}", (cycle_id, reviewee.lower()))  # no second manager without a first
        _audit(conn, cycle_id, actor, f"reviewer removed ({role})")
    return "ok"
