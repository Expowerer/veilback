"""SQL of the report page (RULES A, R2, R3, R5). Runs as `surveys_web`. Read queries, plus the one write of the person's own acknowledgement (E). The only report data
read is the `report.payload` the aggregate job published (A1-A8): never an answer row, never a per-person row.
Every predicate is scoped by the signed-in PERSON: the address is only used to look the person up, and the report
side is compared by `person_key` recorded at release (rename keeps access; a reused address gets none)."""

from hashlib import sha256
from uuid import UUID

from veilback.web import report_seal
from veilback.web.holders import is_system_person

# An acknowledgement of an older version does not count: a corrected report asks again. For a query with `report r`.
ACKNOWLEDGED = ("CASE WHEN r.corrected_at IS NULL OR r.acknowledged_at > r.corrected_at "
                "THEN r.acknowledged_at END")
# For a query with `report r`: access to the reports of its cycle is not closed (0270). While it is closed nobody reads
# the results; such a report is answered like one that is not there, and reopening gives everything back. Every query that
# reads results carries this (or `access_closed_at IS NULL` on its cycle) in the SAME statement that reads them, so nothing
# is served after the click. `tests/test_surveys_archive.py` fails on a new query of `report` without it. The share view
# and functions of the database have the same rule (0109, 0270). The archive (0089) only hides a cycle from the list.
# HR closes and opens one published report the same way (0310): `r.access_closed_at`.
CYCLE_OPEN = "NOT EXISTS (SELECT 1 FROM cycle ac WHERE ac.id = r.cycle_id AND ac.access_closed_at IS NOT NULL)"
OPEN_REPORT = "(" + CYCLE_OPEN + " AND r.access_closed_at IS NULL)"
# CYCLE_OPEN alone = the lists of names and states HR keeps (a closed report stands there as «Доступ закрито») and the
# team median, which would otherwise give the closed person's score away by subtraction. Never to read one report.
ME = "(SELECT d.person_key FROM directory d WHERE lower(d.work_email) = lower(%s))"  # the signed-in person
# For a query with `report r`: the person the report is about is still in the directory (by person key, so a rename
# keeps it). After they leave, only HR reads the report, also one published before (the manager loses access).
STILL_HERE = "EXISTS (SELECT 1 FROM directory h WHERE h.person_key = r.reviewee_person)"
# For a query with `report r`: the signed-in person is a recipient of it: recorded on the report as a manager or, in a cycle
# with the rules of 0190, one of those chosen in the draft, from the moment the report is opened to the person (0193).
RECIPIENT = ("EXISTS (SELECT 1 FROM " + ME.replace(" d.person_key ", " d.person_key AS k ") + """ me
             WHERE me.k IN (r.access_manager_person, r.access_manager2_person)
                OR (r.released_at IS NOT NULL AND EXISTS (SELECT 1 FROM report_recipient rr
                      JOIN cycle rc ON rc.id = rr.cycle_id AND rc.owner_rules
                     WHERE rr.cycle_id = r.cycle_id AND rr.reviewee = lower(r.reviewee) AND rr.person_key = me.k)))""")
# For a query with `report r`: a manager may read it. Published, or (a cycle with the check step, 0120) marked as checked by
# HR; the database accepts the mark in those cycles only, so an older cycle keeps one moment for everybody.
# With the rules of 0190 the mark alone opens nothing.
MANAGER_MAY_READ = ("(r.released_at IS NOT NULL OR (r.checked_at IS NOT NULL AND NOT EXISTS (SELECT 1 FROM cycle mc "
                    "WHERE mc.id = r.cycle_id AND mc.owner_rules)))")
# Left before the release (frozen then) or since: what the pages call «не працює в компанії».
LEFT = "(r.reviewee_left OR (r.reviewee_person IS NOT NULL AND NOT " + STILL_HERE + ")) AS reviewee_left"


