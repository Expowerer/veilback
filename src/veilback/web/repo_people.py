"""SQL of the «Учасники» screen: the directory choices and removing people from a DRAFT cycle. Runs as
`surveys_web`. Every delete carries its own draft condition, so nothing is removed after launch even if a caller skips
the status check (the trigger of 0015 lets the web role delete a pending colleague of a launched cycle: not here)."""
from veilback.web.repo_cycles import _audit, _is_draft

SEARCH_LIMIT = 50
_DRAFT = "EXISTS (SELECT 1 FROM cycle c WHERE c.id = p.cycle_id AND c.status = 'draft')"


def departments(conn):
    return conn.execute(
        "SELECT department, count(*)::integer AS n FROM directory WHERE department <> '' GROUP BY department "
        "ORDER BY department").fetchall()


def in_departments(conn, names) -> list[str]:
    return [r["work_email"] for r in conn.execute(
        "SELECT work_email FROM directory WHERE department = ANY(%s)", (list(names),)).fetchall()]


def search(conn, cycle_id, text):
    """Directory people whose name contains `text` (no wildcards), each with whether they are reviewed already."""
    like = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    return conn.execute(
        """SELECT lower(d.work_email) AS work_email, d.display_name, d.department,
                  EXISTS (SELECT 1 FROM participant s WHERE s.cycle_id = %s AND s.role = 'self'
                           AND s.reviewee = d.work_email) AS chosen
             FROM directory d WHERE d.display_name ILIKE %s ORDER BY d.display_name, d.work_email LIMIT %s""",
        (cycle_id, like, SEARCH_LIMIT)).fetchall()


def rows(conn, cycle_id):
    """Every participant row of the cycle with both names, for `core/people.build`."""
    return conn.execute(
        """SELECT p.reviewee, coalesce(e.display_name, p.reviewee) AS reviewee_name, p.reviewer,
                  coalesce(r.display_name, p.reviewer) AS reviewer_name, p.role, p.approved
             FROM participant p
             LEFT JOIN directory e ON e.work_email = p.reviewee
             LEFT JOIN directory r ON r.work_email = p.reviewer
            WHERE p.cycle_id = %s""", (cycle_id,)).fetchall()


def remove_person(conn, cycle_id, reviewee, actor) -> str:
    """Draft only: a reviewed person and every row ABOUT them. Rows where they review somebody else stay. 'ok' |
    'not_draft' | 'no_person'."""
    with conn.transaction():
        if not _is_draft(conn, cycle_id):
            return "not_draft"
        n = conn.execute(
            f"""DELETE FROM participant p WHERE p.cycle_id = %(cid)s AND lower(p.reviewee) = %(rv)s AND {_DRAFT}
                  AND EXISTS (SELECT 1 FROM participant s WHERE s.cycle_id = p.cycle_id AND s.role = 'self'
                               AND lower(s.reviewee) = %(rv)s)""",
            {"cid": cycle_id, "rv": reviewee.lower()}).rowcount
        if not n:
            return "no_person"
        _audit(conn, cycle_id, actor, f"reviewed person removed ({n} rows)")
    return "ok"


def remove_reviewer(conn, cycle_id, reviewee, reviewer, role, actor) -> str:
    """Draft only: one reviewer row (never `self`: that is the person, see `remove_person`). Removing a manager also
    removes the mirrored direct-report row, as changing the manager does (C8). 'ok' | 'not_draft' | 'no_row'."""
    if role not in ("manager", "peer", "report"):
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
        _audit(conn, cycle_id, actor, f"reviewer removed ({role})")
    return "ok"
