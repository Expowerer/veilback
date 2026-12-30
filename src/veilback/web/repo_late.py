"""People added to a launched 360 cycle (migration 0087). The web role cannot write `participant` after the draft: the one
door is the database function, which checks the set, raises the group's threshold and audits. Runs as `surveys_web`;
`late_counts` runs as `surveys_aggregate`."""
import psycopg

from veilback.web.repo_reissue import reissue_counts

REFUSAL_SQLSTATE = "SV401"


class Refused(Exception):
    """`.code` is the fixed reason from the database (see the migration); the screen words it."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def add(conn, cycle_id, reviewee, rows, new: bool, actor: str, max_peers: int, preview: bool = False) -> int:
    """`rows` = [(reviewer email, role), ...]. `new` = a person with no rows yet, with their whole set; else exactly one
    row for a reviewee who is already there. `preview` runs every check of the database and keeps nothing."""
    try:
        with conn.transaction():
            row = conn.execute(
                "SELECT add_reviewers_after_launch(%s, %s, %s::text[], %s::text[], %s, %s, %s) AS n",
                (cycle_id, reviewee, [r for r, _ in rows], [role for _, role in rows], new, actor, max_peers)).fetchone()
            if preview:
                raise psycopg.Rollback()
    except psycopg.Error as e:  # a custom SQLSTATE has no psycopg subclass
        if e.sqlstate == "23514" and e.diag.message_primary == "this person is the second manager":  # trigger of 0104
            raise Refused("second") from None
        if e.sqlstate != REFUSAL_SQLSTATE:
            raise
        raise Refused(e.diag.message_detail) from None
    return row["n"]


def right(conn, cycle_id, reviewee, actor) -> str | None:
    """What `actor` may do with the launched list of `reviewee` (0260): 'manager' / 'approver' / 'hr' = ask and approve,
    'self' = ask only, None = nothing."""
    return conn.execute("SELECT late_peer_right(%s, %s, %s) AS r", (cycle_id, reviewee, actor)).fetchone()["r"]


def _code(conn, sql, args) -> str:
    """The code of one of the 0260 functions; a refusal of add_reviewers_after_launch gives its reason."""
    try:
        with conn.transaction():
            return conn.execute(sql, args).fetchone()["code"]
    except psycopg.Error as e:
        if e.sqlstate != REFUSAL_SQLSTATE:
            raise
        return e.diag.message_detail


def request_peers(conn, cycle_id, reviewee, reviewers, actor: str, max_peers: int) -> str:
    return _code(conn, "SELECT request_late_peers(%s, %s, %s::text[], %s, %s) AS code",
                 (cycle_id, reviewee, list(reviewers), actor, max_peers))


def approve_peers(conn, cycle_id, reviewee, reviewers, actor: str, max_peers: int) -> str:
    return _code(conn, "SELECT approve_late_peers(%s, %s, %s::text[], %s, %s) AS code",
                 (cycle_id, reviewee, list(reviewers), actor, max_peers))


def withdraw_peer(conn, cycle_id, reviewee, reviewer, actor: str) -> str:
    return _code(conn, "SELECT withdraw_late_peer(%s, %s, %s, %s) AS code", (cycle_id, reviewee, reviewer, actor))


def requests(conn, cycle_id) -> dict:
    """{reviewee: the requests not yet approved}. A colleague who got in another way is not listed."""
    out = {}
    for r in conn.execute(
            "SELECT q.reviewee, q.reviewer, q.requested_by, COALESCE(d.display_name, q.reviewer) AS name, d.department, "
            "COALESCE(a.display_name, q.requested_by) AS asked_name FROM late_peer_request q "
            "LEFT JOIN directory d ON lower(d.work_email) = q.reviewer "
            "LEFT JOIN directory a ON lower(a.work_email) = q.requested_by "
            "WHERE q.cycle_id = %s AND NOT EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = q.cycle_id "
            "AND lower(p.reviewee) = q.reviewee AND lower(p.reviewer) = q.reviewer) ORDER BY q.reviewee, name",
            (cycle_id,)).fetchall():
        out.setdefault(r["reviewee"], []).append(r)
    return out


def takes_late(conn, cycle_id, reviewee) -> bool:
    """A colleague can be asked for: launched, before the deadline, not cancelled, and the list does not wait."""
    return conn.execute(
        "SELECT EXISTS (SELECT 1 FROM cycle c WHERE c.id = %(c)s AND c.status = 'launched' "
        "AND (c.closes_at IS NULL OR c.closes_at > clock_timestamp()) "
        "AND NOT EXISTS (SELECT 1 FROM cycle_cancel_request q WHERE q.cycle_id = c.id) "
        "AND NOT EXISTS (SELECT 1 FROM peer_list l WHERE l.cycle_id = c.id AND l.reviewee = %(r)s AND l.held) "
        "AND EXISTS (SELECT 1 FROM participant s WHERE s.cycle_id = c.id AND s.role = 'self' "
        "AND lower(s.reviewee) = %(r)s)) AS yes", {"c": cycle_id, "r": reviewee.lower()}).fetchone()["yes"]


def no_self_forms(conn, cycle_id) -> bool:
    """The cycle was made without self forms (its self rows are not approved): the function adds none either (0087)."""
    return conn.execute(  # a self form that waits for its list (0195) is not one that was switched off
        "SELECT coalesce(NOT bool_or(p.approved OR EXISTS (SELECT 1 FROM held_form h WHERE h.cycle_id = p.cycle_id "
        "AND h.reviewee = lower(p.reviewee) AND h.role = 'self')), false) AS off FROM participant p "
        "WHERE p.cycle_id = %s AND p.role = 'self'", (cycle_id,)).fetchone()["off"]


def outside_counts(conn, cycle_id) -> dict:
    """{reviewee lower-case: outside reviewers at launch} (0080), for dict rows."""
    rows = conn.execute("SELECT reviewee, n FROM outside_reviewer_counts(%s)", (cycle_id,)).fetchall()
    return {r["reviewee"]: r["n"] for r in rows}


def group_extras(conn, cycle_id, reviewee) -> dict:
    """{role: how many answers more than k the peer / report group of this reviewee needs now}: re-issues, people added
    after launch and, for peers, outside reviewers. Counts only; the same numbers the aggregate job adds."""
    who = reviewee.lower()
    out = {"peer": 0, "report": 0}
    for (name, role), n in [*reissue_counts(conn, cycle_id).items(), *late_counts(conn, cycle_id).items()]:
        if name == who and role in out:
            out[role] += n
    out["peer"] += outside_counts(conn, cycle_id).get(who, 0)
    return out


def late_counts(conn, cycle_id) -> dict:
    """{(reviewee lower-case, role): reviewers added after launch}: the group needs that many answers more."""
    out = {}
    for row in conn.execute("SELECT reviewee, role, n FROM late_reviewer_counts(%s)", (cycle_id,)).fetchall():
        reviewee, role, n = row.values() if isinstance(row, dict) else row  # dict rows (web) or tuples (the job)
        out[(reviewee, role)] = n
    return out
