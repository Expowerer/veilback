"""SQL of the cycle-setup screen (RULES C1-C3). Runs as `surveys_web`. Every write is guarded by the cycle's
status: only a draft changes (C1), and the database refuses question changes on any other status too."""
from veilback.core import db_guard
from veilback.web import repo_nominate


def list_cycles(conn):
    return conn.execute(
        """SELECT c.id, c.name, c.status, c.kind, c.real_run, c.manager_report_view, c.hr_sees_comments, c.cycle_type,
                  (SELECT count(*) FROM cycle_question q WHERE q.cycle_id = c.id)::integer AS question_count
             FROM cycle c WHERE c.kind = '360' ORDER BY c.name, c.id"""  # pulse waves live on the pulse pages only
    ).fetchall()


def create_draft(conn, name) -> str:
    """A new draft with the column defaults (R2: summary, R3: HR without comments)."""
    return conn.execute("INSERT INTO cycle (name) VALUES (%s) RETURNING id", (name,)).fetchone()["id"]


def get_cycle(conn, cycle_id):
    return conn.execute(
        "SELECT id, name, status, kind, real_run, manager_report_view, hr_sees_comments, ai_paraphrase, free_text, closes_at, "
        "reviewer_mode, report_access_level, test_keys, cycle_type, peer_approver FROM cycle WHERE id = %s",
        (cycle_id,)
    ).fetchone()


def list_questions(conn, cycle_id):
    return conn.execute(
        "SELECT position, text, has_comment, roles, title, note, text_self, text_manager, text_report, scored "
        "FROM cycle_question WHERE cycle_id = %s ORDER BY position", (cycle_id,)
    ).fetchall()


def _is_draft(conn, cycle_id) -> bool:
    row = conn.execute("SELECT status FROM cycle WHERE id = %s FOR UPDATE", (cycle_id,)).fetchone()
    return row is not None and row["status"] == "draft"


def _audit(conn, cycle_id, actor, detail):
    conn.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, 'participants', %s, %s)",
                 (cycle_id, actor, detail[:200]))


def generate_participants(conn, cycle_id, actor) -> dict | None:
    """C6/C7: add the fixed rows from the directory of a DRAFT cycle: `self` for everyone, `manager` (reviewer = the
    person's manager) and the mirrored `report` row (reviewer = the person, reviewee = the manager). Only inserts:
    a manager already set for a person (e.g. a per-cycle override, C8) stays. Peers are not touched (nomination).
    W4: a pair where one is already an approved peer of the other gets no manager/report rows (counted in `skipped`).
    None = no such cycle or not a draft; else the counts of rows added."""
    with conn.transaction():
        if not _is_draft(conn, cycle_id):
            return None
        ins = ("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) {} ON CONFLICT DO NOTHING")
        n_self = conn.execute(ins.format("SELECT %s::uuid, work_email, work_email, 'self', true FROM directory"),
                              (cycle_id,)).rowcount
        n_mgr = conn.execute(
            ins.format("SELECT %s::uuid, d.work_email, d.manager_email, 'manager', true FROM directory d "
                       "JOIN directory m ON m.work_email = d.manager_email AND m.work_email <> d.work_email "
                       "WHERE NOT EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = %s "
                       "AND p.reviewee = d.work_email AND p.role = 'manager') "
                       "AND NOT EXISTS (SELECT 1 FROM participant q WHERE q.cycle_id = %s AND q.role = 'peer' "
                       "AND q.approved AND ((q.reviewee = d.work_email AND q.reviewer = d.manager_email) "
                       "OR (q.reviewee = d.manager_email AND q.reviewer = d.work_email)))"),
            (cycle_id, cycle_id, cycle_id)).rowcount
        n_rep = conn.execute(
            ins.format("SELECT %s::uuid, p.reviewer, p.reviewee, 'report', true FROM participant p "
                       "WHERE p.cycle_id = %s AND p.role = 'manager'"), (cycle_id, cycle_id)).rowcount
        _audit(conn, cycle_id, actor, f"generated: {n_self} self, {n_mgr} manager, {n_rep} report")
        skipped = conn.execute(
            "SELECT count(*)::integer AS n FROM directory d JOIN directory m ON m.work_email = d.manager_email "
            "AND m.work_email <> d.work_email WHERE NOT EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = %s "
            "AND p.reviewee = d.work_email AND p.role = 'manager')", (cycle_id,)).fetchone()["n"]
    return {"self": n_self, "manager": n_mgr, "report": n_rep, **({"skipped": skipped} if skipped else {})}


def list_people(conn, cycle_id):
    """The step-3 table: every `self` person of the cycle, the manager now in force, the directory's manager (to show
    an override, C8) and the number of fixed rows."""
    return conn.execute(
        """SELECT d.work_email, d.display_name, d.department, d.manager_email AS directory_manager,
                  mp.reviewer AS manager, md.display_name AS manager_name,
                  (SELECT count(*) FROM participant p WHERE p.cycle_id = s.cycle_id AND p.reviewee = s.reviewee
                    AND p.role = 'report')::integer AS reports
             FROM participant s JOIN directory d ON d.work_email = s.reviewee
             LEFT JOIN participant mp ON mp.cycle_id = s.cycle_id AND mp.reviewee = s.reviewee AND mp.role = 'manager'
             LEFT JOIN directory md ON md.work_email = mp.reviewer
            WHERE s.cycle_id = %s AND s.role = 'self' ORDER BY d.display_name, d.work_email""", (cycle_id,)).fetchall()


