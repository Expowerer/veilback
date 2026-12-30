"""SQL of «Копіювати цикл» and «Завантажити питання». Runs as `surveys_web`. A copy is a new DRAFT; only the columns
named here travel. Nothing about answers, keys, counts, dates, reports, audit or the launch is ever read."""
from veilback.core import question_file
from veilback.i18n import tr
from veilback.web import repo_cycles, repo_nominate

OPEN_NEEDS_TEXT = ("Є відкрите питання, на яке відповідають лише текстом. Спершу увімкніть «Вільний текст (коментарі)» "
                   "у налаштуваннях циклу.")
PEOPLE = ("none", "reviewed", "peers")  # default first

# Every column of the three setup tables is in exactly one list: a new column fails a test until somebody decides.
COPIED = {
    "cycle": ("manager_report_view", "ai_paraphrase", "free_text", "reviewer_mode",
              "report_access_level", "cycle_type", "peer_approver", "intro",
              "reminder_days", "reminder_middle", "reminder_after", "reminder_admins", "report_blocks", "ack_enabled",
              "low_letter", "late_approver"),
    "cycle_question": ("position", "question_id", "text", "has_comment", "roles", "title", "note", "text_self", "text_manager",
                       "text_report", "scored", "competency", "required"),
    "participant": ("reviewee", "reviewer", "role", "approved", "nominated_by"),
}
NOT_COPIED = {
    # id, name, kind and status are the new draft's own; the rest belongs to the source run
    "cycle": ("id", "name", "kind", "status", "created_by",  # the copier (0207)
              "launched_at", "closes_at", "test_keys", "real_run",
              "share_announced",  # a new draft: true by default (0079)
              "peers_open",  # a new draft starts closed to people (0083)
              "team_report", "team_intro",  # 0315: the new draft has the report on and no text
              "hr_meeting_link",  # a new draft: true by default (0312)
              "archived_at", "access_closed_at", "access_closed_by", "access_closed_reason", "created_at",
              "trial_owner", "trial_started",  # a copy is never a trial (0231)
              "forms_together",  # a new cycle takes the installation's setting (0305)
              "recipients_fixed",  # set by the launch (0104)
              "report_check",  # set by the launch (0120)
              "self_cannot_rate",  # set by the launch (0141)
              "score_rules",  # set by the launch (0130)
              "owner_rules", "extended_from", "extended_at",  # set by the launch and by an extension (0190, 0203)
              "access_confirmed_by", "access_confirmed_at", "access_confirmed_person", "access_confirmed_actor",  # approved for each cycle anew (0190)
              "hr_sees_comments",  # starts off in a copy
              "assistant_access",  # opened by a decision for each cycle: a copy starts off
              "originals_until",  # a pilot comparison is chosen for each cycle anew (0333)
              "summaries_for_hr",  # a permission of HR, given for each cycle anew (0210)
              "tips_in_report", "low_reminder", "low_reminder_days"),  # switched on for each cycle anew: a copy starts off (0295)
    "cycle_question": ("cycle_id",),
    "participant": ("declined", "cycle_id", "done",
                    "set_by"),  # who wrote a manager row (0217): only on a row set by hand, in a copy the copier
}

_APPROVER_HERE = "EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = lower(c.peer_approver))"