# For a query with `report r`: the reader can open this report or knows it already (HR, own, as its manager, shared with
# them). Parameters: is_hr, then the address three times. Used by every figure made of several reports.
READER_KNOWS = ("COALESCE(%s OR r.reviewee_person = " + ME + " OR " + RECIPIENT + """
                           OR EXISTS (SELECT 1 FROM (SELECT cycle_id, reviewee, recipient_person FROM report_share_live
                                              UNION ALL SELECT cycle_id, reviewee, recipient_person FROM report_self_share_known) s
                                      WHERE s.cycle_id = r.cycle_id
                                        AND lower(s.reviewee) = lower(r.reviewee) AND s.recipient_person = """ + ME + "), false)")


def manager_names(conn, cycle_id, reviewee) -> dict:
    """role -> the name of the manager who answers in it: two managers sign their scores (0104)."""
    rows = conn.execute(
        """SELECT p.role, COALESCE(d.display_name, p.reviewer) AS name
             FROM participant p LEFT JOIN directory d ON lower(d.work_email) = lower(p.reviewer)
            WHERE p.cycle_id = %s AND lower(p.reviewee) = lower(%s) AND p.role IN ('manager', 'manager2')""",
        (cycle_id, reviewee)).fetchall()
    return {r["role"]: r["name"] for r in rows}


def by_key(conn, cycle_id, key: str) -> str | None:
    """The address of the person whose report has this key (0250) in this cycle, or None. Not a right to anything."""
    try:
        if str(UUID(key)) != key:
            return None
    except ValueError:
        return None
    row = conn.execute("SELECT r.reviewee FROM report r WHERE r.cycle_id = %s AND r.link_key = %s AND " + OPEN_REPORT,
                       (cycle_id, key)).fetchone()
    return row["reviewee"] if row else None


def key_of(conn, cycle_id, reviewee) -> str | None:
    """The key of one person's report: only for a reader who may open it."""
    row = conn.execute("SELECT r.link_key FROM report r WHERE r.cycle_id = %s AND lower(r.reviewee) = lower(%s) AND "
                       + OPEN_REPORT, (cycle_id, reviewee)).fetchone()
    return str(row["link_key"]) if row else None


def is_manager_of(conn, email, cycle_id, reviewee) -> bool:
    """R2: the person is the reviewee's manager AS DECIDED AT RELEASE (or when HR marked the report as checked, 0120) (`report.access_manager`: the
    directory manager then, or the HR override). Not the launch-time participant row. E-L: a leaver has no manager,
    whether they left before the release or after it."""
    row = conn.execute(
        """SELECT 1 FROM report r
            WHERE r.cycle_id = %s AND lower(r.reviewee) = lower(%s) AND """ + MANAGER_MAY_READ + """
              AND """ + RECIPIENT + """ AND NOT r.reviewee_left AND """ + STILL_HERE + " AND " + OPEN_REPORT + """
            LIMIT 1""",
        (cycle_id, reviewee, email),
    ).fetchone()
    return row is not None


def is_reviewee(conn, email, cycle_id, reviewee) -> bool:
    """The signed-in person IS the person this report is about (by person key, not by address text): the old address
    of a renamed person still opens their own report; a new owner of that address does not."""
    row = conn.execute(
        """SELECT 1 FROM report r WHERE r.cycle_id = %s AND lower(r.reviewee) = lower(%s) AND r.released_at IS NOT NULL
              AND r.reviewee_person = """ + ME + " AND " + OPEN_REPORT + " LIMIT 1", (cycle_id, reviewee, email)).fetchone()
    return row is not None


def own_published(conn, email, limit=3) -> list:
    """The newest published reports about the signed-in person, for the line on the home page (the rule of
    `is_reviewee`)."""
    return conn.execute(
        """SELECT r.cycle_id, r.reviewee, r.link_key, c.name AS cycle_name FROM report r JOIN cycle c ON c.id = r.cycle_id
            WHERE c.status IN ('closed', 'released') AND r.released_at IS NOT NULL AND r.reviewee_person = """ + ME + """
              AND """ + OPEN_REPORT + " ORDER BY r.released_at DESC, c.name LIMIT %s", (email, limit)).fetchall()


