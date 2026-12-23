"""SQL of «Копіювати цикл» and «Завантажити питання». Runs as `surveys_web`. A copy is a new DRAFT; only the columns
named here travel. Nothing about answers, keys, counts, dates, reports, audit or the launch is ever read."""
from veilback.i18n import tr
from veilback.web import repo_cycles, repo_nominate

OPEN_NEEDS_TEXT = ("Є відкрите питання, на яке відповідають лише текстом. Спершу увімкніть «Вільний текст (коментарі)» "
                   "у налаштуваннях циклу.")
PEOPLE = ("none", "reviewed", "peers")  # default first

# Every column of the three setup tables is in exactly one list: a new column fails a test until somebody decides.
COPIED = {
    "cycle": ("manager_report_view", "hr_sees_comments", "ai_paraphrase", "free_text", "reviewer_mode",
              "report_access_level", "cycle_type", "peer_approver", "intro",
              "reminder_days"),
    "cycle_question": ("position", "question_id", "text", "has_comment", "roles", "title", "note", "text_self", "text_manager",
                       "text_report", "scored", "competency", "required"),
    "participant": ("reviewee", "reviewer", "role", "approved", "nominated_by"),
}
NOT_COPIED = {
    # id, name, kind and status are the new draft's own; the rest belongs to the source run
    "cycle": ("id", "name", "kind", "status", "launched_at", "closes_at", "test_keys", "real_run",
              "share_announced",  # a new draft: true by default (0079)
              "peers_open",  # a new draft starts closed to people (0083)
              "archived_at"),
    "cycle_question": ("cycle_id",),
    "participant": ("cycle_id", "done"),
}

_APPROVER_HERE = "EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = lower(c.peer_approver))"


def copy_cycle(conn, source_id, name, people, actor, max_peers, ai_allowed) -> dict | None:
    """One transaction. None = no such 360 cycle. `people`: 'none' | 'reviewed' (the same reviewed people, their self,
    manager and direct-report rows made anew from today's directory) | 'peers' (also their approved colleagues).
    An approver who left the directory turns the mode to 'admin', the one mode that lets nobody else decide.
    Returns {id, people, gone, peers, skipped_peers, approver_gone}."""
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
                       c.intro, c.reminder_days
                  FROM cycle c WHERE c.id = %(src)s
                RETURNING id, reviewer_mode""", {"name": name, "ai": bool(ai_allowed), "src": source_id}).fetchone()
        cid = new["id"]
        qcols = ", ".join(COPIED["cycle_question"])
        conn.execute(f"INSERT INTO cycle_question (cycle_id, {qcols}) SELECT %s, {qcols} FROM cycle_question "
                     "WHERE cycle_id = %s", (cid, source_id))
        result = {"id": cid, "people": 0, "gone": 0, "peers": 0, "skipped_peers": 0,
                  "approver_gone": src["reviewer_mode"] == "approver" and new["reviewer_mode"] != "approver"}
        if people in ("reviewed", "peers"):
            _copy_people(conn, source_id, cid, people == "peers", actor, max_peers, result)
    return result


def _copy_people(conn, source_id, cid, with_peers, actor, max_peers, result):
    rows = conn.execute(
        """SELECT DISTINCT lower(p.reviewee) AS email, d.work_email
             FROM participant p LEFT JOIN directory d ON lower(d.work_email) = lower(p.reviewee)
            WHERE p.cycle_id = %s AND p.role = 'self'""", (source_id,)).fetchall()
    chosen = [r["email"] for r in rows if r["work_email"] is not None]
    result["people"], result["gone"] = len(chosen), len(rows) - len(chosen)
    ins = "INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) {} ON CONFLICT DO NOTHING"
    params = (cid, chosen)
    conn.execute(ins.format("SELECT %s::uuid, work_email, work_email, 'self', true FROM directory "
                            "WHERE lower(work_email) = ANY(%s)"), params)
    conn.execute(ins.format(
        "SELECT %s::uuid, d.work_email, d.manager_email, 'manager', true FROM directory d "
        "JOIN directory m ON m.work_email = d.manager_email AND m.work_email <> d.work_email "
        "WHERE lower(d.work_email) = ANY(%s)"), params)
    conn.execute(ins.format(  # about a chosen person: every directory person who reports to them
        "SELECT %s::uuid, m.work_email, d.work_email, 'report', true FROM directory d "
        "JOIN directory m ON m.work_email = d.manager_email AND m.work_email <> d.work_email "
        "WHERE lower(m.work_email) = ANY(%s)"), params)
    if with_peers:
        peers = conn.execute(
            """SELECT lower(p.reviewee) AS reviewee, lower(p.reviewer) AS reviewer, d.work_email AS here,
                      n.work_email AS nominator
                 FROM participant p LEFT JOIN directory d ON lower(d.work_email) = lower(p.reviewer)
                 LEFT JOIN directory n ON lower(n.work_email) = lower(p.nominated_by)
                WHERE p.cycle_id = %s AND p.role = 'peer' AND p.approved ORDER BY 1, 2""", (source_id,)).fetchall()
        for p in peers:
            # add_peer keeps the rules of a nomination: a reviewed person, the cap, no manager/report overlap (W4)
            if p["here"] is not None and repo_nominate.add_peer(
                    conn, cid, p["reviewee"], p["reviewer"], p["nominator"] or actor, True, max_peers):
                result["peers"] += 1
            else:
                result["skipped_peers"] += 1
    conn.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, 'participants', %s, %s)",
                 (cid, actor, (f"copied: {result['people']} people, {result['gone']} left, {result['peers']} peers, "
                               f"{result['skipped_peers']} peers skipped")[:200]))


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
