"""SQL of the report page (RULES A, R2, R3, R5). Runs as `surveys_web`. Read queries, plus the one write of the person's own acknowledgement (E). The only report data
read is the `report.payload` the aggregate job published (A1-A8): never an answer row, never a per-person row.
Every predicate is scoped by the signed-in PERSON: the address is only used to look the person up, and the report
side is compared by `person_key` recorded at release (rename keeps access; a reused address gets none)."""

from veilback.web import report_seal

# An acknowledgement of an older version does not count: a corrected report asks again. For a query with `report r`.
ACKNOWLEDGED = ("CASE WHEN r.corrected_at IS NULL OR r.acknowledged_at > r.corrected_at "
                "THEN r.acknowledged_at END")
ME = "(SELECT d.person_key FROM directory d WHERE lower(d.work_email) = lower(%s))"  # the signed-in person
# For a query with `report r`: the person the report is about is still in the directory (by person key, so a rename
# keeps it). After they leave, only HR reads the report, also one published before (the manager loses access).
STILL_HERE = "EXISTS (SELECT 1 FROM directory h WHERE h.person_key = r.reviewee_person)"
# For a query with `report r`: the signed-in person is one of the (at most two) who open it as a manager.
RECIPIENT = ME + " IN (r.access_manager_person, r.access_manager2_person)"
# Left before the release (frozen then) or since: what the pages call «не працює в компанії».
LEFT = "(r.reviewee_left OR (r.reviewee_person IS NOT NULL AND NOT " + STILL_HERE + ")) AS reviewee_left"


def manager_names(conn, cycle_id, reviewee) -> dict:
    """role -> the name of the manager who answers in it: two managers sign their scores (0104)."""
    rows = conn.execute(
        """SELECT p.role, COALESCE(d.display_name, p.reviewer) AS name
             FROM participant p LEFT JOIN directory d ON lower(d.work_email) = lower(p.reviewer)
            WHERE p.cycle_id = %s AND lower(p.reviewee) = lower(%s) AND p.role IN ('manager', 'manager2')""",
        (cycle_id, reviewee)).fetchall()
    return {r["role"]: r["name"] for r in rows}


def is_manager_of(conn, email, cycle_id, reviewee) -> bool:
    """R2: the person is the reviewee's manager AS DECIDED AT RELEASE (`report.access_manager`: the
    directory manager then, or the HR override). Not the launch-time participant row. E-L: a leaver has no manager,
    whether they left before the release or after it."""
    row = conn.execute(
        """SELECT 1 FROM report r
            WHERE r.cycle_id = %s AND lower(r.reviewee) = lower(%s) AND r.released_at IS NOT NULL
              AND """ + RECIPIENT + """ AND NOT r.reviewee_left AND """ + STILL_HERE + """
            LIMIT 1""",
        (cycle_id, reviewee, email),
    ).fetchone()
    return row is not None


def is_reviewee(conn, email, cycle_id, reviewee) -> bool:
    """The signed-in person IS the person this report is about (by person key, not by address text): the old address
    of a renamed person still opens their own report; a new owner of that address does not."""
    row = conn.execute(
        """SELECT 1 FROM report WHERE cycle_id = %s AND lower(reviewee) = lower(%s) AND released_at IS NOT NULL
              AND reviewee_person = """ + ME + " LIMIT 1", (cycle_id, reviewee, email)).fetchone()
    return row is not None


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


def get_report(conn, cycle_id, reviewee):
    """A released report with the cycle's locked R2/R3 settings, or None (not released counts as missing)."""
    row = conn.execute(
        """SELECT c.id AS cycle_id, c.name AS cycle_name, c.manager_report_view, c.hr_sees_comments, c.report_access_level,
                  c.report_blocks, r.reviewee, COALESCE(d.display_name, r.reviewee) AS reviewee_name, r.released_at, r.payload,
                  """ + ACKNOWLEDGED + """ AS acknowledged_at,
                  r.calibrated, r.calibration_reason, r.version, r.corrected_at, """ + LEFT + """,
                  r.acknowledged_at IS NOT NULL AS acknowledged_before, r.audit_ref
             FROM report r JOIN cycle c ON c.id = r.cycle_id
             LEFT JOIN directory d ON lower(d.work_email) = lower(r.reviewee)
            WHERE c.status IN ('closed', 'released') AND r.released_at IS NOT NULL
              AND r.cycle_id = %s AND lower(r.reviewee) = lower(%s)""",
        (cycle_id, reviewee),
    ).fetchone()
    return report_seal.for_cycle(conn, cycle_id).open_row(row, row["reviewee"]) if row else None


