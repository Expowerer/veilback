"""SQL of the «change one's mind» screen (migration 0076). Runs as `surveys_web`, which only calls narrow definer
functions: it has no DELETE on a cycle and none on answers. Every write returns a short code, 'ok' on success."""
from veilback.core import db_guard


def get_cycle(conn, cycle_id):
    return conn.execute(
        """SELECT c.id, c.name, c.status, c.kind, c.real_run, c.closes_at, c.archived_at, c.owner_rules, w.series_id,
                  r.reason AS cancel_reason, p.abandon_reason,
                  (EXISTS (SELECT 1 FROM report x WHERE x.cycle_id = c.id)
                   OR EXISTS (SELECT 1 FROM pulse_result y WHERE y.cycle_id = c.id)) AS opened
             FROM cycle c LEFT JOIN pulse_wave w ON w.cycle_id = c.id
             LEFT JOIN cycle_cancel_request r ON r.cycle_id = c.id
             LEFT JOIN published_counts p ON p.cycle_id = c.id
            WHERE c.id = %s""", (cycle_id,)).fetchone()


def get_series(conn, series_id):
    return conn.execute(
        """SELECT s.id, s.name, EXISTS (SELECT 1 FROM pulse_wave w JOIN cycle c ON c.id = w.cycle_id
                                         WHERE w.series_id = s.id AND c.status <> 'draft') AS launched
             FROM pulse_series s WHERE s.id = %s""", (series_id,)).fetchone()


def _call(conn, sql, params) -> str:
    """One definer function inside a transaction, under the lock that serialises status changes with the aggregation."""
    with conn.transaction():
        db_guard.take_transition_lock(conn)
        return conn.execute(sql, params).fetchone()["code"]


def delete_draft(conn, cycle_id, actor, typed_name) -> str:
    return _call(conn, "SELECT delete_draft_cycle(%s, %s, %s) AS code", (cycle_id, actor, typed_name))


def delete_finished(conn, cycle_id, actor, typed_name) -> str:
    """An archived cycle with everything it holds (0142); its audit rows stay."""
    return _call(conn, "SELECT delete_finished_cycle(%s, %s, %s) AS code", (cycle_id, actor, typed_name))


def delete_series(conn, series_id, actor, typed_name) -> str:
    return _call(conn, "SELECT delete_pulse_series(%s, %s, %s) AS code", (series_id, actor, typed_name))


def rename(conn, cycle_id, actor, name) -> str:
    return _call(conn, "SELECT rename_cycle(%s, %s, %s) AS code", (cycle_id, actor, name))


def move_deadline(conn, cycle_id, actor, closes_at) -> str:
    return _call(conn, "SELECT move_deadline(%s, %s, %s) AS code", (cycle_id, actor, closes_at))


def move_real_deadline(conn, cycle_id, actor, closes_at, typed_name) -> str:
    return _call(conn, "SELECT move_real_deadline(%s, %s, %s, %s) AS code", (cycle_id, actor, closes_at, typed_name))


def request_cancel(conn, cycle_id, actor, typed_name, reason) -> str:
    return _call(conn, "SELECT request_cycle_cancel(%s, %s, %s, %s) AS code", (cycle_id, actor, typed_name, reason))
