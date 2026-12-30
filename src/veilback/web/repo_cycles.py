"""SQL of the cycle-setup screen (RULES C1-C3). Runs as `surveys_web`. Every write is guarded by the cycle's
status: only a draft changes (C1), and the database refuses question changes on any other status too."""
from veilback.core import competency, db_guard, notify
from veilback.core.blind_ballot import key_role
from veilback.web import repo_nominate
from veilback.web.repo_guest import list_guests as list_external  # noqa: F401  (setup page)


def list_cycles(conn):
    return conn.execute(
        """SELECT c.id, c.name, c.status, c.kind, c.real_run, c.manager_report_view, c.hr_sees_comments, c.cycle_type,
                  c.reviewer_mode, c.peers_open, c.archived_at, c.access_closed_at,
                  EXISTS (SELECT 1 FROM cycle_cancel_request r WHERE r.cycle_id = c.id) AS cancelling,
                  (SELECT count(*) FROM cycle_question q WHERE q.cycle_id = c.id)::integer AS question_count
             FROM cycle c WHERE c.kind = '360' AND c.trial_owner IS NULL
            ORDER BY c.created_at DESC NULLS LAST, c.name, c.id"""  # new ones first; pulse waves live on the pulse pages only
    ).fetchall()


def set_archived(conn, cycle_id, actor, on: bool) -> bool:
    """0089: archive / restore a finished 360 cycle. False = not finished, or already in that state."""
    return conn.execute("SELECT set_cycle_archived(%s, %s, %s) AS ok", (cycle_id, actor, on)).fetchone()["ok"]


def reports_to_open(conn, cycle_id) -> int:
    return conn.execute("SELECT count(*)::integer AS n FROM report r JOIN cycle c ON c.id = r.cycle_id WHERE r.cycle_id = %s "
                        "AND r.released_at IS NULL AND c.access_closed_at IS NULL", (cycle_id,)).fetchone()["n"]


def create_draft(conn, name, actor=None) -> str:
    """A new draft with the column defaults (R2: summary, R3: HR without comments), the reminder plan of new cycles
    (0140), the report at the level «view» (no file) and without the block of tips. `actor` = its creator, the first
    administrator (0207)."""
    cols = ", ".join(notify.NEW_PLAN)
    return conn.execute(f"INSERT INTO cycle (name, reminder_days, {cols}, report_access_level, report_blocks, created_by) "
                        "VALUES (%s, %s::smallint[], %s, %s, %s, 'view', '{scores,radar,trend,comments}', "
                        "(SELECT person_key FROM directory WHERE lower(work_email) = lower(%s))) RETURNING id",
                        (name, list(notify.NEW_DAYS), *notify.NEW_PLAN.values(), actor)).fetchone()["id"]


def get_cycle(conn, cycle_id):
    return conn.execute(
        "SELECT id, name, status, kind, real_run, manager_report_view, hr_sees_comments, ai_paraphrase, free_text, closes_at, "
        "reviewer_mode, report_access_level, test_keys, cycle_type, peer_approver, peers_open, intro, share_announced, archived_at, "
        "reminder_days, reminder_middle, reminder_after, reminder_admins, self_cannot_rate, report_blocks, assistant_access, summaries_for_hr, originals_until, "
        "owner_rules, forms_together, late_approver, low_letter, extended_from, access_confirmed_by, access_confirmed_at, trial_owner, "
        "EXISTS (SELECT 1 FROM cycle_question q WHERE q.cycle_id = cycle.id "
        "AND (q.has_comment OR NOT q.scored)) AS asks_text, "
        "EXISTS (SELECT 1 FROM cycle_cancel_request r WHERE r.cycle_id = cycle.id) AS cancelling FROM cycle WHERE id = %s",
        (cycle_id,)
    ).fetchone()


def set_assistant(conn, cycle_id, on: bool) -> None:
    """Draft only (the database refuses the change later too)."""
    conn.execute("UPDATE cycle SET assistant_access = %s WHERE id = %s AND kind = '360' AND status = 'draft'", (on, cycle_id))


def list_questions(conn, cycle_id):
    return conn.execute(
        "SELECT position, text, has_comment, roles, title, note, text_self, text_manager, text_report, scored, "
        "competency, required "
        "FROM cycle_question WHERE cycle_id = %s ORDER BY position", (cycle_id,)
    ).fetchall()


