"""SQL of the nomination screen (RULES N1-N7). Runs as `surveys_web`. A nomination is a `participant` row with
role 'peer' (reviewee = the nominating person, reviewer = the colleague). Every write is guarded by the cycle
status: the list is fixed at launch (rows are added and approved in a draft only, the trigger of 0085 refuses it too);
who may decide is part of the statement, not only of the route."""

OPEN = ("draft", "launched")

# For a query with `cycle c`: a list that is still decided after the launch (0150). `{who}` = the reviewed person. Such a
# list is closed again by the deadline and by a cancellation.
WAITS = ("EXISTS (SELECT 1 FROM peer_list h WHERE h.cycle_id = c.id AND h.held AND h.reviewee = lower({who})) "
         "AND c.status = 'launched' AND (c.closes_at IS NULL OR c.closes_at > now()) "
         "AND NOT EXISTS (SELECT 1 FROM cycle_cancel_request q WHERE q.cycle_id = c.id) "
         "AND EXISTS (SELECT 1 FROM directory still WHERE lower(still.work_email) = lower({who}))")  # who left waits for nothing
# A list proposed from the last cycle and not confirmed by anybody is not waiting for a decision yet. After the launch it
# is: the deadline ends it, confirmed or not.
UNCONFIRMED = ("EXISTS (SELECT 1 FROM peer_list u WHERE u.cycle_id = c.id AND u.reviewee = lower({who}) "
               "AND u.prefilled AND u.entered_at IS NULL)")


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
                  (""" + WAITS.format(who="%(me)s") + """) AS own_waits,
                  (""" + UNCONFIRMED.format(who="%(me)s") + """) AS own_unconfirmed,
                  EXISTS (SELECT 1 FROM peer_list w
                           WHERE w.cycle_id = c.id AND cycle_manager_of(c.id, w.reviewee) = %(me)s
                             AND (""" + WAITS.format(who="w.reviewee") + """)) AS led_wait,
                  EXISTS (SELECT 1 FROM peer_list w WHERE w.cycle_id = c.id
                             AND (""" + WAITS.format(who="w.reviewee") + """)) AS any_wait,
                  EXISTS (SELECT 1 FROM late_peer_request q WHERE q.cycle_id = c.id AND q.requested_by <> %(me)s
                             AND late_peer_right(c.id, q.reviewee, %(me)s) <> 'self') AS late_mine,
                  EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = c.id AND p.role = 'peer'
                           AND NOT p.approved AND lower(p.reviewee) <> %(me)s
                           AND (c.status = 'draft' OR (""" + WAITS.format(who="p.reviewee") + """))
                           AND (c.status = 'launched' OR NOT """ + UNCONFIRMED.format(who="p.reviewee") + """)
                           AND CASE c.reviewer_mode
                               WHEN 'approver' THEN lower(c.peer_approver) = %(me)s
                               WHEN 'admin' THEN false
                               ELSE cycle_manager_of(c.id, p.reviewee) = %(me)s END) AS to_decide,
                  COALESCE(c.reviewer_mode = 'approver' AND lower(c.peer_approver) = %(me)s, false)
                  OR EXISTS (SELECT 1 FROM participant p
                              WHERE p.cycle_id = c.id AND p.role = 'self' AND cycle_manager_of(c.id, p.reviewee) = %(me)s) AS leads
             FROM cycle c WHERE c.kind = '360' AND c.status IN ('draft', 'launched') AND c.trial_owner IS NULL
            ORDER BY (c.status = 'launched') DESC, c.name, c.id""", {"me": me.lower()}).fetchall()


def unapproved_lists(conn, cycle_id) -> bool:
    """A launched cycle has a list that the launch held and nobody has approved, also past the deadline."""
    return conn.execute("SELECT EXISTS (SELECT 1 FROM peer_list h JOIN cycle c ON c.id = h.cycle_id JOIN directory r ON "
                        "lower(r.work_email) = h.reviewee WHERE h.cycle_id = %s AND h.held AND c.status = 'launched') AS yes",
                        (cycle_id,)).fetchone()["yes"]


def together(conn, cycle_id) -> bool:
    """Every form about a person waits for their list (0195): the rules of a cycle not launched yet or launched with them."""
    if conn is None:
        return False
    row = conn.execute("SELECT forms_together AND (status = 'draft' OR owner_rules) AS yes FROM cycle WHERE id = %s",
                       (cycle_id,)).fetchone()
    return bool(row and row["yes"])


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


def cycle_manager(conn, cycle_id, email) -> dict:
    """Who decides this person's list in the cycle (`cycle_manager_of`: the cycle's own manager, else the directory's),
    in the shape of the manager fields of `get_person`."""
    return conn.execute(
        """SELECT x.who AS manager_email, m.display_name AS manager_name, m.department AS manager_department
             FROM (SELECT cycle_manager_of(%s, %s) AS who) x
             LEFT JOIN directory m ON lower(m.work_email) = x.who""", (cycle_id, email)).fetchone()


def own_list_needs_another(conn, cycle_id, email) -> bool:
    """0241: somebody else approves this person's own list: a named approver, or a manager of the directory or the cycle."""
    return conn.execute("SELECT own_list_needs_another(%s, %s) AS yes", (cycle_id, email)).fetchone()["yes"]