def own_paused(conn, email) -> bool:
    """HR closed a published report about the signed-in person (0310): one line for them, no name, figure or reason."""
    return conn.execute("SELECT 1 FROM report r WHERE r.released_at IS NOT NULL AND r.access_closed_at IS NOT NULL "
                        "AND r.reviewee_person = " + ME + " AND " + CYCLE_OPEN + " LIMIT 1", (email,)).fetchone() is not None


def own_key(conn, email) -> str | None:
    row = conn.execute("SELECT " + ME + " AS k", (email,)).fetchone()
    return row["k"] if row else None


def in_directory(conn, email) -> bool:
    return conn.execute("SELECT 1 FROM directory WHERE lower(work_email) = lower(%s)", (email,)).fetchone() is not None


def directory_manager(conn, email) -> str | None:
    row = conn.execute("SELECT lower(manager_email) AS m FROM directory WHERE lower(work_email) = lower(%s) "
                       "ORDER BY work_email LIMIT 1", (email,)).fetchone()
    return (row["m"] or None) if row else None


def set_access_override(conn, cycle_id, reviewee, manager_email, actor):
    """R2: `surveys_hr` fixes who the manager is for access, before release (the DB refuses after). One audit row (V5),
    its detail names no person."""
    with conn.transaction():
        conn.execute(
            """INSERT INTO report_access_override (cycle_id, reviewee, manager_email, set_by)
               VALUES (%s, lower(%s), lower(%s), %s)
               ON CONFLICT (cycle_id, reviewee) DO UPDATE
                  SET manager_email = EXCLUDED.manager_email, set_by = EXCLUDED.set_by, set_at = now()""",
            (cycle_id, reviewee, manager_email, actor))
        conn.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, 'access_override', %s, %s)",
                     (cycle_id, actor, "змінено керівника для доступу до звіту: 1"))


# One report with the cycle's locked R2/R3 settings; the caller adds which state is wanted.
_ONE_REPORT = """SELECT c.id AS cycle_id, c.name AS cycle_name, c.manager_report_view, c.hr_sees_comments, c.report_access_level,
                  c.report_blocks, c.report_check, c.ack_enabled, c.owner_rules, c.free_text, r.checked_at, r.summary, r.reviewee, r.link_key, COALESCE(d.display_name, r.reviewee) AS reviewee_name, r.released_at, r.payload,
                  """ + ACKNOWLEDGED + """ AS acknowledged_at,
                  r.calibrated, r.calibration_reason, r.version, r.corrected_at, """ + LEFT + """,
                  r.acknowledged_at IS NOT NULL AS acknowledged_before, r.audit_ref
             FROM report r JOIN cycle c ON c.id = r.cycle_id
             LEFT JOIN directory d ON lower(d.work_email) = lower(r.reviewee)
            WHERE c.status IN ('closed', 'released') AND r.cycle_id = %s AND lower(r.reviewee) = lower(%s)
              AND """ + OPEN_REPORT + " AND "


def _one(conn, cycle_id, state, params):
    row = conn.execute(_ONE_REPORT + state, params).fetchone()
    return report_seal.for_cycle(conn, cycle_id).open_row(row, row["reviewee"]) if row else None


def get_report(conn, cycle_id, reviewee):
    """A released report, or None (not released counts as missing)."""
    return _one(conn, cycle_id, "r.released_at IS NOT NULL", (cycle_id, reviewee))


# For a query with `report r JOIN cycle c`: a finished report the person has not got yet (0120). Never one's own.
NOT_MINE = "(" + ME + " IS DISTINCT FROM r.reviewee_person AND lower(r.reviewee) <> lower(%s))"
BEFORE_OPENING = ("(c.report_check AND c.status = 'closed' AND r.released_at IS NULL AND " + ME + " IS NOT NULL AND "
                  + NOT_MINE + ")")