def copy_cycle(conn, source_id, name, people, actor, max_peers, ai_allowed, real=False) -> dict | None:
    """One transaction. None = no such 360 cycle. `people`: 'none' | 'reviewed' (the same reviewed people, everything
    about them built anew as «Додати людей» does: today's directory, forms ready, the peers of their last cycle proposed)
    | 'peers' (the same, with the approved colleagues of the source; a proposal where people choose their own). The
    managers set by hand in the source are applied again. Nothing about access or approvals travels. Who is left out is
    counted and named (`left_behind`, `not_carried`).
    An approver who left the directory turns the mode to 'admin', the one mode that lets nobody else decide.
    Returns {id, people, gone, peers, skipped_peers, skipped_reviewers, proposed, approver_gone}."""
    with conn.transaction():
        src = conn.execute("SELECT reviewer_mode FROM cycle WHERE id = %s AND kind = '360' FOR SHARE",
                           (source_id,)).fetchone()
        if src is None:
            return None
        cols = ", ".join(COPIED["cycle"])
        new = conn.execute(
            f"""INSERT INTO cycle (name, {cols}, created_by)
                SELECT %(name)s, c.manager_report_view,
                       c.ai_paraphrase AND c.free_text AND %(ai)s, c.free_text,
                       CASE WHEN c.reviewer_mode = 'approver' AND NOT {_APPROVER_HERE} THEN 'admin'
                            ELSE c.reviewer_mode END,
                       c.report_access_level, c.cycle_type,
                       CASE WHEN c.reviewer_mode = 'approver' AND {_APPROVER_HERE} THEN c.peer_approver END,
                       c.intro, c.reminder_days, c.reminder_middle, c.reminder_after, c.reminder_admins,
                       c.report_blocks, c.ack_enabled, c.low_letter,
                       (SELECT c.late_approver FROM directory d WHERE lower(d.work_email) = c.late_approver),
                       (SELECT person_key FROM directory WHERE lower(work_email) = lower(%(actor)s))
                  FROM cycle c WHERE c.id = %(src)s
                RETURNING id, reviewer_mode""", {"name": name, "ai": bool(ai_allowed), "src": source_id, "actor": actor}).fetchone()
        cid = new["id"]
        qcols = ", ".join(COPIED["cycle_question"])
        conn.execute(f"INSERT INTO cycle_question (cycle_id, {qcols}) SELECT %s, {qcols} FROM cycle_question "
                     "WHERE cycle_id = %s", (cid, source_id))
        result = {"id": cid, "people": 0, "gone": 0, "peers": 0, "skipped_peers": 0, "skipped_reviewers": 0,
                  "proposed": 0, "approver_gone": src["reviewer_mode"] == "approver" and new["reviewer_mode"] != "approver"}
        if people in ("reviewed", "peers"):
            _build_people(conn, source_id, cid, people == "peers", actor, max_peers, real, result)
    return result


def _source_rows(conn, source_id, with_peers):
    """The source's participant rows, each with today's directory address of both people (None = not in the directory).
    A pick that was never approved does not travel; the made-up people of a trial (0231) are nobody."""
    return conn.execute(
        """SELECT lower(p.reviewee) AS reviewee, lower(p.reviewer) AS reviewer, p.role, p.approved, p.set_by,
                  e.work_email AS reviewee_here, r.work_email AS reviewer_here, n.work_email AS nominator,
                  EXISTS (SELECT 1 FROM external_reviewer x
                           WHERE x.cycle_id = p.cycle_id AND x.email = lower(p.reviewer)) AS outside
             FROM participant p
             LEFT JOIN directory e ON lower(e.work_email) = lower(p.reviewee)
             LEFT JOIN directory r ON lower(r.work_email) = lower(p.reviewer)
             LEFT JOIN directory n ON lower(n.work_email) = lower(p.nominated_by)
            WHERE p.cycle_id = %s AND (p.role <> 'peer' OR (p.approved AND %s))
              AND NOT form_cancelled(p.cycle_id, p.reviewee, p.reviewer, p.role)
              AND NOT made_up(p.reviewee) AND NOT made_up(p.reviewer)
            ORDER BY 1, 3, 2""", (source_id, with_peers)).fetchall()


def left_behind(conn, source_id, with_peers) -> dict:
    """Who a copy of the people leaves out, to be named on the screen: {"people": reviewed people who are gone,
    "reviewers": rows of a kept person whose reviewer is gone}."""
    rows = _source_rows(conn, source_id, with_peers)
    return {"people": [r["reviewee"] for r in rows if r["role"] == "self" and r["reviewee_here"] is None],
            "reviewers": [r for r in rows if r["reviewee_here"] is not None and r["reviewer_here"] is None]}


def _audited(conn, cycle_id, *details) -> bool:
    return conn.execute("SELECT 1 FROM cycle_audit WHERE cycle_id = %s AND detail = ANY(%s) LIMIT 1",
                        (cycle_id, list(details))).fetchone() is not None