def reviewees(conn, cycle_id, manager=None):
    """People with a `self` row in the cycle: all of them (admin, manager=None) or the manager's direct reports."""
    return conn.execute(
        """SELECT lower(d.work_email) AS work_email, d.display_name
             FROM participant p JOIN directory d ON lower(d.work_email) = lower(p.reviewee)
            WHERE p.cycle_id = %s AND p.role = 'self'
              AND (%s::text IS NULL OR cycle_manager_of(p.cycle_id, p.reviewee) = lower(%s::text))
            ORDER BY d.display_name""", (cycle_id, manager, manager)).fetchall()


def list_nominations(conn, cycle_id, reviewee_emails):
    return conn.execute(
        """SELECT lower(p.reviewee) AS reviewee, lower(p.reviewer) AS reviewer, p.approved, p.nominated_by,
                  COALESCE(d.display_name, p.reviewer) AS name, d.department,
                  form_cancelled(p.cycle_id, p.reviewee, p.reviewer, p.role) AS cancelled,
                  CASE WHEN p.approved THEN NULL
                       WHEN d.work_email IS NULL AND NOT EXISTS (SELECT 1 FROM external_reviewer x
                              WHERE x.cycle_id = p.cycle_id AND x.email = lower(p.reviewer)) THEN 'gone'
                       WHEN peer_conflict(p.cycle_id, p.reviewee, p.reviewer) THEN 'conflict' END AS blocked
             FROM participant p LEFT JOIN directory d ON lower(d.work_email) = lower(p.reviewer)
            WHERE p.cycle_id = %s AND p.role = 'peer' AND lower(p.reviewee) = ANY(%s)
            ORDER BY p.approved, name""", (cycle_id, [e.lower() for e in reviewee_emails])).fetchall()


def manager_pairs(conn, cycle_id) -> set:
    """(reviewee, manager) in lower case: the managers of this cycle and those the directory names."""
    return {(r["reviewee"], r["manager"]) for r in conn.execute(
        """SELECT lower(reviewee) AS reviewee, lower(reviewer) AS manager FROM participant
            WHERE cycle_id = %s AND role IN ('manager', 'manager2')
            UNION SELECT lower(work_email), lower(manager_email) FROM directory WHERE manager_email IS NOT NULL""",
        (cycle_id,)).fetchall()}


def list_rejected(conn, cycle_id, reviewee):
    """The reviewee's own proposals that were removed by somebody else and are not on the list again (0098)."""
    return conn.execute(
        """SELECT x.reviewer, x.by_role, COALESCE(d.display_name, x.reviewer) AS name, d.department
             FROM peer_rejection x LEFT JOIN directory d ON lower(d.work_email) = x.reviewer
            WHERE x.cycle_id = %s AND x.reviewee = lower(%s)
              AND NOT EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = x.cycle_id AND p.role = 'peer'
                               AND lower(p.reviewee) = x.reviewee AND lower(p.reviewer) = x.reviewer)
            ORDER BY name""", (cycle_id, reviewee)).fetchall()