def get_unopened(conn, cycle_id, reviewee, email, manager: bool, is_hr: bool):
    """The same report before the person gets it: for HR as soon as it is built, for its manager once it is checked.
    None = not in that state for this reader, answered like a report that does not exist. With the rules of 0190 HR has
    no such page, and neither has a manager."""
    return _one(conn, cycle_id, BEFORE_OPENING + " AND ((%s AND NOT c.owner_rules) OR (%s AND r.checked_at IS NOT NULL "
                "AND NOT c.owner_rules))",
                (cycle_id, reviewee, email, email, email, bool(is_hr), bool(manager)))


def hr_scores_report(conn, cycle_id, reviewee, email):
    """The report for a person on the HR list of its cycle (rules of 0190), or None. The database decides
    (`hr_sees_scores`); a system person, whom only the settings know, sees nothing."""
    if is_system_person(email):
        return None
    return _one(conn, cycle_id, "c.owner_rules AND hr_sees_scores(%s, r.cycle_id, r.reviewee)",
                (cycle_id, reviewee, email))


def has_owner_rules(conn, cycle_id) -> bool:
    row = conn.execute("SELECT owner_rules FROM cycle WHERE id = %s", (cycle_id,)).fetchone()
    return bool(row and row["owner_rules"])


def on_hr_list(conn, email, cycle_id) -> bool:
    """The person is on the HR list of this cycle and holds the HR right today (the test of `participation_access`, 0206)."""
    return not is_system_person(email) and conn.execute(
        """SELECT 1 FROM cycle_hr_viewer v JOIN directory me ON me.person_key = v.person_key AND lower(me.work_email) = lower(%s)
             JOIN directory_grant g ON g.person_key = v.person_key AND g.scope = 'surveys_hr'
            WHERE v.cycle_id = %s LIMIT 1""", (email, cycle_id)).fetchone() is not None


def states_unsaid(conn, email, cycle_id) -> bool:
    """With the rules of 0190 the state of a report by name is for the HR list of the cycle only. A person nobody answered
    about has no report, so a state, a missing name or a refusal that differs would tell every other reader who that is:
    they get one text for everybody."""
    return has_owner_rules(conn, cycle_id) and not on_hr_list(conn, email, cycle_id)


def is_opened(conn, cycle_id, reviewee) -> bool:
    """The person has it: what leaves the portal (files, the assistant) waits for that."""
    return conn.execute("SELECT 1 FROM report r WHERE r.cycle_id = %s AND lower(r.reviewee) = lower(%s) AND "
                        "r.released_at IS NOT NULL AND " + OPEN_REPORT, (cycle_id, reviewee)).fetchone() is not None


def get_block_setting(conn, cycle_id):
    """The report-blocks setting of one 360 cycle (0100), or None."""
    return conn.execute("SELECT name, status, report_blocks, ack_enabled FROM cycle WHERE id = %s AND kind = '360'",
                        (cycle_id,)).fetchone()


def set_report_blocks(conn, cycle_id, blocks: list, ack: bool) -> bool:
    """Draft only; `ack` = the person is asked to confirm reading (0120). False = not a draft 360 cycle (the database
    refuses the change too)."""
    return conn.execute("UPDATE cycle SET report_blocks = %s::text[], ack_enabled = %s WHERE id = %s AND kind = '360' "
                        "AND status = 'draft'", (blocks, bool(ack), cycle_id)).rowcount == 1


def topics_form(questions) -> str:
    """A mark of the questions a page of topics was made from: saved on another set of questions, topics would move."""
    return sha256("\n".join(f"{q['question_id']} {q['text']}" for q in questions).encode()).hexdigest()[:16]


def set_topics(conn, cycle_id, form: str, topics: dict) -> bool:
    """The competency (None = none) of the questions of a draft 360 cycle: `topics` = {question id: name}. False = not a
    draft, or its questions are no longer the ones of `form`; nothing is written then."""
    with conn.transaction():
        row = conn.execute("SELECT 1 FROM cycle WHERE id = %s AND kind = '360' AND status = 'draft' FOR UPDATE",
                           (cycle_id,)).fetchone()
        questions = get_questions(conn, cycle_id)
        if row is None or topics_form(questions) != form or set(topics) != {q["question_id"] for q in questions}:
            return False
        for question_id, name in topics.items():
            conn.execute("UPDATE cycle_question SET competency = %s WHERE cycle_id = %s AND question_id = %s",
                         (name, cycle_id, question_id))
    return True