def count_people(conn, cycle_id) -> int:
    return conn.execute("SELECT count(*)::integer AS n FROM participant WHERE cycle_id = %s AND role = 'self'",
                        (cycle_id,)).fetchone()["n"]


def has_approved_peers(conn, cycle_id) -> bool:
    return conn.execute("SELECT 1 FROM participant WHERE cycle_id = %s AND role = 'peer' AND approved LIMIT 1",
                        (cycle_id,)).fetchone() is not None


def directory_options(conn):
    return conn.execute("SELECT work_email, display_name FROM directory ORDER BY display_name, work_email").fetchall()


def set_manager(conn, cycle_id, reviewee, manager, actor) -> str:
    """C8: the manager of one person for this cycle only (the directory is untouched). `manager` '' = none. Replaces the
    `manager` row and the mirrored `report` row. Returns 'ok', 'not_draft', 'no_person' (reviewee has no `self` row)
    'bad_manager' (not in the directory, or the person themself) or 'peer_conflict' (W4: one of the two is already an
    approved peer of the other, so a manager/report row would put them in two groups)."""
    with conn.transaction():
        if not _is_draft(conn, cycle_id):
            return "not_draft"
        if conn.execute("SELECT 1 FROM participant WHERE cycle_id = %s AND reviewee = %s AND role = 'self'",
                        (cycle_id, reviewee)).fetchone() is None:
            return "no_person"
        if manager and (manager == reviewee or conn.execute(
                "SELECT 1 FROM directory WHERE work_email = %s", (manager,)).fetchone() is None):
            return "bad_manager"
        if manager and conn.execute(
                "SELECT 1 FROM participant WHERE cycle_id = %s AND role = 'peer' AND approved AND "
                "((reviewee = %s AND reviewer = %s) OR (reviewee = %s AND reviewer = %s))",
                (cycle_id, reviewee, manager, manager, reviewee)).fetchone() is not None:
            return "peer_conflict"
        old = conn.execute("DELETE FROM participant WHERE cycle_id = %s AND reviewee = %s AND role = 'manager' "
                           "RETURNING reviewer", (cycle_id, reviewee)).fetchone()
        if old:
            conn.execute("DELETE FROM participant WHERE cycle_id = %s AND reviewer = %s AND reviewee = %s "
                         "AND role = 'report'", (cycle_id, reviewee, old["reviewer"]))
        if manager:
            for rv, re_, role in ((manager, reviewee, "manager"), (reviewee, manager, "report")):
                conn.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) "
                             "VALUES (%s, %s, %s, %s, true) ON CONFLICT DO NOTHING", (cycle_id, re_, rv, role))
        _audit(conn, cycle_id, actor, "manager changed" if manager else "manager removed")
    return "ok"


def guest_options(conn, cycle_id):
    """Directory people WITHOUT a `self` row in the cycle: the only candidates for "add a reviewer" (no outside address)."""
    return conn.execute(
        "SELECT lower(d.work_email) AS work_email, d.display_name FROM directory d WHERE NOT EXISTS "
        "(SELECT 1 FROM participant s WHERE s.cycle_id = %s AND s.role = 'self' AND lower(s.reviewee) = lower(d.work_email)) "
        "ORDER BY d.display_name, d.work_email", (cycle_id,)).fetchall()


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
    (0075; none = the common text)."""
    return conn.execute(
        "SELECT question_id, COALESCE(CASE %s::text WHEN 'self' THEN text_self WHEN 'manager' THEN text_manager "
        "WHEN 'report' THEN text_report END, text) AS text, has_comment, title, note, scored FROM cycle_question "
        "WHERE cycle_id = %s AND (%s::text IS NULL OR %s = ANY(roles)) ORDER BY position", (role, cycle_id, role, role)
    ).fetchall()


def save_draft(conn, cycle_id, name, manager_report_view, hr_sees_comments, closes_at, questions,
               ai_paraphrase=False, free_text=False, reviewer_mode="employee",
               report_access_level="share", cycle_type=None, peer_approver=None, question_roles=None,
               extras=None) -> bool:
    """Replace name, settings, the closing time (None = not set) and the whole ordered question list of a DRAFT
    cycle in one transaction.
    `questions` = [(text, has_comment), ...] in display order; `question_roles` = the role list of each, in the same
    order (None = every role answers every question). `extras` = a dict per question, same order, with any of
    title, note, text_self, text_manager, text_report, scored (0075). False = no such cycle or not a draft."""
    if any(not text.strip() for text, _ in questions):
        raise ValueError("a question needs text")
    with conn.transaction():
        row = conn.execute("SELECT status FROM cycle WHERE id = %s FOR UPDATE", (cycle_id,)).fetchone()
        if row is None or row["status"] != "draft":
            return False
        conn.execute(
            "UPDATE cycle SET name = %s, manager_report_view = %s, hr_sees_comments = %s, closes_at = %s, "
            "ai_paraphrase = %s, free_text = %s, reviewer_mode = %s, report_access_level = %s, "
            "cycle_type = %s, peer_approver = %s WHERE id = %s",
            (name, manager_report_view, hr_sees_comments, closes_at, ai_paraphrase, free_text, reviewer_mode,
             report_access_level, cycle_type, peer_approver, cycle_id),
        )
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
                    "text_report = %s, scored = %s, has_comment = %s WHERE cycle_id = %s AND position = %s",
                    (e.get("title"), e.get("note"), e.get("text_self"), e.get("text_manager"), e.get("text_report"),
                     e.get("scored", True), has_comment, cycle_id, pos))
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
