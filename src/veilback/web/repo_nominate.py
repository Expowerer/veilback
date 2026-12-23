"""SQL of the nomination screen (RULES N1-N7). Runs as `surveys_web`. A nomination is a `participant` row with
role 'peer' (reviewee = the nominating person, reviewer = the colleague). Every write is guarded by the cycle
status: the list is fixed at launch (rows are added and approved in a draft only, the trigger of 0085 refuses it too);
who may decide is part of the statement, not only of the route."""

OPEN = ("draft", "launched")


def pick_cycle(conn, cycle_id=None):
    """The 360 cycle nominations go to: the given one, else the newest launched, else a draft. Draft/launched only;
    never a pulse wave (it has no participants)."""
    return conn.execute(
        """SELECT id, name, status, closes_at, reviewer_mode, peer_approver, peers_open FROM cycle
            WHERE kind = '360' AND status IN ('draft', 'launched') AND (%s::uuid IS NULL OR id = %s::uuid)
            ORDER BY (status = 'launched') DESC, name, id LIMIT 1""", (cycle_id, cycle_id)).fetchone()


def open_cycles(conn, me):
    """The open 360 cycles, launched first, with what `me` (work email) has to do in each: `to_decide` (pending picks
    that wait for this person as manager or named approver), `takes_part` (reviewed there), `leads` (a direct report is
    reviewed there, or this person is the named approver)."""
    return conn.execute(
        """SELECT c.id, c.name, c.status, c.closes_at, c.reviewer_mode, c.peer_approver, c.peers_open,
                  EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = c.id AND p.role = 'self'
                           AND lower(p.reviewee) = %(me)s) AS takes_part,
                  (SELECT count(*) FROM participant p WHERE p.cycle_id = c.id AND p.role = 'peer'
                    AND lower(p.reviewee) = %(me)s) AS own_peers,
                  c.status = 'draft' AND EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = c.id AND p.role = 'peer'
                           AND NOT p.approved AND lower(p.reviewee) <> %(me)s
                           AND CASE c.reviewer_mode
                               WHEN 'approver' THEN lower(c.peer_approver) = %(me)s
                               WHEN 'admin' THEN false
                               ELSE EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = lower(p.reviewee)
                                             AND lower(d.manager_email) = %(me)s) END) AS to_decide,
                  COALESCE(c.reviewer_mode = 'approver' AND lower(c.peer_approver) = %(me)s, false)
                  OR EXISTS (SELECT 1 FROM participant p JOIN directory d ON lower(d.work_email) = lower(p.reviewee)
                              WHERE p.cycle_id = c.id AND p.role = 'self' AND lower(d.manager_email) = %(me)s) AS leads
             FROM cycle c WHERE c.kind = '360' AND c.status IN ('draft', 'launched')
            ORDER BY (c.status = 'launched') DESC, c.name, c.id""", {"me": me.lower()}).fetchall()


def set_peers_open(conn, cycle_id, actor, is_open) -> bool:
    """0083: an admin opens (or closes) the choice of peers in a draft; people see the draft only while it is open. False =
    not a 360 draft, or the admin picks the peers there. An unchanged value writes no audit row."""
    with conn.transaction():
        row = conn.execute("SELECT peers_open FROM cycle WHERE id = %s AND kind = '360' AND status = 'draft' "
                           "AND reviewer_mode <> 'admin' FOR UPDATE", (cycle_id,)).fetchone()
        if row is None:
            return False
        if row["peers_open"] != is_open:
            conn.execute("UPDATE cycle SET peers_open = %s WHERE id = %s", (is_open, cycle_id))
            conn.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, 'participants', %s, %s)",
                         (cycle_id, actor, "peer choice opened" if is_open else "peer choice closed"))
    return True


def choose_cycle(cycles, keys=("to_decide", "takes_part", "leads")):
    """The cycle to open by default: the first that has something to decide, else the first this person is in; in the
    given order (launched first). None = the list is empty."""
    for key in keys:
        for c in cycles:
            if c.get(key):
                return c
    return cycles[0] if cycles else None


