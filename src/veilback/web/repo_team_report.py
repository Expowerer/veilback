"""SQL of the team report (screens/team_report.py). Runs as `surveys_web`. Read queries only.

The team of a cycle = the people whose manager this reader was when the cycle was launched (`report_recipient`, 0104; in an
older cycle the manager recorded on the published report), never today's directory. `MAY_OPEN` is the right to open one
report as its manager, now and in that cycle: the test of `repo_report.is_manager_of`, without the reader's own report.
Everything else about a member (no report, not checked yet, left, archived) comes back as the same bare row."""
from veilback.web import report_seal
from veilback.web.repo_report import MANAGER_MAY_READ, ME, NOT_MINE, OPEN_REPORT, RECIPIENT, STILL_HERE

# For a query with `report r JOIN cycle c` that also carries OPEN_REPORT. Parameters: the reader's address three times.
MAY_OPEN = ("(c.kind = '360' AND c.status IN ('closed', 'released') AND " + MANAGER_MAY_READ + " AND " + RECIPIENT
            + " AND NOT r.reviewee_left AND " + STILL_HERE + " AND " + NOT_MINE
            # 0190: a team figure is made of published reports, never of one about a person of HR
            + " AND (NOT c.owner_rules OR (r.released_at IS NOT NULL"
            + " AND NOT report_is_protected(r.cycle_id, r.reviewee_person))))")
_CYCLE = "SELECT c.id, c.name, c.launched_at, c.score_rules, c.owner_rules FROM cycle c WHERE c.trial_owner IS NULL AND "
_HAS_ONE = "EXISTS (SELECT 1 FROM report r WHERE r.cycle_id = c.id AND " + OPEN_REPORT + " AND " + MAY_OPEN


def cycles(conn, email) -> list[dict]:
    """The cycles with at least one report this reader may open as a manager, newest first."""
    return conn.execute(_CYCLE + _HAS_ONE + ") ORDER BY c.launched_at DESC NULLS LAST, c.id",
                        (email, email, email)).fetchall()


def previous(conn, email, cycle_id, people) -> dict | None:
    """The latest cycle launched before this one, of the same run kind, in which this reader may open the report of at
    least one of `people` (person keys)."""
    return conn.execute(
        _CYCLE + _HAS_ONE + """ AND r.reviewee_person = ANY(%s))
              AND EXISTS (SELECT 1 FROM cycle t WHERE t.id = %s AND c.launched_at < t.launched_at
                             AND c.real_run IS NOT DISTINCT FROM t.real_run)
            ORDER BY c.launched_at DESC, c.id LIMIT 1""", (email, email, email, list(people), cycle_id)).fetchone()


def team(conn, email, cycle_id) -> dict[str, dict]:
    """{key: {"name", "can_open": True, "reviewee", "payload", "calibrated"}} of the reports this reader may open, and
    {key: {"name", "can_open": False}} for the rest of the team, by name."""
    rows = conn.execute(
        """SELECT r.reviewee_person AS key, r.reviewee, r.link_key, h.display_name AS name, r.payload, r.calibrated
             FROM report r JOIN cycle c ON c.id = r.cycle_id JOIN directory h ON h.person_key = r.reviewee_person
            WHERE r.cycle_id = %s AND """ + OPEN_REPORT + " AND " + MAY_OPEN, (cycle_id, email, email, email)).fetchall()
    out = {}
    if rows:
        seal = report_seal.for_cycle(conn, cycle_id)
        out = {r["key"]: {**seal.open_row(r, r["reviewee"]), "can_open": True} for r in rows}
    seen = {r["reviewee"].lower() for r in rows}
    for r in conn.execute(
            """SELECT x.reviewee, COALESCE(p.person_key, g.person_key, 'address ' || x.reviewee) AS key,
                      COALESCE(p.display_name, g.display_name, x.reviewee) AS name
                 FROM report_recipient x
                 LEFT JOIN LATERAL (SELECT d.person_key, d.display_name FROM directory d
                                      JOIN cycle_reviewee_person s ON s.cycle_id = x.cycle_id AND s.person_key = d.person_key
                                     WHERE lower(d.work_email) = x.reviewee LIMIT 1) p ON true
                 LEFT JOIN LATERAL (SELECT l.person_key, l.display_name FROM directory_left l
                                      JOIN cycle_reviewee_person s ON s.cycle_id = x.cycle_id AND s.person_key = l.person_key
                                     WHERE lower(l.work_email) = x.reviewee LIMIT 1) g ON true
                WHERE x.cycle_id = %s AND x.person_key = """ + ME + " AND x.reviewee <> lower(%s)",
            (cycle_id, email, email)).fetchall():
        if r["reviewee"] not in seen and r["key"] not in out:
            out[r["key"]] = {"name": r["name"], "can_open": False}
    return dict(sorted(out.items(), key=lambda item: (item[1]["name"].casefold(), item[0])))