def _hand_marks_count(conn, source_id) -> bool:
    """`set_by` marks a manager row set by hand (0217). The copy before this one stamped it on EVERY row: in such a
    source without a change of a manager in its own log it marks nothing."""
    old_copy = conn.execute("SELECT 1 FROM cycle_audit WHERE cycle_id = %s AND detail LIKE 'copied: %%' LIMIT 1",
                            (source_id,)).fetchone() is not None
    return not old_copy or _audited(conn, source_id, "manager changed", "second manager set")


def _managers_of(conn, cycle_id) -> dict:
    """(reviewee, role) -> the reviewers of the manager rows, lower case."""
    out: dict = {}
    for r in conn.execute("SELECT lower(reviewee) AS a, lower(reviewer) AS b, role FROM participant "
                          "WHERE cycle_id = %s AND role IN ('manager', 'manager2')", (cycle_id,)).fetchall():
        out.setdefault((r["a"], r["role"]), []).append(r["b"])
    return out


def _removed_by_hand(conn, source_id) -> list[str]:
    """The reviewed people who have no manager in a source where a manager was removed by hand. The log does not say
    whose, so all of them stay without one (the stricter side); each is named."""
    if not _audited(conn, source_id, "manager removed", "reviewer removed (manager)"):
        return []
    rows = _source_rows(conn, source_id, False)
    managed = {r["reviewee"] for r in rows if r["role"] == "manager"}
    return [r["reviewee"] for r in rows
            if r["role"] == "self" and r["reviewee_here"] is not None and r["reviewee"] not in managed]


def _apply_hand_made(conn, source_id, cid, actor) -> None:
    """The managers set by hand in the source, over the rows built from today's directory, by the same functions the
    screen uses (their refusals hold here too: nobody writes themself in, one person in one group)."""
    marks = _hand_marks_count(conn, source_id)
    rows = [r for r in _source_rows(conn, source_id, False) if r["role"] in ("manager", "manager2")
            and r["reviewee_here"] is not None and r["reviewer_here"] is not None]
    done = set()
    for r in sorted(rows, key=lambda r: r["role"]):  # the first manager before the second
        key = (r["reviewee"], r["role"])
        second = r["role"] == "manager2"  # only ever set by hand
        if key in done or not (second or (marks and r["set_by"])):
            continue
        if r["reviewer"] in _managers_of(conn, cid).get(key, []):
            done.add(key)
            continue
        # already another kind of reviewer of this person by today's directory: one person, one group
        if conn.execute("SELECT 1 FROM participant WHERE cycle_id = %s AND lower(reviewee) = %s AND lower(reviewer) = %s "
                        "AND role NOT IN ('manager', 'manager2')", (cid, r["reviewee"], r["reviewer"])).fetchone():
            continue
        put = repo_cycles.set_second_manager if second else repo_cycles.set_manager
        if put(conn, cid, r["reviewee"], r["reviewer"], actor) == "ok":
            done.add(key)
    for who in _removed_by_hand(conn, source_id):
        if (who, "manager") in _managers_of(conn, cid):
            repo_cycles.set_manager(conn, cid, who, "", actor)


def not_carried(conn, source_id, cid, actor) -> list[dict]:
    """The managers of the source that the copy does not have, to be named: {reviewee, role, was, now, reason}.
    `reason`: 'self' (the copier would name themself), 'conflict' (set by hand, today's rows do not allow it),
    'directory' (no mark of a change by hand: today's directory is used), 'removed' (taken off by hand there, and here
    too). A manager who left the directory is named by `left_behind`."""
    marks, here, out = _hand_marks_count(conn, source_id), _managers_of(conn, cid), []
    reviewed = {r["a"] for r in conn.execute("SELECT lower(reviewee) AS a FROM participant WHERE cycle_id = %s "
                                             "AND role = 'self'", (cid,)).fetchall()}
    for r in _source_rows(conn, source_id, False):
        if (r["role"] not in ("manager", "manager2") or r["reviewee"] not in reviewed or r["reviewer_here"] is None
                or r["reviewer"] in here.get((r["reviewee"], r["role"]), [])):
            continue
        if repo_cycles.names_self(conn, actor, r["reviewee"], r["reviewer"]):
            reason = "self"
        elif r["role"] == "manager2" or (marks and r["set_by"]):
            reason = "conflict"
        else:
            reason = "directory"
        out.append({"reviewee": r["reviewee"], "role": r["role"], "was": r["reviewer"], "reason": reason,
                    "now": ", ".join(here.get((r["reviewee"], r["role"]), []))})
    out += [{"reviewee": who, "role": "manager", "was": "", "now": "", "reason": "removed"}
            for who in _removed_by_hand(conn, source_id) if who in reviewed]
    return out