def _is_draft(conn, cycle_id) -> bool:
    row = conn.execute("SELECT status FROM cycle WHERE id = %s FOR UPDATE", (cycle_id,)).fetchone()
    return row is not None and row["status"] == "draft"


def _audit(conn, cycle_id, actor, detail):
    conn.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, 'participants', %s, %s)",
                 (cycle_id, actor, detail[:200]))


AUTO_TYPES = ("self", "manager", "report")  # what step 3 creates by itself; colleagues are chosen, never generated


def generate_participants(conn, cycle_id, actor, chosen=None, types=AUTO_TYPES, real=False,
                          propose=True) -> dict | None:
    """C6/C7: add the people under review to a DRAFT cycle: everyone of the directory (`chosen=None`) or only the
    addresses in `chosen`. For each person added: `self`, `manager` (reviewer = the person's manager) and the
    direct-report rows about them; `report` rows mirror `manager` rows when the manager is under review too. Rows are
    only added where the reviewee or the reviewer is NEW in this call, so a second run never adds anyone twice and
    never undoes a manual change (manager changed or removed, a reviewer row removed). Peers are not
    chosen here; each person added gets the peers of their last cycle (`real` = of their last real one) as a proposal (0150). `types` = which of AUTO_TYPES to create. A `self` row is also what puts a person on the list of the
    reviewed, so without "self" it is written not approved: nobody gets that form. W4: a pair where one is already an approved peer of the other gets no manager/report rows (counted in
    `skipped`). None = no such cycle or not a draft; else the counts of rows added."""
    with conn.transaction():
        if not _is_draft(conn, cycle_id):
            return None
        wanted = None if chosen is None else sorted({e.strip().lower() for e in chosen})
        new = [r["work_email"] for r in conn.execute(
            "SELECT d.work_email FROM directory d WHERE (%(w)s::text[] IS NULL OR lower(d.work_email) = ANY(%(w)s)) "
            "AND NOT EXISTS (SELECT 1 FROM participant s WHERE s.cycle_id = %(cid)s AND s.role = 'self' "
            "AND s.reviewee = d.work_email)", {"w": wanted, "cid": cycle_id}).fetchall()]
        p = {"cid": cycle_id, "new": new}
        ins = "INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) {} ON CONFLICT DO NOTHING"
        # a second manager's pair takes no other row either (0104)
        no_peer = ("NOT EXISTS (SELECT 1 FROM participant q WHERE q.cycle_id = %(cid)s AND ((q.role = 'peer' AND q.approved) "
                   "OR q.role = 'manager2') AND ((q.reviewee = d.work_email AND q.reviewer = d.manager_email) "
                   "OR (q.reviewee = d.manager_email AND q.reviewer = d.work_email)))")
        with_self = "self" in types
        n_self = conn.execute(ins.format("SELECT %(cid)s::uuid, e, e, 'self', %(self_on)s FROM unnest(%(new)s::text[]) e"),
                              {**p, "self_on": with_self}).rowcount
        n_mgr = 0 if "manager" not in types else conn.execute(ins.format(
            "SELECT %(cid)s::uuid, d.work_email, d.manager_email, 'manager', true FROM directory d "
            "JOIN directory m ON m.work_email = d.manager_email AND m.work_email <> d.work_email "
            "WHERE d.work_email = ANY(%(new)s) AND NOT EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = %(cid)s "
            "AND p.reviewee = d.work_email AND p.role = 'manager') AND " + no_peer), p).rowcount
        n_rep = 0
        if "report" in types and "manager" not in types:  # no manager rows to mirror: straight from the directory
            n_rep = conn.execute(ins.format(
                "SELECT %(cid)s::uuid, d.manager_email, d.work_email, 'report', true FROM directory d "
                "WHERE d.manager_email <> d.work_email AND (d.manager_email = ANY(%(new)s) OR (d.work_email = ANY(%(new)s) "
                "AND EXISTS (SELECT 1 FROM participant s WHERE s.cycle_id = %(cid)s AND s.role = 'self' "
                "AND s.reviewee = d.manager_email))) "
                "AND EXISTS (SELECT 1 FROM participant s WHERE s.cycle_id = %(cid)s AND s.role = 'self' "
                "AND s.reviewee = d.manager_email) AND " + no_peer), p).rowcount
        elif "report" in types:
            n_rep = conn.execute(ins.format(
                "SELECT %(cid)s::uuid, p.reviewer, p.reviewee, 'report', true FROM participant p "
            "WHERE p.cycle_id = %(cid)s AND p.role = 'manager' "
            "AND (p.reviewer = ANY(%(new)s) OR p.reviewee = ANY(%(new)s)) "
            "AND EXISTS (SELECT 1 FROM participant s WHERE s.cycle_id = %(cid)s AND s.role = 'self' "
            "AND s.reviewee = p.reviewer) AND NOT EXISTS (SELECT 1 FROM participant q WHERE q.cycle_id = p.cycle_id "
            "AND q.role = 'manager2' AND q.reviewee = p.reviewer AND q.reviewer = p.reviewee)"), p).rowcount
        # direct reports with no manager row to mirror (not under review, or added without the manager form): they still
        # report on their reviewed manager, so the order in which groups are added changes nothing
        if "report" in types and "manager" in types:
            n_rep += conn.execute(ins.format(
            "SELECT %(cid)s::uuid, d.manager_email, d.work_email, 'report', true FROM directory d "
            "WHERE d.manager_email = ANY(%(new)s) AND d.manager_email <> d.work_email "
            "AND NOT EXISTS (SELECT 1 FROM participant s WHERE s.cycle_id = %(cid)s AND s.role = 'manager' "
            "AND s.reviewee = d.work_email) "
            "AND NOT EXISTS (SELECT 1 FROM participant r WHERE r.cycle_id = %(cid)s AND r.role = 'report' "
            "AND r.reviewer = d.work_email) AND " + no_peer), p).rowcount
        _audit(conn, cycle_id, actor, f"generated: {n_self if with_self else 0} self, {n_mgr} manager, {n_rep} report")
        skipped = 0 if "manager" not in types else conn.execute(
            "SELECT count(*)::integer AS n FROM directory d JOIN directory m ON m.work_email = d.manager_email "
            "AND m.work_email <> d.work_email WHERE d.work_email = ANY(%(new)s) AND NOT EXISTS (SELECT 1 FROM "
            "participant p WHERE p.cycle_id = %(cid)s AND p.reviewee = d.work_email AND p.role = 'manager')",
            p).fetchone()["n"]
        # peers of their last cycle, to confirm; a copy proposes after its own rows
        proposed = repo_nominate.prefill(conn, cycle_id, new, actor, real) if propose else 0
    return {"self": n_self, "manager": n_mgr, "report": n_rep, **({"skipped": skipped} if skipped else {}),
            **({"proposed": proposed} if proposed else {})}