def peer_lists(conn, cycle_id) -> dict:
    """reviewee (lower case) -> their list as a whole (0150): who entered and who approved it, with names; `prefilled`;
    `waits` = it is still decided after the launch. A person nobody chose for yet has no row."""
    if conn is None:  # the unit tests of the screens run without a database
        return {}
    return {r["reviewee"]: r for r in conn.execute(
        """SELECT l.reviewee, l.prefilled, l.entered_by, l.entered_role, l.entered_at, l.names_known_to, l.approved_by, l.approved_role,
                  l.approved_at, COALESCE(e.display_name, l.entered_by) AS entered_name,
                  COALESCE(a.display_name, l.approved_by) AS approved_name,
                  (""" + WAITS.format(who="l.reviewee") + """) AS waits
             FROM peer_list l JOIN cycle c ON c.id = l.cycle_id
             LEFT JOIN directory e ON lower(e.work_email) = l.entered_by
             LEFT JOIN directory a ON lower(a.work_email) = l.approved_by
            WHERE l.cycle_id = %s""", (cycle_id,)).fetchall()}


def names_hidden(whole, viewer: str) -> bool:
    """0181: these are peers of an earlier cycle nobody has confirmed for this one, and `viewer` did not know them then.
    `whole` = the list's `peer_lists` row. Admins are not asked: they see every list."""
    known = (whole or {}).get("names_known_to")
    return known is not None and not whole["entered_at"] and viewer.lower() not in known


def drop_hidden(conn, cycle_id, reviewee) -> None:
    """Take a list of an earlier cycle away before somebody who may not see it adds a name of their own: adding beside
    it would answer «already proposed» for a guessed name."""
    conn.execute("DELETE FROM participant p USING cycle c WHERE c.id = p.cycle_id AND p.cycle_id = %s AND p.role = 'peer' "
                 "AND lower(p.reviewee) = lower(%s) AND (c.status = 'draft' OR NOT p.approved)", (cycle_id, reviewee))


def role_of(conn, cycle_id, reviewee, actor) -> str:
    """In which role `actor` works on this person's list, for the record: self | manager | approver | hr."""
    if actor.lower() == reviewee.lower():
        return "self"
    row = conn.execute(
        """SELECT CASE WHEN c.reviewer_mode = 'approver' THEN CASE WHEN lower(c.peer_approver) = %(a)s THEN 'approver' ELSE 'hr' END
                       WHEN c.reviewer_mode <> 'admin' AND cycle_manager_of(c.id, %(r)s) = %(a)s THEN 'manager'
                       ELSE 'hr' END AS role FROM cycle c WHERE c.id = %(c)s""",
        {"a": actor.lower(), "r": reviewee.lower(), "c": cycle_id}).fetchone()
    return row["role"] if row else "hr"


def note_entered(conn, cycle_id, reviewee, actor) -> None:
    """Who put the list together: the last person who added to it or confirmed it."""
    conn.execute(
        "INSERT INTO peer_list (cycle_id, reviewee, entered_by, entered_role, entered_at) VALUES (%s, lower(%s), lower(%s), %s, now()) "
        "ON CONFLICT (cycle_id, reviewee) DO UPDATE SET entered_by = excluded.entered_by, "
        "entered_role = excluded.entered_role, entered_at = excluded.entered_at",
        (cycle_id, reviewee, actor, role_of(conn, cycle_id, reviewee, actor)))


def confirm(conn, cycle_id, reviewee) -> bool:
    """The person confirms the list proposed from their last cycle. False = nothing to confirm (any more)."""
    with conn.transaction():
        row = conn.execute(
            "SELECT 1 FROM cycle c WHERE c.id = %(c)s AND (c.status = 'draft' OR (" + WAITS.format(who="%(r)s") + ")) AND "
            + UNCONFIRMED.format(who="%(r)s") + " AND EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = c.id "
            "AND p.role = 'peer' AND lower(p.reviewee) = lower(%(r)s)) FOR SHARE OF c",
            {"c": cycle_id, "r": reviewee}).fetchone()
        if row is None:
            return False
        note_entered(conn, cycle_id, reviewee, reviewee)
    return True


def approve_list(conn, cycle_id, reviewee, actor, seen) -> str:
    """The whole list at once (0150): in a draft, or the one time after the launch. The database checks the rights and
    answers with a code ('ok', 'denied', 'changed', ...)."""
    return conn.execute("SELECT approve_peer_list(%s, %s, %s, %s::text[]) AS code",
                        (cycle_id, reviewee, actor, list(seen))).fetchone()["code"]