def directory_people(conn):
    return conn.execute(
        "SELECT lower(work_email) AS work_email, display_name, department FROM directory ORDER BY display_name"
    ).fetchall()


def get_person(conn, email):
    """Directory row with the manager's name (N5: the card 'Ваш керівник'), or None."""
    return conn.execute(
        """SELECT lower(d.work_email) AS work_email, d.display_name, lower(d.manager_email) AS manager_email,
                  m.display_name AS manager_name, m.department AS manager_department
             FROM directory d LEFT JOIN directory m ON lower(m.work_email) = lower(d.manager_email)
            WHERE lower(d.work_email) = lower(%s)""", (email,)).fetchone()


def reviewees(conn, cycle_id, manager=None):
    """People with a `self` row in the cycle: all of them (admin, manager=None) or the manager's direct reports."""
    return conn.execute(
        """SELECT lower(d.work_email) AS work_email, d.display_name
             FROM participant p JOIN directory d ON lower(d.work_email) = lower(p.reviewee)
            WHERE p.cycle_id = %s AND p.role = 'self'
              AND (%s::text IS NULL OR lower(d.manager_email) = lower(%s::text))
            ORDER BY d.display_name""", (cycle_id, manager, manager)).fetchall()


def list_nominations(conn, cycle_id, reviewee_emails):
    return conn.execute(
        """SELECT lower(p.reviewee) AS reviewee, lower(p.reviewer) AS reviewer, p.approved, p.nominated_by,
                  COALESCE(d.display_name, p.reviewer) AS name, d.department
             FROM participant p LEFT JOIN directory d ON lower(d.work_email) = lower(p.reviewer)
            WHERE p.cycle_id = %s AND p.role = 'peer' AND lower(p.reviewee) = ANY(%s)
            ORDER BY p.approved, name""", (cycle_id, [e.lower() for e in reviewee_emails])).fetchall()


def list_rejected(conn, cycle_id, reviewee):
    """The reviewee's own proposals that were removed by somebody else and are not on the list again (0098)."""
    return conn.execute(
        """SELECT x.reviewer, x.by_role, COALESCE(d.display_name, x.reviewer) AS name, d.department
             FROM peer_rejection x LEFT JOIN directory d ON lower(d.work_email) = x.reviewer
            WHERE x.cycle_id = %s AND x.reviewee = lower(%s)
              AND NOT EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = x.cycle_id AND p.role = 'peer'
                               AND lower(p.reviewee) = x.reviewee AND lower(p.reviewer) = x.reviewer)
            ORDER BY name""", (cycle_id, reviewee)).fetchall()


def holds_fixed_role(conn, cycle_id, reviewee, reviewer) -> bool:
    """W4 (anonymity): the colleague already holds a manager or direct-report row for this reviewee in the cycle, so a
    peer row would put one person in two groups and the 'colleagues' group could unmask them. The same when the
    directory says so and the cycle has no manager row for the lower of the two (that form was switched off): a boss is
    never an anonymous colleague of their own report, nor the other way round."""
    if conn.execute(
            "SELECT 1 FROM directory d WHERE ((lower(d.work_email) = %(a)s AND lower(d.manager_email) = %(b)s) "
            "OR (lower(d.work_email) = %(b)s AND lower(d.manager_email) = %(a)s)) AND NOT EXISTS (SELECT 1 FROM participant m "
            "WHERE m.cycle_id = %(c)s AND m.role = 'manager' AND lower(m.reviewee) = lower(d.work_email))",
            {"a": reviewee.lower(), "b": reviewer.lower(), "c": cycle_id}).fetchone():
        return True
    return conn.execute("SELECT 1 FROM participant f WHERE f.cycle_id = %s AND f.role IN ('manager', 'manager2', 'report') "
                        "AND ((lower(f.reviewee) = %s AND lower(f.reviewer) = %s) "
                        # the reviewee is the colleague's second manager: refused by the trigger of 0104 as well
                        "OR (f.role = 'manager2' AND lower(f.reviewer) = %s AND lower(f.reviewee) = %s))",
                        (cycle_id, reviewee.lower(), reviewer.lower(), reviewee.lower(), reviewer.lower())).fetchone() is not None


