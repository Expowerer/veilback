"""SQL of «Копіювати цикл» and «Завантажити питання». Runs as `surveys_web`. A copy is a new DRAFT; only the columns
named here travel. Nothing about answers, keys, counts, dates, reports, audit or the launch is ever read."""
from veilback.core import question_file
from veilback.i18n import tr
from veilback.web import repo_cycles

OPEN_NEEDS_TEXT = ("Є відкрите питання, на яке відповідають лише текстом. Спершу увімкніть «Вільний текст (коментарі)» "
                   "у налаштуваннях циклу.")
PEOPLE = ("none", "reviewed", "peers")  # default first

# Every column of the three setup tables is in exactly one list: a new column fails a test until somebody decides.
COPIED = {
    "cycle": ("manager_report_view", "hr_sees_comments", "ai_paraphrase", "free_text", "reviewer_mode",
              "report_access_level", "cycle_type", "peer_approver", "intro",
              "reminder_days", "report_blocks"),
    "cycle_question": ("position", "question_id", "text", "has_comment", "roles", "title", "note", "text_self", "text_manager",
                       "text_report", "scored", "competency", "required"),
    "participant": ("reviewee", "reviewer", "role", "approved", "nominated_by"),
}
NOT_COPIED = {
    # id, name, kind and status are the new draft's own; the rest belongs to the source run
    "cycle": ("id", "name", "kind", "status", "launched_at", "closes_at", "test_keys", "real_run",
              "share_announced",  # a new draft: true by default (0079)
              "peers_open",  # a new draft starts closed to people (0083)
              "archived_at",
              "recipients_fixed",  # set by the launch (0104)
              "assistant_access"),  # opened by a decision for each cycle: a copy starts off
    "cycle_question": ("cycle_id",),
    "participant": ("declined", "cycle_id", "done"),
}

_APPROVER_HERE = "EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = lower(c.peer_approver))"


def copy_cycle(conn, source_id, name, people, actor, max_peers, ai_allowed) -> dict | None:
    """One transaction. None = no such 360 cycle. `people`: 'none' | 'reviewed' (the same reviewed people with their self,
    manager and direct-report rows as the source has them) | 'peers' (also their approved colleagues). Whoever is not in
    the directory is left out and counted (`left_behind` names them).
    An approver who left the directory turns the mode to 'admin', the one mode that lets nobody else decide.
    Returns {id, people, gone, peers, skipped_peers, skipped_reviewers, approver_gone}."""
    with conn.transaction():
        src = conn.execute("SELECT reviewer_mode FROM cycle WHERE id = %s AND kind = '360' FOR SHARE",
                           (source_id,)).fetchone()
        if src is None:
            return None
        cols = ", ".join(COPIED["cycle"])
        new = conn.execute(
            f"""INSERT INTO cycle (name, {cols})
                SELECT %(name)s, c.manager_report_view, c.hr_sees_comments,
                       c.ai_paraphrase AND c.free_text AND %(ai)s, c.free_text,
                       CASE WHEN c.reviewer_mode = 'approver' AND NOT {_APPROVER_HERE} THEN 'admin'
                            ELSE c.reviewer_mode END,
                       c.report_access_level, c.cycle_type,
                       CASE WHEN c.reviewer_mode = 'approver' AND {_APPROVER_HERE} THEN c.peer_approver END,
                       c.intro, c.reminder_days, c.report_blocks
                  FROM cycle c WHERE c.id = %(src)s
                RETURNING id, reviewer_mode""", {"name": name, "ai": bool(ai_allowed), "src": source_id}).fetchone()
        cid = new["id"]
        qcols = ", ".join(COPIED["cycle_question"])
        conn.execute(f"INSERT INTO cycle_question (cycle_id, {qcols}) SELECT %s, {qcols} FROM cycle_question "
                     "WHERE cycle_id = %s", (cid, source_id))
        result = {"id": cid, "people": 0, "gone": 0, "peers": 0, "skipped_peers": 0, "skipped_reviewers": 0,
                  "approver_gone": src["reviewer_mode"] == "approver" and new["reviewer_mode"] != "approver"}
        if people in ("reviewed", "peers"):
            _copy_people(conn, source_id, cid, people == "peers", actor, max_peers, result)
    return result