def list_people(conn, cycle_id):
    """The step-3 table: every `self` person of the cycle, the manager now in force, the directory's manager (to show
    an override, C8) and the number of fixed rows."""
    return conn.execute(
        """SELECT d.work_email, d.display_name, d.department, d.manager_email AS directory_manager,
                  mp.reviewer AS manager, md.display_name AS manager_name, sp.reviewer AS second,
                  sd.display_name AS second_name, coalesce(rc.open_first, true) AS open_first,
                  coalesce(rc.open_second, false) AS open_second,
                  (SELECT count(*) FROM participant p WHERE p.cycle_id = s.cycle_id AND p.reviewee = s.reviewee
                    AND p.role = 'report')::integer AS reports
             FROM participant s JOIN directory d ON d.work_email = s.reviewee
             LEFT JOIN participant mp ON mp.cycle_id = s.cycle_id AND mp.reviewee = s.reviewee AND mp.role = 'manager'
             LEFT JOIN directory md ON md.work_email = mp.reviewer
             LEFT JOIN participant sp ON sp.cycle_id = s.cycle_id AND sp.reviewee = s.reviewee AND sp.role = 'manager2'
             LEFT JOIN directory sd ON sd.work_email = sp.reviewer
             LEFT JOIN manager_recipient_choice rc ON rc.cycle_id = s.cycle_id AND rc.reviewee = lower(s.reviewee)
            WHERE s.cycle_id = %s AND s.role = 'self' ORDER BY d.display_name, d.work_email""", (cycle_id,)).fetchall()


