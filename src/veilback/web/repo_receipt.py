"""SQL of the receipt check (RULES T5). Runs as `surveys_web`: SELECT on `receipt` only. The list holds hashes
of counted ballots, nothing about who sent them."""


def is_participant(conn, email, cycle_id) -> bool:
    """T5: only a person who takes part in the cycle (as reviewer or reviewee) may download its receipt list."""
    return conn.execute(
        """SELECT 1 FROM participant WHERE cycle_id = %s
              AND (lower(reviewer) = lower(%s) OR lower(reviewee) = lower(%s)) LIMIT 1""",
        (cycle_id, email, email),
    ).fetchone() is not None


def list_receipts(conn, cycle_id) -> list[str]:
    """The whole list, sorted, as hex (T5)."""
    return [bytes(r["receipt_hash"]).hex() for r in conn.execute(
        "SELECT receipt_hash FROM receipt WHERE cycle_id = %s ORDER BY receipt_hash", (cycle_id,)).fetchall()]


def has_reports(conn, cycle_id) -> bool:
    """T6: a cycle with reports is aggregated even if it received no ballot."""
    return conn.execute("SELECT 1 FROM report WHERE cycle_id = %s LIMIT 1", (cycle_id,)).fetchone() is not None