def _build_people(conn, source_id, cid, with_peers, actor, max_peers, real, result):
    rows = _source_rows(conn, source_id, with_peers)
    chosen = [r["reviewee"] for r in rows if r["role"] == "self" and r["reviewee_here"] is not None]
    left = left_behind(conn, source_id, with_peers)
    result["gone"] = len(left["people"])
    result["people"] = repo_cycles.generate_participants(conn, cid, actor, chosen, propose=False)["self"]
    _apply_hand_made(conn, source_id, cid, actor)
    for r in rows:
        if r["role"] != "peer" or r["reviewee"] not in chosen:
            continue
        stored = r["reviewer_here"] is not None and conn.execute(
            "INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved, nominated_by) "
            "VALUES (%s, %s, %s, 'peer', %s, %s) ON CONFLICT DO NOTHING",
            (cid, r["reviewee_here"], r["reviewer_here"], r["approved"], r["nominator"] or actor)).rowcount
        # not taken: gone, or a list that was over the limit before 0110
        result["peers" if stored else "skipped_peers"] += 1
    # a peer who is now the person's manager or direct report, by the directory or in the copy, does not come over
    related = conn.execute(
        """DELETE FROM participant s USING directory d WHERE s.cycle_id = %s AND s.role = 'peer'
              AND lower(d.work_email) = lower(s.reviewer) AND (peer_conflict(s.cycle_id, s.reviewee, s.reviewer)
                   OR EXISTS (SELECT 1 FROM directory b WHERE """ + repo_nominate.RELATED + "))", (cid,)).rowcount
    result["peers"] -= related
    result["skipped_peers"] += related
    # where people choose their own peers, last time's are a proposal the person can still change and confirm (0150)
    if with_peers:
        choose = conn.execute("SELECT 1 FROM cycle WHERE id = %s AND reviewer_mode IN ('employee', 'approver')",
                              (cid,)).fetchone() is not None
        if choose:
            conn.execute("UPDATE participant SET approved = false, nominated_by = lower(reviewee) "
                         "WHERE cycle_id = %s AND role = 'peer'", (cid,))
        whose = conn.execute("SELECT DISTINCT lower(reviewee) AS who FROM participant WHERE cycle_id = %s AND role = 'peer'",
                             (cid,)).fetchall()
        repo_nominate.mark_earlier(conn, cid, {r["who"]: source_id for r in whose}, choose)
    # and whoever has no colleague yet gets the proposal «Додати людей» makes
    result["proposed"] = repo_nominate.prefill(conn, cid, chosen, actor, real)
    result["skipped_reviewers"] = (sum(r["role"] != "peer" for r in left["reviewers"])
                                   + sum(n["reason"] in ("self", "conflict")
                                         for n in not_carried(conn, source_id, cid, actor)))
    conn.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, 'participants', %s, %s)",
                 (cid, actor, (f"copied anew: {result['people']} people, {result['gone']} left, {result['peers']} peers, "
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


def create_from_template(conn, template_id, name, check, actor=None) -> tuple[str, object]:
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
            cycle_id = repo_cycles.create_draft(conn, name, actor)
            result, refusal = add_questions(conn, cycle_id, items, check, enable_text=True)
            if result != "ok":
                raise _Refused(refusal)
    except _Refused as e:  # the draft is rolled back with it
        return "refused", e.args[0]
    return "ok", cycle_id


def delete_template(conn, template_id) -> None:
    conn.execute("DELETE FROM form_template WHERE id = %s", (template_id,))