def _source_rows(conn, source_id, with_peers):
    """The source's participant rows that a copy takes, each with today's directory address of both people (None =
    not in the directory). A pick that was never approved does not travel."""
    return conn.execute(
        """SELECT lower(p.reviewee) AS reviewee, lower(p.reviewer) AS reviewer, p.role, p.approved,
                  e.work_email AS reviewee_here, r.work_email AS reviewer_here, n.work_email AS nominator,
                  EXISTS (SELECT 1 FROM external_reviewer x
                           WHERE x.cycle_id = p.cycle_id AND x.email = lower(p.reviewer)) AS outside
             FROM participant p
             LEFT JOIN directory e ON lower(e.work_email) = lower(p.reviewee)
             LEFT JOIN directory r ON lower(r.work_email) = lower(p.reviewer)
             LEFT JOIN directory n ON lower(n.work_email) = lower(p.nominated_by)
            WHERE p.cycle_id = %s AND (p.role <> 'peer' OR (p.approved AND %s))
            ORDER BY 1, 3, 2""", (source_id, with_peers)).fetchall()


def left_behind(conn, source_id, with_peers) -> dict:
    """Who a copy of the people leaves out, to be named on the screen: {"people": reviewed people who are gone,
    "reviewers": rows of a kept person whose reviewer is gone}."""
    rows = _source_rows(conn, source_id, with_peers)
    return {"people": [r["reviewee"] for r in rows if r["role"] == "self" and r["reviewee_here"] is None],
            "reviewers": [r for r in rows if r["reviewee_here"] is not None and r["reviewer_here"] is None]}


def _copy_people(conn, source_id, cid, with_peers, actor, max_peers, result):
    """The rows as they are in the source: a manager changed by hand stays, a removed row does not come back. Only
    today's directory limits them."""
    managed, extra = set(), []  # one manager per person: a second row in the source is not copied
    for r in _source_rows(conn, source_id, with_peers):
        if r["role"] == "manager" and r["reviewee_here"] is not None and r["reviewer_here"] is not None:
            if r["reviewee_here"] in managed:
                extra.append((r["reviewee_here"], r["reviewer_here"]))
                result["skipped_reviewers"] += 1
                continue
            managed.add(r["reviewee_here"])
        if r["reviewee_here"] is None:
            result["gone"] += r["role"] == "self"
        elif r["reviewer_here"] is None:
            result["skipped_peers" if r["role"] == "peer" else "skipped_reviewers"] += 1
        else:
            conn.execute(
                "INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved, nominated_by) "
                "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                (cid, r["reviewee_here"], r["reviewer_here"], r["role"], r["approved"],
                 (r["nominator"] or actor) if r["role"] == "peer" else None))
            result["people"] += r["role"] == "self"
            result["peers"] += r["role"] == "peer"
    for reviewee, manager in extra:  # the direct-report row that mirrored the skipped manager
        conn.execute("DELETE FROM participant WHERE cycle_id = %s AND reviewee = %s AND reviewer = %s AND role = 'report'",
                     (cid, manager, reviewee))
    conn.execute("DELETE FROM participant p WHERE p.cycle_id = %s AND p.role = 'manager2' AND NOT EXISTS "
                 "(SELECT 1 FROM participant m WHERE m.cycle_id = p.cycle_id AND m.reviewee = p.reviewee "
                 "AND m.role = 'manager')", (cid,))  # the first manager left: no second one without a first
    # who opens the reports (0104), for the people who came over
    conn.execute("INSERT INTO manager_recipient_choice (cycle_id, reviewee, open_first, open_second) "
                 "SELECT %(new)s, x.reviewee, x.open_first, x.open_second FROM manager_recipient_choice x "
                 "WHERE x.cycle_id = %(src)s AND EXISTS (SELECT 1 FROM participant s WHERE s.cycle_id = %(new)s "
                 "AND s.role = 'self' AND lower(s.reviewee) = x.reviewee)", {"new": cid, "src": source_id})
    conn.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, 'participants', %s, %s)",
                 (cid, actor, (f"copied: {result['people']} people, {result['gone']} left, {result['peers']} peers, "
                               f"{result['skipped_peers']} peers skipped, "
                               f"{result['skipped_reviewers']} other reviewers skipped")[:200]))


