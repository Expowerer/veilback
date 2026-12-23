"""Seeding and reading encrypted report values in database tests (0095), with the run's throwaway key."""
import json

from psycopg.rows import tuple_row

from veilback.core import report_crypto as rc
from veilback.web import report_seal


def cycle_seal(conn, cycle_id):
    """The cycle's seal, making its data key the first time. `conn` = an owner / admin connection."""
    with conn.cursor(row_factory=tuple_row) as cur:
        have = cur.execute("SELECT 1 FROM cycle_report_key WHERE cycle_id = %s", (str(cycle_id),)).fetchone()
    return (report_seal.for_cycle(conn, cycle_id) if have
            else report_seal.new_cycle_key(conn, cycle_id, rc.public_of(report_seal.private_key())))


def sealed(conn, cycle_id, person, value, column="payload"):
    """JSON text to put into an encrypted column (plain on a test database that is still older than 0095)."""
    with conn.cursor(row_factory=tuple_row) as cur:
        if cur.execute("SELECT to_regclass('cycle_report_key')").fetchone()[0] is None:
            return json.dumps(value, ensure_ascii=False) if column == "payload" else value
    return cycle_seal(conn, cycle_id).seal(person, column, value)


def opened(conn, cycle_id, person, envelope, column="payload"):
    return report_seal.for_cycle(conn, cycle_id).open(person, column, envelope)