def add_peer(conn, cycle_id, reviewee, reviewer, nominated_by, approved, max_peers, mode=None) -> bool:
    """One statement: only into a draft (the list is fixed at launch), only for a person who has a `self` row, never past `max_peers`,
    never a duplicate, never someone who holds a manager/report row for the reviewee (W4). With `mode`, only while the
    cycle still has that reviewer_mode (the caller decided `approved` by it). False = nothing inserted."""
    row = conn.execute(
        """WITH added AS (INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved, nominated_by)
           SELECT c.id, %(rv)s, %(rr)s, 'peer', %(ap)s, %(by)s FROM cycle c
            WHERE c.id = %(cid)s AND c.status = 'draft'
              AND (%(mode)s::text IS NULL OR c.reviewer_mode = %(mode)s)
              AND EXISTS (SELECT 1 FROM participant s WHERE s.cycle_id = c.id AND s.role = 'self'
                           AND lower(s.reviewee) = %(rv)s)
              AND (SELECT count(*) FROM participant q WHERE q.cycle_id = c.id AND q.role = 'peer'
                    AND lower(q.reviewee) = %(rv)s) < %(mx)s
              AND NOT EXISTS (SELECT 1 FROM participant f WHERE f.cycle_id = c.id AND f.role IN ('manager', 'manager2', 'report')
                               AND lower(f.reviewee) = %(rv)s AND lower(f.reviewer) = %(rr)s)
           ON CONFLICT DO NOTHING RETURNING cycle_id),
           cleared AS (DELETE FROM peer_rejection x USING added a
                        WHERE x.cycle_id = a.cycle_id AND x.reviewee = %(rv)s AND x.reviewer = %(rr)s)
           SELECT 1 FROM added""",
        {"cid": cycle_id, "rv": reviewee.lower(), "rr": reviewer.lower(), "ap": approved,
         "by": nominated_by.lower(), "mx": max_peers, "mode": mode}).fetchone()
    return row is not None


_MAY_DECIDE = """p.role = 'peer' AND EXISTS (SELECT 1 FROM cycle c
              WHERE c.id = p.cycle_id AND c.status IN ('draft', 'launched')
                AND (%(admin)s OR CASE WHEN c.reviewer_mode = 'approver'
                    THEN lower(c.peer_approver) = %(actor)s AND lower(p.reviewee) <> %(actor)s
                    ELSE EXISTS (SELECT 1 FROM directory d
                          WHERE lower(d.work_email) = lower(p.reviewee) AND lower(d.manager_email) = %(actor)s)
                    END))"""


def approve(conn, cycle_id, reviewee, reviewer, actor, is_admin) -> bool:
    """N4: only the reviewee's manager (directory) or an admin. In approver mode the named approver replaces the
    manager, never for their own list. In a draft only: an approval adds a reviewer."""
    return conn.execute(
        f"""UPDATE participant p SET approved = true
             WHERE p.cycle_id = %(cid)s AND lower(p.reviewee) = %(rv)s AND lower(p.reviewer) = %(rr)s
               AND {_MAY_DECIDE}
               AND EXISTS (SELECT 1 FROM cycle d WHERE d.id = p.cycle_id AND d.status = 'draft')
               AND NOT EXISTS (SELECT 1 FROM cycle a WHERE a.id = p.cycle_id AND a.reviewer_mode = 'approver'
                                AND lower(a.peer_approver) = %(actor)s AND lower(p.reviewee) = %(actor)s)
               AND NOT EXISTS (SELECT 1 FROM participant f WHERE f.cycle_id = p.cycle_id
                                AND f.role IN ('manager', 'manager2', 'report')
                                AND lower(f.reviewee) = lower(p.reviewee) AND lower(f.reviewer) = lower(p.reviewer))
             RETURNING 1""",
        {"cid": cycle_id, "rv": reviewee.lower(), "rr": reviewer.lower(), "actor": actor.lower(),
         "admin": is_admin}).fetchone() is not None