def get_block_setting(conn, cycle_id):
    """The report-blocks setting of one 360 cycle (0100), or None."""
    return conn.execute("SELECT name, status, report_blocks FROM cycle WHERE id = %s AND kind = '360'",
                        (cycle_id,)).fetchone()


def set_report_blocks(conn, cycle_id, blocks: list) -> bool:
    """Draft only. False = not a draft 360 cycle (the database refuses the change too)."""
    return conn.execute("UPDATE cycle SET report_blocks = %s::text[] WHERE id = %s AND kind = '360' AND status = 'draft'",
                        (blocks, cycle_id)).rowcount == 1


def assigned_roles(conn, cycle_id, reviewee) -> dict:
    """How many raters were ASSIGNED per role for this reviewee (a count, never a person): tells «no direct reports» from
    «too few answers». Only approved rows count: a peer nomination nobody approved is no assignment (self / manager /
    report rows are created approved)."""
    rows = conn.execute("SELECT role, count(*)::integer AS n FROM participant WHERE cycle_id = %s AND lower(reviewee) = lower(%s) "
                        "AND approved GROUP BY role", (cycle_id, reviewee)).fetchall()
    return {r["role"]: r["n"] for r in rows}


def team_reports(conn, cycle_id, reviewee, email, is_hr: bool):
    """The OTHER released reports of the reviewee's department in this cycle (the department frozen at release, M8):
    rows of (payload, known), `known` = this viewer can open that report or could before. Only a `released` cycle: the
    whole team is published at once. Leavers STAY in (unlike the heatmap): dropping one later would change the figure
    between two views and give that person's score by subtraction. No department = no team."""
    rows = conn.execute(
        """SELECT r.reviewee, r.payload,
                  COALESCE(%s OR r.reviewee_person = """ + ME + """ OR """ + RECIPIENT + """
                           OR EXISTS (SELECT 1 FROM report_share_live s WHERE s.cycle_id = r.cycle_id
                                        AND lower(s.reviewee) = lower(r.reviewee) AND s.recipient_person = """ + ME + """),
                           false) AS known
             FROM report t JOIN cycle c ON c.id = t.cycle_id
             JOIN report r ON r.cycle_id = t.cycle_id AND r.department = t.department
            WHERE t.cycle_id = %s AND lower(t.reviewee) = lower(%s) AND t.released_at IS NOT NULL
              AND c.status = 'released' AND r.released_at IS NOT NULL AND lower(r.reviewee) <> lower(t.reviewee)""",
        (is_hr, email, email, email, cycle_id, reviewee),
    ).fetchall()
    if not rows:
        return []
    seal = report_seal.for_cycle(conn, cycle_id)
    return [{"payload": seal.open(x["reviewee"], "payload", x["payload"]), "known": x["known"]} for x in rows]