def prefill(conn, cycle_id, reviewees, actor, real=False) -> int:
    """PROPOSE to each of these people of a draft the approved peers of their last finished cycle. Nobody is approved by
    this. Left out: people who are gone from the directory, outside reviewers, and whoever is now the person's manager or
    direct report, by the directory or in this cycle. A person who already has a peer gets nothing, nor does one who
    was never shown the names of that cycle (an admin assigned them, 0181), nor anybody in a cycle where people do not
    choose their own peers. `real` = this process prepares real cycles: only real ones are looked at then, else only test
    ones. Only cycles that `actor` administers (0207) are looked at: a proposal would otherwise tell an administrator
    who was chosen in a cycle of another one. Returns the number of people with a proposal."""
    who = sorted({r.lower() for r in reviewees})
    rows = conn.execute(
        """INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved, nominated_by)
           SELECT s.cycle_id, s.reviewee, d.work_email, 'peer', false, lower(s.reviewee)
             FROM participant s JOIN cycle n ON n.id = s.cycle_id AND n.status = 'draft' AND n.reviewer_mode IN ('employee', 'approver')
             JOIN LATERAL (""" + LAST_CYCLE + """) last ON lower(s.reviewee) = ANY (peer_names_known(last.id, s.reviewee))
             JOIN participant o ON o.cycle_id = last.id AND o.role = 'peer' AND o.approved
                                  AND lower(o.reviewee) = lower(s.reviewee)
             JOIN directory d ON lower(d.work_email) = lower(o.reviewer)
            WHERE s.cycle_id = %(c)s AND s.role = 'self' AND lower(s.reviewee) = ANY(%(who)s)
              AND NOT EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = s.cycle_id AND p.role = 'peer'
                                 AND lower(p.reviewee) = lower(s.reviewee))
              AND NOT EXISTS (SELECT 1 FROM external_reviewer x WHERE x.cycle_id = o.cycle_id AND x.email = lower(o.reviewer))
              AND NOT form_cancelled(o.cycle_id, o.reviewee, o.reviewer, o.role)
              AND NOT EXISTS (SELECT 1 FROM directory b WHERE """ + RELATED + """)
              AND NOT peer_conflict(s.cycle_id, s.reviewee, d.work_email)
            ORDER BY s.reviewee, d.work_email ON CONFLICT DO NOTHING RETURNING lower(reviewee) AS reviewee""",
        {"c": cycle_id, "who": who, "real": bool(real), "actor": actor}).fetchall()
    people = sorted({r["reviewee"] for r in rows})
    sources = conn.execute("SELECT lower(s.reviewee) AS who, last.id FROM participant s JOIN LATERAL (" + LAST_CYCLE + ") last "
                           "ON true WHERE s.cycle_id = %(c)s AND s.role = 'self' AND lower(s.reviewee) = ANY(%(who)s)",
                           {"c": cycle_id, "who": people, "real": bool(real), "actor": actor}).fetchall()
    mark_earlier(conn, cycle_id, {r["who"]: r["id"] for r in sources})
    return len(people)


# For a query with `participant s`: the last finished cycle in which this person was under review, among those `actor`
# administers; `real` = its run kind.
LAST_CYCLE = """SELECT c.id FROM cycle c JOIN participant o ON o.cycle_id = c.id AND o.role = 'self'
                              AND lower(o.reviewee) = lower(s.reviewee)
                            WHERE c.kind = '360' AND c.status IN ('closed', 'released') AND c.id <> s.cycle_id AND c.real_run = %(real)s
                              AND administers(%(actor)s, c.id) AND c.trial_owner IS NULL
                            ORDER BY c.launched_at DESC NULLS LAST, c.id LIMIT 1"""
# For a query with `directory b`: the two people of a peer row (`s.reviewee`, `d.work_email`) are manager and direct report.
RELATED = ("(lower(b.work_email) = lower(s.reviewee) AND lower(b.manager_email) = lower(d.work_email)) OR "
           "(lower(b.work_email) = lower(d.work_email) AND lower(b.manager_email) = lower(s.reviewee))")


