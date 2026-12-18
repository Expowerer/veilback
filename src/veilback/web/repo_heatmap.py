"""SQL of the executive heatmap. Runs as `surveys_web`. Reads only reports of a cycle in status `released` (the whole
cycle is released at once, so the set of people never changes one at a time, RULES M4; already aggregated: no raw
answers exist any more, R5) of reviewees still in the company (P10: `report.reviewee_left`, 0030,
is excluded: a leaver's score must not sit in a department row), the cycle's question texts and the department frozen into the report row (M8)."""


def latest_cycle(conn, cycle_id=None):
    """The chosen (or most recent) `released` cycle that has at least one released report, or None."""
    return conn.execute(
        """SELECT c.id, c.name FROM cycle c
            WHERE c.status = 'released'
              AND EXISTS (SELECT 1 FROM report r WHERE r.cycle_id = c.id AND r.released_at IS NOT NULL)
              AND (%s::uuid IS NULL OR c.id = %s::uuid)
            ORDER BY c.launched_at DESC NULLS LAST, c.id LIMIT 1""", (cycle_id, cycle_id)).fetchone()


def load(conn, cycle_id):
    questions = conn.execute("SELECT question_id, text FROM cycle_question WHERE cycle_id = %s ORDER BY position",
                             (cycle_id,)).fetchall()
    reports = conn.execute(
        """SELECT r.department, r.payload, r.calibrated
             FROM report r JOIN cycle c ON c.id = r.cycle_id
            WHERE r.cycle_id = %s AND c.status = 'released' AND r.released_at IS NOT NULL
              AND NOT r.reviewee_left""", (cycle_id,)).fetchall()
    return questions, reports