def count_people(conn, cycle_id) -> int:
    return conn.execute("SELECT count(*)::integer AS n FROM participant WHERE cycle_id = %s AND role = 'self'",
                        (cycle_id,)).fetchone()["n"]


def has_approved_peers(conn, cycle_id) -> bool:
    return conn.execute("SELECT 1 FROM participant WHERE cycle_id = %s AND role = 'peer' AND approved LIMIT 1",
                        (cycle_id,)).fetchone() is not None


def directory_options(conn):
    return conn.execute("SELECT work_email, display_name FROM directory ORDER BY display_name, work_email").fetchall()


def _as_stored(conn, cycle_id, reviewee) -> str | None:
    """The person under review as their rows spell the address: the screens send it in lower case."""
    row = conn.execute("SELECT reviewee FROM participant WHERE cycle_id = %s AND lower(reviewee) = lower(%s) AND role = 'self'",
                       (cycle_id, reviewee)).fetchone()
    return row["reviewee"] if row else None


def _directory_address(conn, email) -> str | None:
    row = conn.execute("SELECT work_email FROM directory WHERE lower(work_email) = lower(%s) ORDER BY work_email LIMIT 1",
                       (email,)).fetchone()
    return row["work_email"] if row else None


def set_manager(conn, cycle_id, reviewee, manager, actor) -> str:
    """C8: the manager of one person for this cycle only (the directory is untouched). `manager` '' = none. Replaces the
    `manager` row and the mirrored `report` row. Returns 'ok', 'not_draft', 'no_person' (reviewee has no `self` row)
    'bad_manager' (not in the directory, or the person themself) or 'peer_conflict' (W4: one of the two is already an
    approved peer of the other, so a manager/report row would put them in two groups)."""
    with conn.transaction():
        if not _is_draft(conn, cycle_id):
            return "not_draft"
        stored = _as_stored(conn, cycle_id, reviewee)
        if stored is None:
            return "no_person"
        reviewee = stored
        if manager:
            found = _directory_address(conn, manager)
            if found is None or found.lower() == reviewee.lower():
                return "bad_manager"
            manager = found
            if names_self(conn, actor, reviewee, manager):
                return "self_manager"
        if manager and conn.execute(
                "SELECT 1 FROM participant WHERE cycle_id = %s AND ((role = 'peer' AND approved) OR role = 'manager2') AND "
                "((lower(reviewee) = lower(%s) AND lower(reviewer) = lower(%s)) OR "
                "(lower(reviewee) = lower(%s) AND lower(reviewer) = lower(%s)))",
                (cycle_id, reviewee, manager, manager, reviewee)).fetchone() is not None:
            return "peer_conflict"
        for old in conn.execute("DELETE FROM participant WHERE cycle_id = %s AND reviewee = %s AND role = 'manager' "
                                "RETURNING reviewer", (cycle_id, reviewee)).fetchall():  # an old list may hold two
            conn.execute("DELETE FROM participant WHERE cycle_id = %s AND reviewer = %s AND reviewee = %s "
                         "AND role = 'report'", (cycle_id, reviewee, old["reviewer"]))
        if not manager:  # no second manager without a first
            conn.execute("DELETE FROM participant WHERE cycle_id = %s AND reviewee = %s AND role = 'manager2'",
                         (cycle_id, reviewee))
        if manager:
            conn.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved, set_by) "
                         "VALUES (%s, %s, %s, 'manager', true, %s) ON CONFLICT DO NOTHING",
                         (cycle_id, reviewee, manager, actor))
            # the mirrored report row only when the manager is under review too (a cycle may review chosen people)
            conn.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) "
                         "SELECT %s::uuid, %s::text, %s::text, 'report', true WHERE EXISTS (SELECT 1 FROM participant s "
                         "WHERE s.cycle_id = %s AND s.role = 'self' AND lower(s.reviewee) = lower(%s)) "
                         "ON CONFLICT DO NOTHING",
                         (cycle_id, manager, reviewee, cycle_id, manager))
        _audit(conn, cycle_id, actor, "manager changed" if manager else "manager removed")
    return "ok"


def names_self(conn, actor, reviewee, manager) -> bool:
    """0217: nobody writes themself in as the manager of a person whose directory manager they are not."""
    return conn.execute("SELECT names_self_as_manager(%s, %s, %s) AS yes", (actor, reviewee, manager)).fetchone()["yes"]


