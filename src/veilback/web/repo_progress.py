"""SQL of the progress screen. Runs as `surveys_web`. Reads only the participant rows (with the G5 done flag),
the issuance rows and the directory: never any answer data."""


def list_cycles(conn):
    """Cycles that have started (a draft has no participation yet), newest launch first."""
    return conn.execute(
        """SELECT id, name, status, launched_at, closes_at FROM cycle
            WHERE status <> 'draft' AND kind = '360' ORDER BY launched_at DESC NULLS LAST, name"""
    ).fetchall()


def get_cycle(conn, cycle_id):
    return conn.execute("SELECT id, name, status, launched_at, closes_at FROM cycle WHERE id = %s",
                        (cycle_id,)).fetchone()


def answers_warning(conn, cycle_id) -> str | None:
    """'short' | 'ok' | 'small' as of the last daily snapshot (0105), None before the first one. Never computed here."""
    row = conn.execute("SELECT state FROM answers_warning WHERE cycle_id = %s", (cycle_id,)).fetchone()
    return row["state"] if row else None


def reviewer_rows(conn, cycle_id):
    """One row per person who has approved forms to fill: how many they have (`assigned`), how many are done (G5
    flag), how many ballots were issued to them. Counts of the person's OWN tasks, nothing about what was answered."""
    return conn.execute(
        """SELECT lower(p.reviewer) AS email, coalesce(d.display_name, p.reviewer) AS name, d.department,
                  (d.work_email IS NULL AND NOT EXISTS (SELECT 1 FROM external_reviewer x WHERE x.cycle_id = p.cycle_id
                       AND x.email = lower(p.reviewer))) AS left_company,  -- not an outside reviewer either
                  count(*)::integer AS assigned, (count(*) FILTER (WHERE p.done))::integer AS done,
                  (SELECT count(*) FROM issuance i
                    WHERE i.cycle_id = p.cycle_id AND lower(i.reviewer) = lower(p.reviewer))::integer AS issued
             FROM participant p LEFT JOIN directory d ON lower(d.work_email) = lower(p.reviewer)
            WHERE p.cycle_id = %s AND p.approved
            GROUP BY lower(p.reviewer), p.reviewer, p.cycle_id, d.work_email, d.display_name, d.department
            ORDER BY name""", (cycle_id,)).fetchall()
