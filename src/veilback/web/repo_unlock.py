"""Unlock windows (RULES U1, U3, U6, U9): the SQL the web app runs as `surveys_web`. It opens and cancels windows, reads the
worker's PUBLIC key for the holder page, and stores each holder's already-encrypted share once. It never writes the window
key (the DB grant allows only the worker) and never reads a share's ciphertext back. Audit details are fixed text."""
import psycopg

from veilback.core.cycle_kind import step_refusal
from veilback.web.holders import IN_DIRECTORY, Refused, audit


ME = "(SELECT d.person_key FROM directory d WHERE lower(d.work_email) = lower(%s))"  # the signed-in PERSON (U3)
# opened and not published yet: a fully published 360 cycle has nothing left to do on the unlock page
DONE = ("((c.kind = 'pulse' OR c.status <> 'released') AND EXISTS (SELECT 1 FROM unlock_window uw "
        "WHERE uw.cycle_id = c.id AND uw.status = 'done'))")


def _admitted(rows, mode) -> list:
    """The rows this process may act on, by the same rule as every unlock step. Real mode lists 360 cycles only: a pulse wave
    is test / dev only (the 0059 CHECK already keeps it from being real)."""
    return [r for r in rows if step_refusal(r, mode) is None and (mode != "real" or r["kind"] == "360")]


def closed_cycles(conn, mode):
    """Closed cycles with the G7 close marker that run mode `mode` may act on, with the U1a marker as `reshuffled`; plus
    cycles whose last unlock finished (shown read-only as «результати відкрито»). Test / dev also lists a closed cycle whose
    marker is not written yet (`flushed` false), so the page can say the relay is still passing answers on."""
    return _admitted(conn.execute(
        """SELECT c.id, c.name, c.kind, c.real_run, EXISTS (SELECT 1 FROM cycle_reshuffled s WHERE s.cycle_id = c.id) AS reshuffled, c.test_keys,
                  EXISTS (SELECT 1 FROM cycle_flushed f WHERE f.cycle_id = c.id) AS flushed
             FROM cycle c
            WHERE c.trial_owner IS NULL AND ((c.status = 'closed' AND (%s OR EXISTS (SELECT 1 FROM cycle_flushed f WHERE f.cycle_id = c.id))
                   AND NOT EXISTS (SELECT 1 FROM report r WHERE r.cycle_id = c.id)
                   AND NOT EXISTS (SELECT 1 FROM published_counts p WHERE p.cycle_id = c.id AND p.destroyed > 0))
                  OR """ + DONE + """)
            ORDER BY c.name""", (mode != "real",)).fetchall(), mode)  # an already aggregated cycle gets no window (U1; the 0023 trigger agrees)


def my_holder_cycles(conn, email, mode):
    return _admitted(conn.execute(
        """SELECT c.id, c.name, c.kind, c.real_run, h.idx FROM cycle_holder h JOIN cycle c ON c.id = h.cycle_id
            WHERE h.person_key = """ + ME + """ AND (c.status = 'closed' OR """ + DONE + """) AND """ + IN_DIRECTORY + " ORDER BY c.name",
        (email,)).fetchall(), mode)  # U3-L: a holder who has left (not in the directory copy) keeps no screen


def expire_due(conn) -> int:
    """U1: a window past its 48 h is expired and every share of it deleted (the worker does the same when it runs)."""
    with conn.transaction():
        rows = conn.execute("UPDATE unlock_window SET status = 'expired' WHERE status = 'open' AND expires_at <= now() "
                            "RETURNING id, cycle_id").fetchall()
        for r in rows:
            conn.execute("DELETE FROM unlock_share WHERE window_id = %s", (r["id"],))
            audit(conn, r["cycle_id"], "unlock_expire", "portal", "window expired, shares deleted")
    return len(rows)


def last_window(conn, cycle_id):
    return conn.execute(
        """SELECT id, status, opened_by, opened_at, expires_at, result_message, worker_public_key IS NOT NULL AS has_key,
                  worker_image, worker_fingerprint, worker_public_key, worker_signature,
                  floor(extract(epoch FROM expires_at))::bigint AS expires_epoch,
                  opened_at < now() - interval '2 minutes' AS waited
             FROM unlock_window WHERE cycle_id = %s ORDER BY opened_at DESC LIMIT 1""", (cycle_id,)).fetchone()


def service_state(conn):
    """0102, real mode: the registered service key and its heartbeat, or None when no service key is registered.
    `reported` = a service serving real windows has run here; `stale` = not within 5 minutes."""
    return conn.execute(
        """SELECT k.public_key, s.last_seen IS NOT NULL AS reported,
                  coalesce(s.last_seen < now() - interval '5 minutes', true) AS stale
             FROM unlock_service_key k LEFT JOIN unlock_service_status s ON true""").fetchone()


def vacuumed(conn, cycle_id) -> bool:
    return conn.execute("SELECT 1 FROM cycle_vacuumed WHERE cycle_id = %s", (cycle_id,)).fetchone() is not None


def window_holders(conn, cycle_id, window_id):
    """U6: each holder as confirmed (time) or waiting; never share content."""
    return conn.execute(
        """SELECT h.idx, coalesce(d.display_name, h.email) AS name, s.received_at, d.work_email IS NULL AS "left"
             FROM cycle_holder h LEFT JOIN directory d ON lower(d.work_email) = h.email
             LEFT JOIN unlock_share s ON s.window_id = %s AND s.idx = h.idx
            WHERE h.cycle_id = %s ORDER BY h.idx""", (window_id, cycle_id)).fetchall()