def earlier_report(conn, cycle_id, reviewee, email, is_hr: bool):
    """The latest earlier published report of the SAME person (by person key) that this viewer may open under the same
    rules as `list_visible`: own, HR, or its own approved manager. The earlier cycle was launched before this one and
    is of the same run kind (a test run is not compared with a real one). None = nothing to compare with."""
    row = conn.execute(
        """SELECT c.id AS cycle_id, c.name AS cycle_name, c.report_access_level, r.released_at, r.payload, r.reviewee
             FROM report t JOIN cycle tc ON tc.id = t.cycle_id
             JOIN report r ON r.reviewee_person = t.reviewee_person
             JOIN cycle c ON c.id = r.cycle_id
            WHERE t.cycle_id = %s AND lower(t.reviewee) = lower(%s) AND t.released_at IS NOT NULL
              AND c.status IN ('closed', 'released') AND r.released_at IS NOT NULL AND c.id <> tc.id
              AND c.launched_at < tc.launched_at AND c.real_run IS NOT DISTINCT FROM tc.real_run
              AND (r.reviewee_person = """ + ME + """ OR %s
                   OR (""" + RECIPIENT + """ AND NOT r.reviewee_left AND """ + STILL_HERE + """))
            ORDER BY c.launched_at DESC, r.released_at DESC LIMIT 1""",
        (cycle_id, reviewee, email, is_hr, email),
    ).fetchone()
    return report_seal.for_cycle(conn, row["cycle_id"]).open_row(row, row["reviewee"]) if row else None  # encrypted (0095)


def acknowledge(conn, cycle_id, email) -> bool:
    """E1/E2: stamp the person's OWN released report, once per version. False = nothing changed (already acknowledged, not
    released, or no such report). The predicate is scoped by the signed-in email, never by a posted reviewee."""
    cur = conn.execute(
        """UPDATE report r SET acknowledged_at = now()
            FROM cycle c
           WHERE c.id = r.cycle_id AND c.status IN ('closed', 'released') AND r.released_at IS NOT NULL
             AND (r.acknowledged_at IS NULL OR r.acknowledged_at <= r.corrected_at) AND r.cycle_id = %s AND r.reviewee_person = """ + ME,
        (cycle_id, email),
    )
    return cur.rowcount == 1


def get_questions(conn, cycle_id):
    return conn.execute(
        "SELECT question_id, text, roles, title, note, text_self, text_manager, text_report, scored, competency "
        "FROM cycle_question WHERE cycle_id = %s ORDER BY position", (cycle_id,)
    ).fetchall()


def list_visible(conn, email, is_hr: bool):
    """Released reports this person may open: their own, their direct reports' (approved manager), or all (HR)."""
    return conn.execute(
        """SELECT c.id AS cycle_id, c.name AS cycle_name, r.reviewee, r.released_at, """ + ACKNOWLEDGED + """ AS acknowledged_at, """ + LEFT + """,
                  COALESCE(d.display_name, r.reviewee) AS reviewee_name
             FROM report r JOIN cycle c ON c.id = r.cycle_id
             LEFT JOIN directory d ON lower(d.work_email) = lower(r.reviewee)
            WHERE c.status IN ('closed', 'released') AND r.released_at IS NOT NULL
              AND (r.reviewee_person = """ + ME + """ OR %s
                   OR (""" + RECIPIENT + """ AND NOT r.reviewee_left AND """ + STILL_HERE + """))
            ORDER BY r.released_at DESC, c.name, reviewee_name""",
        (email, is_hr, email),
    ).fetchall()


def removed_reports(conn, cycle_id=None) -> list:
    """Test cycles whose reports were built and are gone (migration 0095 deleted the reports that were not encrypted).
    Built: more answers were accepted than rejected. A retention purge of reports is a different, recorded thing, and a
    real cycle's reports are never deleted by an upgrade. No new grant: counts and records the web role already reads."""
    return conn.execute(
        """SELECT c.id, c.name, c.status, c.archived_at FROM cycle c JOIN published_counts p ON p.cycle_id = c.id
            WHERE c.kind = '360' AND NOT c.real_run AND c.status IN ('closed', 'released') AND p.received > p.rejected
              AND (%s::uuid IS NULL OR c.id = %s::uuid)
              AND NOT EXISTS (SELECT 1 FROM report r WHERE r.cycle_id = c.id)
              AND NOT EXISTS (SELECT 1 FROM cycle_report_key k WHERE k.cycle_id = c.id)
              AND NOT EXISTS (SELECT 1 FROM retention_purge_record x
                               WHERE x.cycle_id = c.id AND x.class = 'reports' AND x.rows_removed > 0)
            ORDER BY c.launched_at DESC NULLS LAST, c.id""", (cycle_id, cycle_id)).fetchall()
