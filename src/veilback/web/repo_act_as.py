"""SQL of «Діяти як…» (migration 0216). Runs as `surveys_web`, which has no right on the session table: only these
functions, and each of them checks again what the database can know."""
from veilback.i18n import tr

NOTE = "У циклі є відповіді, внесені в режимі тестування."


def possible(conn) -> bool:
    """False for good once a cycle was launched as real in this database."""
    return conn.execute("SELECT act_as_possible() AS ok").fetchone()["ok"]


def start(conn, admin, target, seconds) -> str | None:
    row = conn.execute("SELECT act_as_start(%s, %s, %s) AS id", (admin, target, seconds)).fetchone()
    return str(row["id"]) if row["id"] else None


def person(conn, ident, admin) -> str | None:
    """The acted person's address while this acting of this admin is alive."""
    return conn.execute("SELECT act_as_person(%s, %s) AS e", (ident, admin)).fetchone()["e"]


def request(conn, ident, admin) -> bool:
    return conn.execute("SELECT act_as_request(%s, %s) AS ok", (ident, admin)).fetchone()["ok"]


def stop(conn, ident) -> bool:
    return conn.execute("SELECT act_as_stop(%s) AS ok", (ident,)).fetchone()["ok"]


def tag(conn, ident) -> None:
    """Tells the database that this connection serves an acting request (its own refusals and the mark of a cycle)."""
    conn.execute("SELECT set_config('surveys.act_as', %s, false)", (ident,))


def untag(conn) -> None:
    conn.execute("SELECT set_config('surveys.act_as', '', false)")


def note(conn, cycle_id) -> str | None:
    """The permanent mark of a cycle that holds an answer sent while acting, whatever the setting says today."""
    row = conn.execute("SELECT 1 AS acted FROM cycle_acted WHERE cycle_id = %s", (str(cycle_id),)).fetchone()
    return tr(NOTE) if row else None