def unlock_progress(conn, cycle_id):
    """What the one-button unlock waits for: the cycle's status, the U1a marker and how many seats the open window holds."""
    return conn.execute(
        """SELECT c.status, EXISTS (SELECT 1 FROM cycle_reshuffled s WHERE s.cycle_id = c.id) AS reshuffled,
                  (SELECT count(*) FROM unlock_share u JOIN unlock_window w ON w.id = u.window_id
                    WHERE w.cycle_id = c.id AND w.status = 'open') AS shares,
                  (SELECT count(*) FROM wrapped_share ws WHERE ws.cycle_id = c.id) AS seats
             FROM cycle c WHERE c.id = %s""", (cycle_id,)).fetchone()


def open_window(conn, cycle_id, actor):
    """U1: closed cycle with the close marker, one open window at a time (the DB trigger and unique index agree)."""
    try:
        with conn.transaction():
            wid = conn.execute("INSERT INTO unlock_window (cycle_id, opened_by) VALUES (%s, %s) RETURNING id",
                               (cycle_id, actor)).fetchone()["id"]
            audit(conn, cycle_id, "unlock_open", actor, "window opened, 48 h")
    except psycopg.errors.UniqueViolation:
        raise Refused("Для цього циклу вже є відкрите вікно.") from None
    except psycopg.errors.RaiseException:
        raise Refused("Вікно можна відкрити лише для закритого циклу після завершення передачі відповідей "
                      "і перемішування відповідей (запускає оператор на сервері), який ще не агрегований.") from None
    return wid


def cancel_window(conn, cycle_id, actor) -> bool:
    """U1: cancelling deletes every share of the window; the cycle stays locked."""
    with conn.transaction():
        row = conn.execute("UPDATE unlock_window SET status = 'cancelled' WHERE cycle_id = %s AND status = 'open' "
                           "RETURNING id", (cycle_id,)).fetchone()
        if row is None:
            return False
        conn.execute("DELETE FROM unlock_share WHERE window_id = %s", (row["id"],))
        audit(conn, cycle_id, "unlock_cancel", actor, "window cancelled, shares deleted")
    return True


def holder_window_data(conn, cycle_id, email):
    """U4: everything the holder's browser needs: the open window and its published one-time PUBLIC key, the holder's own
    slot and K4 wrapped share, and the cycle's published fingerprint. None when no window is waiting for this holder."""
    return conn.execute(
        """SELECT w.id AS window_id, w.worker_public_key, h.idx, s.ciphertext AS wrapped, k.hpke_fingerprint AS cycle_fp,
                  w.worker_image, w.worker_signature, floor(extract(epoch FROM w.expires_at))::bigint AS expires,
                  EXISTS (SELECT 1 FROM unlock_share u WHERE u.window_id = w.id AND u.idx = h.idx) AS confirmed
             FROM unlock_window w
             JOIN cycle_holder h ON h.cycle_id = w.cycle_id AND h.person_key = """ + ME + """
             JOIN wrapped_share s ON s.cycle_id = w.cycle_id AND s.idx = h.idx
             JOIN cycle_key k ON k.cycle_id = w.cycle_id
            WHERE w.cycle_id = %s AND w.status = 'open' AND w.expires_at > now() AND w.worker_public_key IS NOT NULL
              AND """ + IN_DIRECTORY, (email, cycle_id)).fetchone()  # U3-L: a leaver gets no window data


def add_share(conn, cycle_id, window_id, email, ciphertext: bytes, test_seat=None) -> None:
    """U5, U6: store the ciphertext once. The DB trigger checks the holder, the open window and the published key; the
    window must belong to the cycle of the URL, so the admission check, the slot and the audit row all name one cycle.
    `test_seat` (only veilback.web.testkeys.unlock, after its admission checks) names the seat of a synthetic holder, who
    is no directory person: the seat comes from the caller and the 0057 trigger still checks it against a test_keys cycle."""
    if conn.execute("SELECT 1 FROM unlock_window WHERE id = %s AND cycle_id = %s", (window_id, cycle_id)).fetchone() is None:
        raise Refused("Немає відкритого вікна з опублікованим ключем для вас.")
    row = {"idx": int(test_seat)} if test_seat is not None else conn.execute(
        "SELECT h.idx FROM cycle_holder h WHERE h.cycle_id = %s AND h.person_key = " + ME + " AND " + IN_DIRECTORY,
        (cycle_id, email)).fetchone()  # U3-L
    if row is None:
        raise Refused("Вас не призначено тримачем цього циклу.", 403)
    try:
        with conn.transaction():
            conn.execute("INSERT INTO unlock_share (window_id, idx, holder_email, ciphertext) "
                         "VALUES (%s, %s, lower(%s), %s)", (window_id, row["idx"], email, ciphertext))
            conn.execute("INSERT INTO cycle_audit (cycle_id, action, actor, holder, detail) "
                         "VALUES (%s, 'unlock_share', %s, lower(%s), 'share received')", (cycle_id, email, email))
    except psycopg.errors.UniqueViolation:
        raise Refused("Ви вже підтвердили в цьому вікні; частину ключа замінити не можна.") from None
    except psycopg.errors.RaiseException:
        raise Refused("Немає відкритого вікна з опублікованим ключем для вас.") from None