def add_questions(conn, cycle_id, items, check, enable_text=False) -> tuple[str, str | None]:
    """Append to the question list of a DRAFT cycle in one transaction. `check(all_rows)` sees the combined list and
    returns a refusal or None. `enable_text` switches the cycle's free text on, only if the questions are added and
    one of them needs it. Returns ('ok', None) | ('not_draft', None) | ('refused', message)."""
    with conn.transaction():
        row = conn.execute("SELECT status, free_text FROM cycle WHERE id = %s FOR UPDATE", (cycle_id,)).fetchone()
        if row is None or row["status"] != "draft":
            return "not_draft", None
        old = repo_cycles.list_questions(conn, cycle_id)
        switch = bool(enable_text) and not row["free_text"] and any(q["has_comment"] for q in items)
        free_text = row["free_text"] or switch
        if not free_text and any(not q.get("scored", True) for q in items):
            return "refused", tr(OPEN_NEEDS_TEXT)
        new = [{**q, "has_comment": q["has_comment"] and free_text} for q in items]
        if refusal := check([*old, *new]):
            return "refused", refusal
        if switch:
            conn.execute("UPDATE cycle SET free_text = true WHERE id = %s", (cycle_id,))
        start = max((q["position"] for q in old), default=0)
        for pos, q in enumerate(new, start + 1):
            conn.execute("INSERT INTO cycle_question (cycle_id, position, question_id, text, has_comment, roles, title, "
                         "note, text_self, text_manager, text_report, scored, competency, required) "
                         "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                         (cycle_id, pos, f"q{pos}", q["text"], q["has_comment"], list(q["roles"]), q.get("title"),
                          q.get("note"), q.get("text_self"), q.get("text_manager"), q.get("text_report"),
                          q.get("scored", True), q.get("competency"), q.get("required", False)))
    return "ok", None


def list_templates(conn) -> list:
    return conn.execute("SELECT id, name, questions, created_at FROM form_template ORDER BY name").fetchall()


def save_template(conn, cycle_id, name, actor, check) -> tuple[str, str | None]:
    """The cycle's questions under a name, as the question export. `check(rows)` is the rule a new draft has to pass.
    Returns ('ok', None) | ('refused', message) | ('name_taken', None)."""
    rows = repo_cycles.list_questions(conn, cycle_id)
    if not rows:
        return "refused", tr("У цьому циклі ще немає запитань.")
    body = question_file.dump_json(rows)
    # what is saved has to load again: an old or half-filled draft is refused here, not at the next use
    items, errors = question_file.parse_json(body)
    if refusal := errors[0] if errors else check(items):
        return "refused", refusal
    saved = conn.execute("INSERT INTO form_template (name, questions, created_by) VALUES (%s, %s, %s) "
                         "ON CONFLICT (name) DO NOTHING RETURNING id", (name, body, actor)).fetchone()
    return ("ok", None) if saved else ("name_taken", None)


class _Refused(Exception):
    pass


def create_from_template(conn, template_id, name, check) -> tuple[str, object]:
    """A new draft with the template's questions, in one transaction. The free text is switched on when a question
    needs it. Returns ('ok', cycle id) | ('gone', None) | ('refused', message)."""
    try:
        with conn.transaction():
            row = conn.execute("SELECT questions FROM form_template WHERE id = %s", (template_id,)).fetchone()
            if row is None:
                return "gone", None
            items, errors = question_file.parse_json(row["questions"])
            if errors:
                raise _Refused(errors[0])
            cycle_id = repo_cycles.create_draft(conn, name)
            result, refusal = add_questions(conn, cycle_id, items, check, enable_text=True)
            if result != "ok":
                raise _Refused(refusal)
    except _Refused as e:  # the draft is rolled back with it
        return "refused", e.args[0]
    return "ok", cycle_id


def delete_template(conn, template_id) -> None:
    conn.execute("DELETE FROM form_template WHERE id = %s", (template_id,))
