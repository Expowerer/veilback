"""SQL of a person opening their own report to one more reader (migration 0300). Runs as `surveys_web`, which writes
nothing here: who may open, take back and read is decided inside the database functions."""

ME = "(SELECT d.person_key FROM directory d WHERE lower(d.work_email) = lower(%s))"


def mine(conn, email, cycle_id, reviewee) -> bool:
    """The report is the signed-in person's own and may be opened to somebody now."""
    return conn.execute("SELECT report_self_share_mine(%s, %s, %s) AS r",
                        (email, cycle_id, reviewee)).fetchone()["r"] is not None


def choices(conn, email, cycle_id, reviewee) -> list:
    return conn.execute("SELECT email, name, kind FROM report_self_share_choices(%s, %s, %s) ORDER BY name, email",
                        (email, cycle_id, reviewee)).fetchall()


def history(conn, email, cycle_id, reviewee) -> list:
    return conn.execute("SELECT * FROM report_self_share_history(%s, %s, %s)", (email, cycle_id, reviewee)).fetchall()


def protected(conn, email, cycle_id) -> bool:
    """The signed-in person's report in this cycle is closed to everybody of HR."""
    return conn.execute("SELECT report_self_share_protected(%s, " + ME + ") AS r",
                        (cycle_id, email)).fetchone()["r"]


def create(conn, email, cycle_id, reviewee, recipient, until) -> str:
    return conn.execute("SELECT report_self_share_create(%s, %s, %s, %s, %s) AS r",
                        (email, cycle_id, reviewee, recipient, until)).fetchone()["r"]


def withdraw(conn, email, share_id) -> bool:
    return conn.execute("SELECT report_self_share_withdraw(%s, %s) AS ok", (email, share_id)).fetchone()["ok"]


def live(conn, email, share_id):
    """The access while this person may use it, or None. Writes nothing."""
    return conn.execute("SELECT cycle_id, reviewee, kind, until_day FROM report_self_share_live "
                        "WHERE id = %s AND recipient_person = " + ME, (share_id, email)).fetchone()


def open_report(conn, email, share_id):
    """One opening by the reader, written for the person to see; None = refused."""
    if not conn.execute("SELECT report_self_share_open(%s, %s) AS ok", (email, share_id)).fetchone()["ok"]:
        return None
    return live(conn, email, share_id)


def opened_to_me(conn, email) -> list:
    return conn.execute(
        """SELECT l.id, l.until_day, c.name AS cycle_name, COALESCE(d.display_name, l.reviewee) AS reviewee_name
             FROM report_self_share_live l JOIN cycle c ON c.id = l.cycle_id
             JOIN report r ON r.cycle_id = l.cycle_id AND r.reviewee = l.reviewee
             LEFT JOIN directory d ON d.person_key = r.reviewee_person
            WHERE c.access_closed_at IS NULL AND l.recipient_person = """ + ME + """
            ORDER BY l.created_at DESC, l.id""", (email,)).fetchall()
