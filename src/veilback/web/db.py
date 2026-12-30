"""Connection to the surveys database (RULES W1): the web app connects only as `surveys_web`."""
import psycopg
from psycopg.rows import dict_row

from veilback.core import db_guard, protocol, schema_check

WEB_ROLE = "surveys_web"


def check_role(current_user: str) -> None:
    if current_user != WEB_ROLE:
        raise RuntimeError(f"surveys web must connect as {WEB_ROLE}, not {current_user!r}")


_namespace_ok = False


def connect(database_url: str):
    global _namespace_ok
    conn = psycopg.connect(database_url, row_factory=dict_row, autocommit=True)
    try:
        db_guard.check_target(conn)
        check_role(conn.execute("SELECT current_user AS u").fetchone()["u"])
        if not _namespace_ok:  # once per process: the crypto label namespace must match the database's
            protocol.check_db(conn)
            schema_check.check(conn)
            _namespace_ok = True
    except Exception:
        conn.close()
        raise
    return conn