def set_second_manager(conn, cycle_id, reviewee, second, actor) -> str:
    """The second manager of one person, draft only; `second` '' = none. They answer as `manager2` and nothing else is
    added for them (no direct-report row). Returns 'ok', 'not_draft', 'no_person', 'no_manager' (there is no first one),
    'bad_manager' (not in the directory, or the person themself) or 'second_conflict' (already a reviewer of this person
    in another place, a proposal included, or the person is among their colleagues)."""
    with conn.transaction():
        if not _is_draft(conn, cycle_id):
            return "not_draft"
        stored = _as_stored(conn, cycle_id, reviewee)
        if stored is None:
            return "no_person"
        reviewee = stored
        if second:
            found = _directory_address(conn, second)
            if found is None or found.lower() == reviewee.lower():
                return "bad_manager"
            second = found
            if names_self(conn, actor, reviewee, second):
                return "self_manager"
            if conn.execute("SELECT 1 FROM participant WHERE cycle_id = %s AND reviewee = %s AND role = 'manager'",
                            (cycle_id, reviewee)).fetchone() is None:
                return "no_manager"
            if conn.execute(
                    "SELECT 1 FROM participant WHERE cycle_id = %s AND ((lower(reviewee) = lower(%s) AND "
                    "lower(reviewer) = lower(%s) AND role <> 'manager2') "
                    "OR (role = 'peer' AND lower(reviewee) = lower(%s) AND lower(reviewer) = lower(%s)))",
                    (cycle_id, reviewee, second, second, reviewee)).fetchone() is not None:
                return "second_conflict"
        old = conn.execute("DELETE FROM participant WHERE cycle_id = %s AND reviewee = %s AND role = 'manager2' "
                           "RETURNING reviewer", (cycle_id, reviewee)).fetchone()
        if second:
            conn.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved, set_by) "
                         "VALUES (%s, %s, %s, 'manager2', true, %s)", (cycle_id, reviewee, second, actor))
        if (old["reviewer"] if old else "") != second:  # another person: the tick was not given to them
            conn.execute("UPDATE manager_recipient_choice SET open_second = false WHERE cycle_id = %s AND reviewee = lower(%s)",
                         (cycle_id, reviewee))
        _audit(conn, cycle_id, actor, "second manager set" if second else "second manager removed")
    return "ok"


def set_recipients(conn, cycle_id, reviewee, first: bool, second: bool, actor) -> str:
    """Which managers of one person open the report: chosen in the draft, fixed at launch (0104)."""
    with conn.transaction():
        if not _is_draft(conn, cycle_id):
            return "not_draft"
        stored = _as_stored(conn, cycle_id, reviewee)
        if stored is None:
            return "no_person"
        reviewee = stored
        conn.execute(
            "INSERT INTO manager_recipient_choice (cycle_id, reviewee, open_first, open_second) VALUES (%s, lower(%s), %s, %s) "
            "ON CONFLICT (cycle_id, reviewee) DO UPDATE SET open_first = EXCLUDED.open_first, open_second = EXCLUDED.open_second",
            (cycle_id, reviewee, first, second))
        _audit(conn, cycle_id, actor, "report recipients changed")
    return "ok"


def guest_options(conn, cycle_id):
    """Directory people WITHOUT a `self` row in the cycle: the only candidates for "add a reviewer" (no outside address)."""
    return conn.execute(
        "SELECT lower(d.work_email) AS work_email, d.display_name FROM directory d WHERE NOT EXISTS "
        "(SELECT 1 FROM participant s WHERE s.cycle_id = %s AND s.role = 'self' AND lower(s.reviewee) = lower(d.work_email)) "
        "ORDER BY d.display_name, d.work_email", (cycle_id,)).fetchall()