def assigned_roles(conn, cycle_id, reviewee) -> dict:
    """How many raters were ASSIGNED per role for this reviewee (a count, never a person): tells «no direct reports» from
    «too few answers». Only approved rows count: a peer nomination nobody approved is no assignment (self / manager /
    report rows are created approved)."""
    rows = conn.execute("SELECT role, count(*)::integer AS n FROM participant WHERE cycle_id = %s AND lower(reviewee) = lower(%s) "
                        "AND approved GROUP BY role", (cycle_id, reviewee)).fetchall()
    return {r["role"]: r["n"] for r in rows}


def team_reports(conn, cycle_id, reviewee, email, is_hr: bool):
    """The OTHER released reports of the reviewee's department in this cycle (the department frozen at release, M8):
    rows of (payload, known, new), `known` = this viewer can open that report or could before, `new` = a cycle under the
    rules of 0190 (its median needs more people). Only a `released` cycle: the
    whole team is published at once. Leavers STAY in (unlike the heatmap): dropping one later would change the figure
    between two views and give that person's score by subtraction; a report HR closed stays in for the same reason.
    No department = no team."""
    rows = conn.execute(
        """SELECT r.reviewee, r.payload, c.owner_rules,
                  """ + READER_KNOWS + """ AS known
             FROM report t JOIN cycle c ON c.id = t.cycle_id
             JOIN report r ON r.cycle_id = t.cycle_id AND r.department = t.department
            WHERE t.cycle_id = %s AND lower(t.reviewee) = lower(%s) AND t.released_at IS NOT NULL
              AND c.status = 'released' AND r.released_at IS NOT NULL AND lower(r.reviewee) <> lower(t.reviewee)
              AND NOT report_is_protected(r.cycle_id, r.reviewee_person)  -- 0190: HR staff are in no summary
              AND """ + CYCLE_OPEN,
        (is_hr, email, email, email, cycle_id, reviewee),
    ).fetchall()
    if not rows:
        return []
    seal = report_seal.for_cycle(conn, cycle_id)
    return [{"payload": seal.open(x["reviewee"], "payload", x["payload"]), "known": x["known"],
             "new": x["owner_rules"]} for x in rows]


def earlier_report(conn, cycle_id, reviewee, email, is_hr: bool):
    """The latest earlier published report of the SAME person (by person key) that this viewer may open under the same
    rules as `list_visible`: own, HR, or its own approved manager. The earlier cycle was launched before this one and
    is of the same run kind (a test run is not compared with a real one). `t` is the report the page has already let this
    viewer read, so with the check step (0120) it may not be published yet; the earlier one always is. None = nothing to compare with."""
    row = conn.execute(
        """SELECT c.id AS cycle_id, c.name AS cycle_name, c.report_access_level, r.released_at, r.payload, r.reviewee
             FROM report t JOIN cycle tc ON tc.id = t.cycle_id
             JOIN report r ON r.reviewee_person = t.reviewee_person
             JOIN cycle c ON c.id = r.cycle_id
            WHERE t.cycle_id = %s AND lower(t.reviewee) = lower(%s) AND (t.released_at IS NOT NULL OR tc.report_check)
              AND c.status IN ('closed', 'released') AND r.released_at IS NOT NULL AND c.id <> tc.id AND c.trial_owner IS NULL
              AND c.launched_at < tc.launched_at AND c.real_run IS NOT DISTINCT FROM tc.real_run
              AND """ + OPEN_REPORT + """
              AND (r.reviewee_person = """ + ME + """ OR (%s AND NOT c.owner_rules)
                   OR (""" + RECIPIENT + """ AND NOT r.reviewee_left AND """ + STILL_HERE + """))
            ORDER BY c.launched_at DESC, r.released_at DESC LIMIT 1""",
        (cycle_id, reviewee, email, is_hr, email),
    ).fetchone()
    return report_seal.for_cycle(conn, row["cycle_id"]).open_row(row, row["reviewee"]) if row else None  # encrypted (0095)