def mark_earlier(conn, cycle_id, sources: dict, proposed=True) -> None:
    """`sources` = {reviewee: the cycle their peers come from}. Keeps who knew these names then (0181); `proposed` = the
    person is asked to confirm the list."""
    conn.execute("INSERT INTO peer_list (cycle_id, reviewee, prefilled, names_known_to) SELECT %s, lower(x.who), %s, "
                 "peer_names_known(x.source, x.who) FROM unnest(%s::text[], %s::uuid[]) x(who, source) ON CONFLICT DO NOTHING",
                 (cycle_id, proposed, list(sources), list(sources.values())))


def holds_fixed_role(conn, cycle_id, reviewee, reviewer) -> bool:
    """W4 (anonymity): the colleague already holds a manager or direct-report row for this reviewee in the cycle, so a
    peer row would put one person in two groups and the 'colleagues' group could unmask them. The same when the
    directory says so and the cycle has no manager row for the lower of the two (that form was switched off): a boss is
    never an anonymous colleague of their own report, nor the other way round."""
    return conn.execute("SELECT peer_conflict(%s, %s, %s) AS yes", (cycle_id, reviewee, reviewer)).fetchone()["yes"]


def add_peer(conn, cycle_id, reviewee, reviewer, nominated_by, approved, max_peers, mode=None) -> bool:
    """One statement: only into a draft or into a list that is still decided after the launch (0150; there every row is a
    proposal, whatever `approved` says), only for a person who has a `self` row, never past `max_peers`,
    never a duplicate, never someone who holds a manager/report row for the reviewee (W4). With `mode`, only while the
    cycle still has that reviewer_mode (the caller decided `approved` by it). False = nothing inserted."""
    with conn.transaction():
        return _add_peer(conn, cycle_id, reviewee, reviewer, nominated_by, approved, max_peers, mode)


def _add_peer(conn, cycle_id, reviewee, reviewer, nominated_by, approved, max_peers, mode) -> bool:
    row = conn.execute(
        """WITH added AS (INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved, nominated_by)
           SELECT c.id, %(rv)s, %(rr)s, 'peer', %(ap)s AND c.status = 'draft', %(by)s FROM cycle c
            WHERE c.id = %(cid)s AND (c.status = 'draft' OR (""" + WAITS.format(who="%(rv)s") + """))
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
           SELECT c.status FROM added JOIN cycle c ON c.id = added.cycle_id""",
        {"cid": cycle_id, "rv": reviewee.lower(), "rr": reviewer.lower(), "ap": approved,
         "by": nominated_by.lower(), "mx": max_peers, "mode": mode}).fetchone()
    if row is None:
        return False
    if nominated_by.lower() != reviewee.lower() or conn.execute(
            "SELECT 1 FROM cycle c WHERE c.id = %s AND " + UNCONFIRMED.format(who="%s"), (cycle_id, reviewee)).fetchone() is None:
        note_entered(conn, cycle_id, reviewee, nominated_by)  # else: adding to an own proposal does not confirm it yet
    if approved and row["status"] == "draft":  # added by whoever decides: entered and approved at once
        note_approved(conn, cycle_id, reviewee, nominated_by)
    return True


def note_approved(conn, cycle_id, reviewee, actor) -> None:
    role = role_of(conn, cycle_id, reviewee, actor)
    conn.execute("SELECT note_peer_approval(%s, %s, %s, %s)", (cycle_id, reviewee, actor, "hr" if role == "self" else role))


_MAY_DECIDE = """p.role = 'peer' AND EXISTS (SELECT 1 FROM cycle c
              WHERE c.id = p.cycle_id AND c.status IN ('draft', 'launched')
                AND (%(admin)s OR CASE WHEN c.reviewer_mode = 'approver'
                    THEN lower(c.peer_approver) = %(actor)s AND lower(p.reviewee) <> %(actor)s
                    ELSE cycle_manager_of(c.id, p.reviewee) = %(actor)s
                    END))"""