def add_direct_report(conn, cycle_id, reviewee, reviewer, actor) -> str:
    """Draft only: a directory person as a direct report of one person of the cycle (under review or not). Refused for a
    pair that already has any row (W4: one person, one group). The codes of `add_extra_reviewer`."""
    with conn.transaction():
        if not _is_draft(conn, cycle_id):
            return "not_draft"
        stored = _as_stored(conn, cycle_id, reviewee)
        if stored is None:
            return "no_person"
        person = conn.execute("SELECT work_email FROM directory WHERE lower(work_email) = %s", (reviewer,)).fetchone()
        if person is None or reviewer == stored.lower():
            return "bad_reviewer"
        if not conn.execute(
                "INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) SELECT %(c)s, %(rv)s, %(rr)s, "
                "'report', true WHERE NOT EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = %(c)s "
                "AND lower(p.reviewee) = lower(%(rv)s) AND lower(p.reviewer) = lower(%(rr)s))",
                {"c": cycle_id, "rv": stored, "rr": person["work_email"]}).rowcount:
            return "refused"
        _audit(conn, cycle_id, actor, "direct report added")
    return "ok"


def set_late_approver(conn, cycle_id, email: str | None) -> None:
    """0260: one more person who may approve colleagues added after the launch. Only a 360 draft changes."""
    conn.execute("UPDATE cycle SET late_approver = %s WHERE id = %s AND kind = '360' AND status = 'draft'",
                 (email, cycle_id))


def add_extra_reviewer(conn, cycle_id, reviewee, reviewer, actor, max_peers) -> str:
    """Draft only: a directory person who is not in the generated set (no `self` row) becomes an approved peer
    reviewer of one person of the cycle. Same peer rules as a nomination (cap, W4 no manager/report overlap).
    'ok' | 'not_draft' | 'no_person' (reviewee has no self row) | 'bad_reviewer' (not in the directory, or already
    in the generated set) | 'refused' (cap reached, duplicate, or W4)."""
    with conn.transaction():
        if not _is_draft(conn, cycle_id):
            return "not_draft"
        if conn.execute("SELECT 1 FROM participant WHERE cycle_id = %s AND role = 'self' AND lower(reviewee) = %s",
                        (cycle_id, reviewee)).fetchone() is None:
            return "no_person"
        if conn.execute(
                "SELECT 1 FROM directory d WHERE lower(d.work_email) = %(rr)s AND NOT EXISTS (SELECT 1 FROM participant s "
                "WHERE s.cycle_id = %(cid)s AND s.role = 'self' AND lower(s.reviewee) = %(rr)s)",
                {"rr": reviewer, "cid": cycle_id}).fetchone() is None:
            return "bad_reviewer"
        if not repo_nominate.add_peer(conn, cycle_id, reviewee, reviewer, actor, True, max_peers):
            return "refused"
        _audit(conn, cycle_id, actor, "extra reviewer added")
    return "ok"


def get_questions(conn, cycle_id, role=None):
    """The form's questions in order; with `role`, only those put to that role (0065), each in that role's wording
    (0075; none = the common text). Questions of one competency stand together (core/competency.py)."""
    return competency.ordered(conn.execute(
        "SELECT question_id, COALESCE(CASE %s::text WHEN 'self' THEN text_self WHEN 'manager' THEN text_manager "
        "WHEN 'report' THEN text_report END, text) AS text, has_comment, title, note, scored, competency, required "
        "FROM cycle_question WHERE cycle_id = %s AND (%s::text IS NULL OR %s = ANY(roles)) ORDER BY position",
        (key_role(role) if role else role, cycle_id, role, key_role(role) if role else role)).fetchall())


