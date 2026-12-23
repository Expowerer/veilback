"""SQL of the executive heatmap. Runs as `surveys_web`. Reads only reports of a cycle in status `released` (the whole
cycle is released at once, so the set of people never changes one at a time, RULES M4; already aggregated: no raw
answers exist any more, R5) of reviewees still in the company (P10: `report.reviewee_left`, 0030,
is excluded: a leaver's score must not sit in a department row), the cycle's question texts and the department frozen into the report row (M8)."""
from veilback.web import report_seal


def latest_cycle(conn, cycle_id=None):
    """The chosen (or most recent) `released` cycle that has at least one released report, or None."""
    return conn.execute(
        """SELECT c.id, c.name FROM cycle c
            WHERE c.status = 'released'
              AND EXISTS (SELECT 1 FROM report r WHERE r.cycle_id = c.id AND r.released_at IS NOT NULL)
              AND (%s::uuid IS NULL OR c.id = %s::uuid)
            ORDER BY c.launched_at DESC NULLS LAST, c.id LIMIT 1""", (cycle_id, cycle_id)).fetchone()


def released_cycles(conn):
    """The cycles the page can show, newest first: the same condition and order as `latest_cycle`."""
    return conn.execute(
        """SELECT c.id, c.name FROM cycle c
            WHERE c.status = 'released'
              AND EXISTS (SELECT 1 FROM report r WHERE r.cycle_id = c.id AND r.released_at IS NOT NULL)
            ORDER BY c.launched_at DESC NULLS LAST, c.id""").fetchall()


def load(conn, cycle_id):
    questions = conn.execute("SELECT question_id, COALESCE(title, text) AS text, competency "
                             "FROM cycle_question WHERE cycle_id = %s AND scored ORDER BY position", (cycle_id,)).fetchall()
    reports = conn.execute(
        """SELECT r.reviewee, r.department, r.payload, r.calibrated
             FROM report r JOIN cycle c ON c.id = r.cycle_id
            WHERE r.cycle_id = %s AND c.status = 'released' AND r.released_at IS NOT NULL
              AND NOT r.reviewee_left""", (cycle_id,)).fetchall()
    if reports:
        seal = report_seal.for_cycle(conn, cycle_id)
        reports = [seal.open_row(r, r["reviewee"]) for r in reports]
    return questions, reports


POTENTIALS = ("low", "mid", "high")


class NotReleased(Exception):
    """The cycle is not `released`, or the report is not a released one of someone still in the company: nothing changed."""


def load_nine(conn, cycle_id):
    """9-box rows: one per released report with a person key: key, shown name, calibrated, payload, potential (or None)."""
    rows = conn.execute(
        """SELECT r.reviewee, r.reviewee_person AS person_key, COALESCE(d.display_name, r.reviewee) AS name, r.calibrated, r.payload,
                  p.potential, d.person_key IS NULL AS left_company
             FROM report r JOIN cycle c ON c.id = r.cycle_id
             LEFT JOIN directory d ON d.person_key = r.reviewee_person
             LEFT JOIN report_potential p ON p.cycle_id = r.cycle_id AND p.person_key = r.reviewee_person
            WHERE r.cycle_id = %s AND c.status = 'released' AND r.released_at IS NOT NULL
              AND NOT r.reviewee_left AND r.reviewee_person IS NOT NULL
            ORDER BY name, r.reviewee_person""", (cycle_id,)).fetchall()
    if not rows:
        return []
    seal = report_seal.for_cycle(conn, cycle_id)
    return [{**seal.open_row({**r, "potential": None}, r["reviewee"]),
             "potential": seal.open(r["person_key"], "potential", r["potential"])} for r in rows]


def set_potential(conn, cycle_id, person_key, potential, actor) -> bool:
    """Set, change or (potential None) clear one person's potential, audited in the same transaction. The audit detail
    holds no person and no value (0095: the value is stored encrypted only). Returns False when nothing differed. The database trigger (0052) repeats the guard."""
    with conn.transaction():
        row = conn.execute("SELECT status FROM cycle WHERE id = %s FOR UPDATE", (cycle_id,)).fetchone()
        if row is None or row["status"] != "released":
            raise NotReleased()
        old = conn.execute("SELECT potential FROM report_potential WHERE cycle_id = %s AND person_key = %s",
                           (cycle_id, person_key)).fetchone()
        seal = None
        if old:
            seal = report_seal.for_cycle(conn, cycle_id)
            old = seal.open(person_key, "potential", old["potential"])
        if old == potential:
            return False
        if potential is None:
            conn.execute("DELETE FROM report_potential WHERE cycle_id = %s AND person_key = %s", (cycle_id, person_key))
        else:
            try:
                seal = seal or report_seal.for_cycle(conn, cycle_id)
                conn.execute("INSERT INTO report_potential (cycle_id, person_key, potential) VALUES (%s, %s, %s::jsonb) "
                             "ON CONFLICT (cycle_id, person_key) DO UPDATE SET potential = EXCLUDED.potential",
                             (cycle_id, person_key, seal.seal(person_key, "potential", potential)))
            except Exception as exc:  # the trigger (not a released report) or the foreign key (no such report)
                if getattr(exc, "sqlstate", None) in ("P0001", "23503"):
                    raise NotReleased() from None
                raise
        conn.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, 'potential', %s, %s)",
                     (cycle_id, actor, "потенціал змінено"))  # the value stays out: the audit is plain text
    return True