def approve(conn, cycle_id, reviewee, reviewer, actor, is_admin) -> bool:
    """N4: only the reviewee's manager (directory) or an admin. In approver mode the named approver replaces the
    manager. Nobody for their own list, except an administrator for whom `own_list_needs_another` (0241) is false. In a draft only: after the launch a list goes out whole (`approve_list`)."""
    ok = conn.execute(
        f"""UPDATE participant p SET approved = true
             WHERE p.cycle_id = %(cid)s AND lower(p.reviewee) = %(rv)s AND lower(p.reviewer) = %(rr)s
               AND {_MAY_DECIDE}
               AND EXISTS (SELECT 1 FROM cycle d WHERE d.id = p.cycle_id AND d.status = 'draft')
               AND NOT EXISTS (SELECT 1 FROM cycle a WHERE a.id = p.cycle_id AND lower(p.reviewee) = %(actor)s
                                AND own_list_needs_another(a.id, %(actor)s))
               AND NOT EXISTS (SELECT 1 FROM participant f WHERE f.cycle_id = p.cycle_id
                                AND f.role IN ('manager', 'manager2', 'report')
                                AND lower(f.reviewee) = lower(p.reviewee) AND lower(f.reviewer) = lower(p.reviewer))
             RETURNING 1""",
        {"cid": cycle_id, "rv": reviewee.lower(), "rr": reviewer.lower(), "actor": actor.lower(),
         "admin": is_admin}).fetchone() is not None
    if ok:
        note_approved(conn, cycle_id, reviewee, actor)
    return ok


def remove(conn, cycle_id, reviewee, reviewer, actor, is_admin) -> bool:
    """N4/N5: whoever may approve (see `approve`) removes any nomination; the reviewee only their own
    not-yet-approved one, before the launch or while their list is still decided (0150).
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
                    AND EXISTS (SELECT 1 FROM cycle c WHERE c.id = p.cycle_id
                                 AND (c.status = 'draft' OR ({WAITS.format(who="p.reviewee")})))))
             RETURNING p.cycle_id, lower(p.reviewee) AS rv, lower(p.reviewer) AS rr, lower(p.nominated_by) AS nb),
           noted AS (INSERT INTO peer_rejection (cycle_id, reviewee, reviewer, by_role)
             SELECT g.cycle_id, g.rv, g.rr,
                    CASE WHEN c.reviewer_mode = 'approver'
                         THEN CASE WHEN lower(c.peer_approver) = %(actor)s THEN 'approver' ELSE 'hr' END
                         WHEN cycle_manager_of(c.id, g.rv) = %(actor)s THEN 'manager'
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
        """SELECT c.status <> 'draft' AS fixed, c.recipients_fixed, c.owner_rules OR c.status = 'draft' AS owner,
                  EXISTS (SELECT 1 FROM manager_recipient_choice m WHERE m.cycle_id = c.id AND m.reviewee = %(me)s) AS decided,
                  (SELECT COALESCE(d.display_name, p.reviewer) FROM participant p
                     LEFT JOIN directory d ON lower(d.work_email) = lower(p.reviewer)
                    WHERE p.cycle_id = c.id AND lower(p.reviewee) = %(me)s AND p.role = 'manager2' LIMIT 1) AS second,
                  CASE WHEN c.status = 'draft' THEN COALESCE((SELECT m.open_first FROM manager_recipient_choice m
                                          WHERE m.cycle_id = c.id AND m.reviewee = %(me)s), false)
                       ELSE EXISTS (SELECT 1 FROM report_recipient x WHERE x.cycle_id = c.id AND x.reviewee = %(me)s
                                     AND x.role = 'manager') END AS first,
                  CASE WHEN c.status = 'draft' THEN COALESCE((SELECT m.open_second FROM manager_recipient_choice m
                                          WHERE m.cycle_id = c.id AND m.reviewee = %(me)s), false)
                       ELSE EXISTS (SELECT 1 FROM report_recipient x WHERE x.cycle_id = c.id AND x.reviewee = %(me)s
                                     AND x.role = 'manager2') END AS other
             FROM cycle c WHERE c.id = %(cid)s""", {"cid": cycle_id, "me": person.lower()}).fetchone()
    # nothing is chosen beforehand (0190): until somebody decides there is nothing to tell
    if row is None or (row["fixed"] and not row["recipients_fixed"]) or (not row["fixed"] and not row["decided"]):
        return {}
    return dict(row)