def save_draft(conn, cycle_id, name, manager_report_view, hr_sees_comments, closes_at, questions,
               ai_paraphrase=False, free_text=False, reviewer_mode="employee",
               report_access_level="share", cycle_type=None, peer_approver=None, question_roles=None,
               extras=None, intro=None, reminder_days=None, reminder_plan=None) -> bool:
    """Replace name, settings, the closing time (None = not set) and the whole ordered question list of a DRAFT
    cycle in one transaction.
    `questions` = [(text, has_comment), ...] in display order; `question_roles` = the role list of each, in the same
    order (None = every role answers every question). `extras` = a dict per question, same order, with any of
    title, note, text_self, text_manager, text_report, scored (0075), competency, required (0093). `intro` =
    the text before the first question (0089; None = keep it). `reminder_days` = the reminder schedule (0092; None = keep it), `reminder_plan`
    = {column: on} of the three switches beside it (0140; None = keep them). False = no such cycle or
    not a draft."""
    if any(not text.strip() for text, _ in questions):
        raise ValueError("a question needs text")
    with conn.transaction():
        row = conn.execute("SELECT status FROM cycle WHERE id = %s FOR UPDATE", (cycle_id,)).fetchone()
        if row is None or row["status"] != "draft":
            return False
        conn.execute(
            "UPDATE cycle SET name = %s, manager_report_view = %s, hr_sees_comments = %s, closes_at = %s, "
            "ai_paraphrase = %s, free_text = %s, reviewer_mode = %s, report_access_level = %s, "
            "cycle_type = %s, peer_approver = %s, peers_open = peers_open AND %s <> 'admin', intro = COALESCE(%s, intro), "  # 0083
            "reminder_days = COALESCE(%s::smallint[], reminder_days) WHERE id = %s",
            (name, manager_report_view, hr_sees_comments, closes_at, ai_paraphrase, free_text, reviewer_mode,
             report_access_level, cycle_type, peer_approver, reviewer_mode, intro,
             None if reminder_days is None else list(reminder_days), cycle_id),
        )
        if reminder_plan is not None:
            conn.execute("UPDATE cycle SET reminder_middle = %s, reminder_after = %s, reminder_admins = %s WHERE id = %s",
                         (*(reminder_plan[k] for k in ("reminder_middle", "reminder_after", "reminder_admins")), cycle_id))
            if "low_letter" in reminder_plan:  # 0190: the letter to managers when few forms are filled in
                conn.execute("UPDATE cycle SET low_letter = %s WHERE id = %s", (reminder_plan["low_letter"], cycle_id))
        conn.execute("DELETE FROM cycle_question WHERE cycle_id = %s", (cycle_id,))
        for pos, (text, has_comment) in enumerate(questions, start=1):
            conn.execute(
                "INSERT INTO cycle_question (cycle_id, position, question_id, text, has_comment) "
                "VALUES (%s, %s, %s, %s, %s)",
                (cycle_id, pos, f"q{pos}", text, has_comment),
            )
            if question_roles is not None:  # else the column default: all four
                conn.execute("UPDATE cycle_question SET roles = %s WHERE cycle_id = %s AND position = %s",
                             (list(question_roles[pos - 1]), cycle_id, pos))
            if extras is not None:
                e = extras[pos - 1]
                conn.execute(
                    "UPDATE cycle_question SET title = %s, note = %s, text_self = %s, text_manager = %s, "
                    "text_report = %s, scored = %s, has_comment = %s, competency = %s, required = %s "
                    "WHERE cycle_id = %s AND position = %s",
                    (e.get("title"), e.get("note"), e.get("text_self"), e.get("text_manager"), e.get("text_report"),
                     e.get("scored", True), has_comment, e.get("competency"), e.get("required", False), cycle_id, pos))
    return True


def close_cycle(conn, cycle_id) -> bool:
    """C11 / C5: launched -> closed and the cycle's signing private keys deleted in one transaction (as surveys_web,
    the same two statements as veilback/jobs/lifecycle.close_cycle; W1 keeps veilback.web from importing jobs).
    False = the cycle was not launched; nothing changed."""
    with conn.transaction():
        db_guard.take_transition_lock(conn)
        moved = conn.execute("UPDATE cycle SET status = 'closed' WHERE id = %s AND status = 'launched'",
                             (cycle_id,)).rowcount
        if moved != 1:
            return False
        conn.execute("UPDATE cycle_role_key SET sign_private_key_enc = NULL WHERE cycle_id = %s", (cycle_id,))
    return True


def request_close_notice(conn, cycle_id, actor) -> bool:
    """X10: ask the sender for the all-participants "closed" mail of a closed/released cycle (a hand close before
    closes_at, or a cycle without closes_at, has no timestamp the automatic path can key on). Once per cycle: a repeat
    click is a no-op and writes no second audit row. False = already requested. Nothing is sent here, nothing counted."""
    with conn.transaction():
        queued = conn.execute(
            "INSERT INTO notify_close_request (cycle_id, requested_by) SELECT id, %s FROM cycle "
            "WHERE id = %s AND status IN ('closed', 'released') ON CONFLICT DO NOTHING", (actor, cycle_id)).rowcount
        if queued:
            conn.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, 'notify', %s, %s)",
                         (cycle_id, actor, "closed: queued on request"))
    return bool(queued)
