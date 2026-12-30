"""SQL of the progress screen. Runs as `surveys_web`. Reads the names of who was asked and the range the sender job stored
(0180). It must not read `participant.done` or `issuance`: a page that counts at the moment it is opened tells one person
apart to whoever can add somebody between two looks. The one list by name (0206) is made by the database, only after the
answers are destroyed."""
from veilback.web.holders import is_system_person


def list_cycles(conn):
    """Cycles that have started (a draft has no participation yet), newest launch first."""
    return conn.execute(
        """SELECT id, name, status, launched_at, closes_at FROM cycle
            WHERE status <> 'draft' AND kind = '360' AND trial_owner IS NULL ORDER BY launched_at DESC NULLS LAST, name"""
    ).fetchall()


def get_cycle(conn, cycle_id):
    return conn.execute("SELECT id, name, status, launched_at, closes_at, access_closed_at, owner_rules, real_run, test_keys, EXISTS (SELECT 1 FROM cycle_cancel_request q "
                        "WHERE q.cycle_id = cycle.id) AS cancelling FROM cycle WHERE id = %s", (cycle_id,)).fetchone()


def answers_warning(conn, cycle_id) -> str | None:
    """'short' | 'ok' | 'small' as of the last daily snapshot (0105), None before the first one. Never computed here."""
    row = conn.execute("SELECT state FROM answers_warning WHERE cycle_id = %s", (cycle_id,)).fetchone()
    return row["state"] if row else None


def fill_range(conn, cycle_id):
    """{range: 'few' | 'less' | 'half', day} as of the last daily count (0180), None before the first one."""
    return conn.execute("SELECT range, day FROM fill_range WHERE cycle_id = %s", (cycle_id,)).fetchone()


def participation_access(conn, email, cycle_id) -> bool:
    """0206: the signed-in person is on the HR list of this cycle and the list of participation may be opened now."""
    if is_system_person(email):  # a stored row of the HR list opens nothing for them
        return False
    return conn.execute("SELECT participation_access(%s, %s) AS a", (email, cycle_id)).fetchone()["a"] == "yes"


def participation(conn, email, cycle_id) -> list[dict]:
    """0206: {name, state} of every person asked to answer; empty under 10 people. Writes the log row itself."""
    return conn.execute("SELECT name, state FROM participation_list(%s, %s)", (email, cycle_id)).fetchall()


def reviewer_rows(conn, cycle_id):
    """One row per person who has approved forms to fill: who was asked, nothing about whether they have answered."""
    return conn.execute(
        """SELECT lower(p.reviewer) AS email, coalesce(d.display_name, p.reviewer) AS name, d.department,
                  (d.work_email IS NULL AND NOT EXISTS (SELECT 1 FROM external_reviewer x WHERE x.cycle_id = p.cycle_id
                       AND x.email = lower(p.reviewer))) AS left_company  -- not an outside reviewer either
             FROM participant p LEFT JOIN directory d ON lower(d.work_email) = lower(p.reviewer)
            WHERE p.cycle_id = %s AND p.approved
            GROUP BY lower(p.reviewer), p.reviewer, p.cycle_id, d.work_email, d.display_name, d.department
            ORDER BY name""", (cycle_id,)).fetchall()