def acknowledge(conn, cycle_id, email) -> bool:
    """E1/E2: stamp the person's OWN released report, once per version, in a cycle that asks for it (0120). False = nothing changed (already acknowledged, not
    released, or no such report). The predicate is scoped by the signed-in email, never by a posted reviewee."""
    cur = conn.execute(
        """UPDATE report r SET acknowledged_at = now()
            FROM cycle c
           WHERE c.id = r.cycle_id AND c.status IN ('closed', 'released') AND r.released_at IS NOT NULL AND c.ack_enabled
             AND (r.acknowledged_at IS NULL OR r.acknowledged_at <= r.corrected_at) AND r.cycle_id = %s AND """ + OPEN_REPORT + " AND r.reviewee_person = " + ME,
        (cycle_id, email),
    )
    return cur.rowcount == 1


def get_questions(conn, cycle_id):
    return conn.execute(
        "SELECT question_id, text, roles, title, note, text_self, text_manager, text_report, scored, competency "
        "FROM cycle_question WHERE cycle_id = %s ORDER BY position", (cycle_id,)
    ).fetchall()


def list_visible(conn, email, is_hr: bool):
    """Reports this person may open: their own published ones, those they receive as a manager or named recipient (also a
    checked one that is not published yet, `released_at` is None then), and as HR: every published one of an older cycle,
    and with the rules of 0190 those whose scores the HR list of the cycle gives them (from the moment they are built)."""
    return conn.execute(
        """SELECT c.id AS cycle_id, c.name AS cycle_name, c.ack_enabled, r.reviewee, r.link_key, r.released_at, """ + ACKNOWLEDGED + """ AS acknowledged_at, """ + LEFT + """,
                  COALESCE(d.display_name, r.reviewee) AS reviewee_name
             FROM report r JOIN cycle c ON c.id = r.cycle_id
             LEFT JOIN directory d ON lower(d.work_email) = lower(r.reviewee)
            WHERE c.status IN ('closed', 'released') AND """ + OPEN_REPORT + """
              AND (c.trial_owner IS NULL OR r.reviewee_person = """ + ME + """)  -- 0231: a trial is its owner's alone
              AND ((r.released_at IS NOT NULL AND (r.reviewee_person = """ + ME + """ OR (%s AND NOT c.owner_rules)))
                   OR (%s AND c.owner_rules AND hr_sees_scores(%s, r.cycle_id, r.reviewee))
                   OR (""" + MANAGER_MAY_READ + " AND " + RECIPIENT + """ AND NOT r.reviewee_left AND """ + STILL_HERE + """))
            ORDER BY r.released_at DESC, c.name, reviewee_name""",
        (email, email, is_hr, is_hr, email, email),
    ).fetchall()


def removed_reports(conn, cycle_id=None) -> list:
    """Test cycles whose reports were built and are gone (migration 0095 deleted the reports that were not encrypted).
    Built: more answers were accepted than rejected. A retention purge of reports is a different, recorded thing, and a
    real cycle's reports are never deleted by an upgrade. No new grant: counts and records the web role already reads."""
    return conn.execute(
        """SELECT c.id, c.name, c.status, c.archived_at FROM cycle c JOIN published_counts p ON p.cycle_id = c.id
            WHERE c.kind = '360' AND c.trial_owner IS NULL AND NOT c.real_run AND c.status IN ('closed', 'released') AND p.received > p.rejected
              AND (%s::uuid IS NULL OR c.id = %s::uuid)
              AND NOT EXISTS (SELECT 1 FROM report r WHERE r.cycle_id = c.id)
              AND NOT EXISTS (SELECT 1 FROM cycle_report_key k WHERE k.cycle_id = c.id)
              AND NOT EXISTS (SELECT 1 FROM retention_purge_record x
                               WHERE x.cycle_id = c.id AND x.class = 'reports' AND x.rows_removed > 0)
            ORDER BY c.launched_at DESC NULLS LAST, c.id""", (cycle_id, cycle_id)).fetchall()