def remove(conn, cycle_id, reviewee, reviewer, actor, is_admin) -> bool:
    """N4/N5: whoever may approve (see `approve`) removes any nomination; the reviewee only their own
    not-yet-approved one, before the launch.
    N6: once launched only a PENDING pick can go. An approved one is never deleted, so the answer cannot
    depend on whether a ballot exists (that would show who has answered); one statement, no issuance read.
    A colleague the reviewee proposed and somebody else removed is noted as rejected (0098), in the same statement."""
    return conn.execute(
        f"""WITH gone AS (DELETE FROM participant p
             WHERE p.cycle_id = %(cid)s AND lower(p.reviewee) = %(rv)s AND lower(p.reviewer) = %(rr)s
               AND p.role = 'peer'
               AND EXISTS (SELECT 1 FROM cycle c WHERE c.id = p.cycle_id
                            AND (c.status = 'draft' OR (c.status = 'launched' AND NOT p.approved)))
               AND (({_MAY_DECIDE}) OR (lower(p.reviewee) = %(actor)s AND NOT p.approved
                    AND EXISTS (SELECT 1 FROM cycle o WHERE o.id = p.cycle_id AND o.status = 'draft')))
             RETURNING p.cycle_id, lower(p.reviewee) AS rv, lower(p.reviewer) AS rr, lower(p.nominated_by) AS nb),
           noted AS (INSERT INTO peer_rejection (cycle_id, reviewee, reviewer, by_role)
             SELECT g.cycle_id, g.rv, g.rr,
                    CASE WHEN c.reviewer_mode = 'approver'
                         THEN CASE WHEN lower(c.peer_approver) = %(actor)s THEN 'approver' ELSE 'hr' END
                         WHEN EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = g.rv
                                       AND lower(d.manager_email) = %(actor)s) THEN 'manager'
                         ELSE 'hr' END
               FROM gone g JOIN cycle c ON c.id = g.cycle_id
              WHERE g.nb = g.rv AND g.rv <> %(actor)s
             ON CONFLICT (cycle_id, reviewee, reviewer) DO UPDATE SET by_role = excluded.by_role)
           SELECT 1 FROM gone""",
        {"cid": cycle_id, "rv": reviewee.lower(), "rr": reviewer.lower(), "actor": actor.lower(),
         "admin": is_admin}).fetchone() is not None


def manager_access(conn, cycle_id, person) -> dict:
    """What the person is told about their own report (0104): {"second": the second manager's name or None, "first",
    "both": who opens it as a manager, "fixed": the cycle is launched}."""
    row = conn.execute(
        """SELECT c.status <> 'draft' AS fixed, c.recipients_fixed,
                  (SELECT COALESCE(d.display_name, p.reviewer) FROM participant p
                     LEFT JOIN directory d ON lower(d.work_email) = lower(p.reviewer)
                    WHERE p.cycle_id = c.id AND lower(p.reviewee) = %(me)s AND p.role = 'manager2' LIMIT 1) AS second,
                  CASE WHEN c.status = 'draft' THEN COALESCE((SELECT m.open_first FROM manager_recipient_choice m
                                          WHERE m.cycle_id = c.id AND m.reviewee = %(me)s), true)
                       ELSE EXISTS (SELECT 1 FROM report_recipient x WHERE x.cycle_id = c.id AND x.reviewee = %(me)s
                                     AND x.role = 'manager') END AS first,
                  CASE WHEN c.status = 'draft' THEN COALESCE((SELECT m.open_second FROM manager_recipient_choice m
                                          WHERE m.cycle_id = c.id AND m.reviewee = %(me)s), false)
                       ELSE EXISTS (SELECT 1 FROM report_recipient x WHERE x.cycle_id = c.id AND x.reviewee = %(me)s
                                     AND x.role = 'manager2') END AS other
             FROM cycle c WHERE c.id = %(cid)s""", {"cid": cycle_id, "me": person.lower()}).fetchone()
    if row is None or (row["fixed"] and not row["recipients_fixed"]):
        return {}
    return dict(row)
