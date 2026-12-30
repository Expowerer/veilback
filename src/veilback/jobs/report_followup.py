"""The repeated reminder of 0296 in the mail queue. Runs as `surveys_notify`; the letter names no person and no score."""
from veilback.core import notify as n
from veilback.core.report_followup import due


def queue(conn, now, add) -> int:
    """`add` = notify_sender._queue. A workday, at the slot; a letter is counted only when it was queued."""
    today = n.today_kyiv(now)
    slot = n.slot_label(today)
    if not n.is_workday(today) or not n.slot_is_due(slot, now):
        return 0
    conn.execute("DELETE FROM report_followup_notice s WHERE NOT EXISTS "
                 "(SELECT 1 FROM report_followup f WHERE f.cycle_id = s.cycle_id)")  # the reports were purged
    queued = 0
    for r in conn.execute("SELECT w.cycle_id, w.person_key, w.email, w.since, coalesce(s.sent, 0) AS sent, s.last_on, "
                          "c.low_reminder_days AS every "
                          "FROM report_followup_waiting() w JOIN cycle c ON c.id = w.cycle_id LEFT JOIN report_followup_notice s "
                          "ON s.cycle_id = w.cycle_id AND s.person_key = w.person_key ORDER BY w.email").fetchall():
        if not due(n.today_kyiv(r["since"]), r["sent"], r["last_on"], today, r["every"]):
            continue
        with conn.transaction():
            if added := add(conn, n.FOLLOW_UP, r["cycle_id"], [r["email"]], slot):
                queued += added
                conn.execute("INSERT INTO report_followup_notice AS s (cycle_id, person_key, sent, last_on) "
                             "VALUES (%s, %s, 1, %s) ON CONFLICT (cycle_id, person_key) "
                             "DO UPDATE SET sent = s.sent + 1, last_on = excluded.last_on",
                             (r["cycle_id"], r["person_key"], today))
    return queued


def still_waits(conn, cycle_id, email) -> bool:
    """Read again before sending: confirmed, saved or closed meanwhile."""
    return conn.execute("SELECT 1 FROM report_followup_waiting() WHERE cycle_id = %s AND email = %s LIMIT 1",
                        (cycle_id, email)).fetchone() is not None
