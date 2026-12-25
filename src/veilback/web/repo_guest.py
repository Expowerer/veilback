"""SQL of the outside-reviewer (guest) screens (migration 0069). Runs as `surveys_web`. Secrets arrive here already
hashed, except the value put into `notify_outbox.secret` for the mail job, which the web role cannot read back."""
from veilback.web import repo_nominate

GUEST_KINDS = ("guest_invite", "guest_code")
CODE_MINUTES = 10
CODE_TRIES = 5
CODES_PER_HOUR = 5
CODES_TOTAL = 30
LINK_DAYS = 60


class Refused(Exception):
    """The invitation was not created; `reason` is a fixed code. The transaction is rolled back."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def company_domain(conn, email) -> bool:
    """The address is on a domain (or a subdomain of one) that a directory address uses."""
    domain = email.rsplit("@", 1)[1]
    rows = conn.execute("SELECT DISTINCT split_part(lower(work_email), '@', 2) AS d FROM directory").fetchall()
    return any(r["d"] and (domain == r["d"] or domain.endswith("." + r["d"])) for r in rows)


def invite(conn, cycle_id, reviewee, email, name, actor, token_hash, pass_hash, token, max_peers) -> None:
    """Draft only, one transaction: the invitation, the approved peer row (cap + W4 of `add_peer`), the queued mail and
    an audit line without the address. Raises `Refused`."""
    with conn.transaction():
        cycle = conn.execute("SELECT status FROM cycle WHERE id = %s AND kind = '360' FOR UPDATE", (cycle_id,)).fetchone()
        if cycle is None or cycle["status"] != "draft":
            raise Refused("not_draft")
        if conn.execute("SELECT 1 FROM directory WHERE lower(work_email) = %s", (email,)).fetchone() is not None:
            raise Refused("directory")
        if company_domain(conn, email):
            raise Refused("domain")
        row = conn.execute(
            """INSERT INTO external_reviewer AS e
                      (cycle_id, email, display_name, invited_by, token_hash, pass_hash, token_expires_at)
               VALUES (%s, %s, %s, lower(%s), %s, %s, now() + make_interval(days => %s))
               ON CONFLICT (cycle_id, email) DO UPDATE
                  SET display_name = excluded.display_name, invited_by = excluded.invited_by, invited_at = now(),
                      consent_at = NULL, token_hash = excluded.token_hash, pass_hash = excluded.pass_hash,
                      token_expires_at = excluded.token_expires_at, revoked_at = NULL, code_hash = NULL,
                      code_expires_at = NULL, code_attempts = 0
                WHERE e.revoked_at IS NOT NULL
               RETURNING id""",
            (cycle_id, email, name, actor, token_hash, pass_hash, LINK_DAYS)).fetchone()
        if row is None:
            raise Refused("already")
        # approved in every reviewer mode: the admin's invitation is the decision
        if not repo_nominate.add_peer(conn, cycle_id, reviewee, email, actor, True, max_peers):
            raise Refused("peer")
        conn.execute("INSERT INTO notify_outbox (kind, cycle_id, recipient, slot, secret) "
                     "VALUES ('guest_invite', %s, %s, 'once', %s)", (cycle_id, email, token))
        _audit(conn, cycle_id, actor, "external reviewer invited")


def _audit(conn, cycle_id, actor, detail):
    conn.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, 'participants', %s, %s)",
                 (cycle_id, actor, detail))


def revoke(conn, cycle_id, guest_id, actor) -> bool:
    """Withdraw at any time. In a draft the peer row goes too; after launch it stays (N6) but nobody can sign in."""
    with conn.transaction():
        row = conn.execute(
            "UPDATE external_reviewer SET revoked_at = now(), pass_hash = NULL, code_hash = NULL "
            "WHERE id = %s AND cycle_id = %s AND revoked_at IS NULL RETURNING email", (guest_id, cycle_id)).fetchone()
        if row is None:
            return False
        conn.execute("DELETE FROM participant p WHERE p.cycle_id = %s AND p.role = 'peer' AND lower(p.reviewer) = %s "
                     "AND EXISTS (SELECT 1 FROM cycle c WHERE c.id = p.cycle_id AND c.status = 'draft')",
                     (cycle_id, row["email"]))
        _audit(conn, cycle_id, actor, "external reviewer withdrawn")
    return True


def outside_counts(conn, cycle_id) -> dict:
    """{reviewee lower-case: outside reviewers when the cycle was launched} (migration 0080): the peer group of that
    reviewee is shown from that many answers more. Runs as `surveys_aggregate` (tuple rows); counts only."""
    return dict(conn.execute("SELECT reviewee, n FROM outside_reviewer_counts(%s)", (cycle_id,)).fetchall())


def list_guests(conn, cycle_id):
    """The setup list. A guest whose peer row was removed on the nomination screen has no `reviewee_name`. The consent is
    not returned: it can only be given while the cycle runs, so it would tell the admin who has come."""
    return conn.execute(
        """SELECT e.id, e.email, e.display_name, e.revoked_at,
                  (SELECT string_agg(COALESCE(d.display_name, p.reviewee), ', ') FROM participant p
                     LEFT JOIN directory d ON lower(d.work_email) = lower(p.reviewee)
                    WHERE p.cycle_id = e.cycle_id AND p.role = 'peer' AND lower(p.reviewer) = e.email) AS reviewee_name
             FROM external_reviewer e WHERE e.cycle_id = %s ORDER BY e.invited_at""", (cycle_id,)).fetchall()


_USABLE = """e.revoked_at IS NULL AND e.token_expires_at > now()
             AND EXISTS (SELECT 1 FROM cycle c WHERE c.id = e.cycle_id AND c.status = 'launched')
             AND NOT EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = e.email)
             AND EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = e.cycle_id AND p.role = 'peer'
                          AND p.approved AND lower(p.reviewer) = e.email)"""


def by_token(conn, token_hash):
    """The invitation a mailed link names, while it can be used; else None."""
    return conn.execute(f"SELECT e.id, e.cycle_id, e.email FROM external_reviewer e WHERE e.token_hash = %s AND {_USABLE}",
                        (token_hash,)).fetchone()


def is_pass(conn, pass_hash) -> bool:
    return conn.execute("SELECT 1 FROM external_reviewer WHERE pass_hash = %s", (pass_hash,)).fetchone() is not None


def use_pass(conn, pass_hash):
    """One use of the test link: it is cleared by the same statement that admits, with any mailed code (0079)."""
    return conn.execute(f"UPDATE external_reviewer e SET pass_hash = NULL, code_hash = NULL WHERE e.pass_hash = %s AND {_USABLE} "
                        "RETURNING e.id, e.cycle_id", (pass_hash,)).fetchone()


def new_code(conn, guest, code_hash, code, slot) -> bool:
    """Store a fresh code and queue its mail, within the limits. False = too many requests, nothing changed."""
    with conn.transaction():
        row = conn.execute(
            """UPDATE external_reviewer SET code_hash = %(h)s, code_attempts = 0, code_sent_at = now(),
                      code_expires_at = now() + make_interval(mins => %(min)s), code_total = code_total + 1,
                      code_window_at = CASE WHEN code_window_at > now() - interval '1 hour' THEN code_window_at ELSE now() END,
                      code_window_count = CASE WHEN code_window_at > now() - interval '1 hour'
                                               THEN code_window_count + 1 ELSE 1 END
                WHERE id = %(id)s AND revoked_at IS NULL AND code_total < %(total)s
                  AND (code_sent_at IS NULL OR code_sent_at <= now() - interval '1 minute')
                  AND (code_window_at IS NULL OR code_window_at <= now() - interval '1 hour'
                       OR code_window_count < %(hour)s)
                RETURNING email""",
            {"h": code_hash, "min": CODE_MINUTES, "id": guest["id"], "total": CODES_TOTAL,
             "hour": CODES_PER_HOUR}).fetchone()
        if row is None:
            return False
        conn.execute("INSERT INTO notify_outbox (kind, cycle_id, recipient, slot, secret) "
                     "VALUES ('guest_code', %s, %s, %s, %s)", (guest["cycle_id"], row["email"], slot, code))
    return True


def try_code(conn, guest_id, code_hash) -> bool:
    """Counts the try first (atomically, at most CODE_TRIES per code); a right code is spent by its use."""
    row = conn.execute(
        "UPDATE external_reviewer SET code_attempts = code_attempts + 1 WHERE id = %s AND revoked_at IS NULL "
        "AND code_hash IS NOT NULL AND code_expires_at > now() AND code_attempts < %s RETURNING code_hash",
        (guest_id, CODE_TRIES)).fetchone()
    if row is None or bytes(row["code_hash"]) != code_hash:
        return False
    return conn.execute("UPDATE external_reviewer SET code_hash = NULL WHERE id = %s AND code_hash = %s RETURNING 1",
                        (guest_id, code_hash)).fetchone() is not None


def session_row(conn, guest_id, cycle_id):
    """Re-read on every guest request: the invitation, its one assignment and the cycle; None = no access any more."""
    return conn.execute(
        """SELECT e.id, e.email, e.display_name, e.consent_at, p.reviewee, c.id AS cycle_id, c.name, c.status,
                  c.real_run, c.test_keys, COALESCE(d.display_name, p.reviewee) AS reviewee_name
             FROM external_reviewer e JOIN cycle c ON c.id = e.cycle_id
             JOIN participant p ON p.cycle_id = e.cycle_id AND p.role = 'peer' AND p.approved
                                AND lower(p.reviewer) = e.email
             LEFT JOIN directory d ON lower(d.work_email) = lower(p.reviewee)
            WHERE e.id = %s AND e.cycle_id = %s AND e.revoked_at IS NULL AND c.status IN ('launched', 'closed')
              AND NOT EXISTS (SELECT 1 FROM directory x WHERE lower(x.work_email) = e.email)
            ORDER BY p.reviewee LIMIT 1""", (guest_id, cycle_id)).fetchone()


def consent(conn, guest_id) -> None:
    conn.execute("UPDATE external_reviewer SET consent_at = COALESCE(consent_at, current_date) WHERE id = %s", (guest_id,))
