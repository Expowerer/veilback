"""SQL of the personal assistant connections (migration 0106). Runs as `surveys_web`. A connection stores no right:
who the person is and what they may see is read again on every call."""
import hashlib

from veilback.web.repo_report import ME

MAX_ACTIVE = 3
MAX_DAYS = 90
_ACTIVE = "revoked_at IS NULL AND expires_at > now()"
# A cycle an assistant may read at all: switched on when it was launched, published, and the level that allows
# download (a cycle that forbids taking the report out forbids this too).
_OPEN = ("c.kind = '360' AND c.trial_owner IS NULL AND c.assistant_access AND c.report_access_level = 'full' "
         "AND c.status IN ('closed', 'released') AND c.access_closed_at IS NULL")


def secret_hash(secret: str) -> bytes:
    return hashlib.sha256(secret.encode()).digest()  # the secret is 256 random bits: no salt or stretching needed


def person_key(conn, email):
    row = conn.execute("SELECT person_key FROM directory WHERE lower(work_email) = lower(%s)", (email,)).fetchone()
    return row["person_key"] if row else None


def email_of(conn, key):
    row = conn.execute("SELECT work_email FROM directory WHERE person_key = %s", (key,)).fetchone()
    return row["work_email"] if row else None


def language(conn, key) -> str:
    row = conn.execute("SELECT lang FROM person_language WHERE person_key = %s", (key,)).fetchone()
    return row["lang"] if row else "uk"


def list_active(conn, email):
    return conn.execute(
        "SELECT id, name, created_at, expires_at, last_used_at FROM assistant_connection "
        "WHERE person_key = " + ME + " AND " + _ACTIVE + " ORDER BY created_at", (email,)).fetchall()


def create(conn, key, tenant_id, account_id, name, secret, days) -> bool:
    """False = the person already has MAX_ACTIVE active connections."""
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 106))", (key,))  # two tabs at once
        n = conn.execute("SELECT count(*)::integer AS n FROM assistant_connection WHERE person_key = %s AND " + _ACTIVE,
                         (key,)).fetchone()["n"]
        if n >= MAX_ACTIVE:
            return False
        conn.execute(
            "INSERT INTO assistant_connection (person_key, tenant_id, account_id, name, secret_hash, expires_at) "
            "VALUES (%s, %s, %s, %s, %s, now() + make_interval(days => %s))",
            (key, tenant_id, account_id, name, secret_hash(secret), days))
    return True


def revoke(conn, email, connection_id) -> None:
    """Only the person's own; anything else changes nothing."""
    conn.execute("UPDATE assistant_connection SET revoked_at = now() "
                 "WHERE id = %s AND revoked_at IS NULL AND person_key = " + ME, (connection_id, email))


def use(conn, secret):
    """The live connection of this secret (marked as used now), or None: unknown, revoked and expired are one answer."""
    return conn.execute(
        "UPDATE assistant_connection SET last_used_at = now() WHERE secret_hash = %s AND " + _ACTIVE
        + " RETURNING id, person_key, tenant_id, account_id", (secret_hash(secret),)).fetchone()


def new_rules_ids(conn) -> set:
    """The cycles launched under the rules of 0190: there an assistant answers only about the person's own report."""
    return {r["id"] for r in conn.execute("SELECT id FROM cycle WHERE owner_rules").fetchall()}


def open_cycle(conn, cycle_id):
    """{id, name, published} of a cycle an assistant may read, or None."""
    return conn.execute(
        """SELECT c.id, c.name, max(r.released_at) AS published FROM cycle c JOIN report r ON r.cycle_id = c.id
            WHERE c.id = %s AND r.released_at IS NOT NULL AND """ + _OPEN + " GROUP BY c.id, c.name",
        (cycle_id,)).fetchone()


def open_cycle_ids(conn) -> set:
    return {r["id"] for r in conn.execute("SELECT c.id FROM cycle c WHERE " + _OPEN).fetchall()}
