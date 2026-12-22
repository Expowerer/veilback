"""SQL of report sharing (migration 0072). Runs as `surveys_web`, which has no write privilege here: who may share,
withdraw and open is decided inside the database functions, which also write the audit rows. Lists read only
`report_share_live`. The signed-in address is only used to look the person up."""

ME = "(SELECT d.person_key FROM directory d WHERE lower(d.work_email) = lower(%s))"


def section(conn, email, cycle_id, reviewee) -> dict | None:
    """The sharing block of a report page for this viewer, or None (nothing to do and nothing to see). The person the
    report is about sees every live access to it, and the ended and withdrawn ones (0079); a giver sees their own."""
    relation = conn.execute("SELECT report_share_relation(%s, %s, %s) AS r", (email, cycle_id, reviewee)).fetchone()["r"]
    shares = conn.execute(
        """SELECT l.id, l.relation, l.created_at, l.expires_at, COALESCE(d.display_name, d.work_email) AS name,
                  l.shared_by_person = me.person_key AS mine
             FROM report_share_live l
             JOIN report r ON r.cycle_id = l.cycle_id AND r.reviewee = l.reviewee
             JOIN directory me ON lower(me.work_email) = lower(%s)
             JOIN directory d ON d.person_key = l.recipient_person
            WHERE l.cycle_id = %s AND lower(l.reviewee) = lower(%s)
              AND (r.reviewee_person = me.person_key OR l.shared_by_person = me.person_key)
            ORDER BY l.created_at, l.id""", (email, cycle_id, reviewee)).fetchall()
    ended = conn.execute("SELECT * FROM report_share_ended(%s, %s, %s)", (email, cycle_id, reviewee)).fetchall()
    if relation is None and not shares and not ended:
        return None
    people = []
    if relation is not None:  # never the viewer or the person the report is about
        people = conn.execute(
            """SELECT lower(d.work_email) AS email, d.display_name AS name, d.department FROM directory d
                WHERE d.person_key IS NOT NULL AND d.person_key IS DISTINCT FROM """ + ME + """
                  AND d.person_key IS DISTINCT FROM (SELECT r.reviewee_person FROM report r
                                                      WHERE r.cycle_id = %s AND lower(r.reviewee) = lower(%s))
                ORDER BY d.display_name, d.work_email""", (email, cycle_id, reviewee)).fetchall()
    return {"can_share": relation is not None, "shares": shares, "ended": ended, "people": people}


def share(conn, email, cycle_id, reviewee, recipient) -> str:
    return conn.execute("SELECT report_share_create(%s, %s, %s, %s) AS r",
                        (email, cycle_id, reviewee, recipient)).fetchone()["r"]


def withdraw(conn, email, share_id) -> bool:
    """False = not yours, already ended or not there."""
    return conn.execute("SELECT report_share_withdraw(%s, %s) AS ok", (email, share_id)).fetchone()["ok"]


def open_shared(conn, actor, share_id, viewed_as=None):
    """One view by the recipient: writes the audit row and returns (cycle_id, reviewee); None = refused."""
    if not conn.execute("SELECT report_share_open(%s, %s, %s) AS ok", (actor, share_id, viewed_as)).fetchone()["ok"]:
        return None
    return conn.execute("SELECT cycle_id, reviewee, expires_at FROM report_share_live WHERE id = %s",
                        (share_id,)).fetchone()


def shared_with_me(conn, email):
    return conn.execute(
        """SELECT l.id, l.created_at, l.expires_at, c.name AS cycle_name,
                  COALESCE(d.display_name, l.reviewee) AS reviewee_name,
                  COALESCE(g.display_name, g.work_email) AS giver_name
             FROM report_share_live l JOIN cycle c ON c.id = l.cycle_id
             JOIN report r ON r.cycle_id = l.cycle_id AND r.reviewee = l.reviewee
             LEFT JOIN directory d ON d.person_key = r.reviewee_person
             LEFT JOIN directory g ON g.person_key = l.shared_by_person
            WHERE l.recipient_person = """ + ME + """
            ORDER BY l.created_at DESC, l.id""", (email,)).fetchall()
