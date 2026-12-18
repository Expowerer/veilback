"""SQL of the HR support screen (RULES L4 mark done, L5 re-issue of a lost ballot). Runs as `surveys_web`. Touches
participation facts only: the done flag (G5), the issuance row and the re-issue marker; never an answer, a ballot or a
signature. Every change writes a `cycle_audit` row (who, when, for whom). The one place that reads `r` for the
aggregate job is `reissue_counts` (migration 0034)."""
import psycopg

MAX_ROWS = 100

REFUSALS = {  # SQLSTATE of reissue_ballot() -> (key, what HR is told)
    "SV101": ("not_found", "Такого рядка немає в запущеному циклі."),
    "SV102": ("already_done", "Форму вже позначено виконаною: повторний доступ до форми дати не можна."),
    "SV103": ("already_reissued", "Для цього рядка повторний доступ уже давали: ще раз не можна."),
    "SV104": ("no_ballot", "Доступ цій людині ще не видавали: заміняти нічого, нехай просто відкриє форму."),
}


class Refused(Exception):
    def __init__(self, key: str, message: str):
        super().__init__(message)
        self.key, self.message = key, message


def list_launched(conn):
    return conn.execute(
        "SELECT id, name FROM cycle WHERE status = 'launched' ORDER BY launched_at DESC NULLS LAST, name").fetchall()


def find_rows(conn, cycle_id, email: str, actor: str):
    """F-a: the approved rows of a launched cycle whose reviewer's email EQUALS `email` (exact full address, no prefix,
    no listing). No done flag and no issued/re-issued fact is returned: while the cycle runs, HR must not see who has
    finished. Every lookup writes a `support_lookup` audit row (actor + the typed address, no reviewee)."""
    q = email.strip()
    if not q:
        return []
    with conn.transaction():
        conn.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, 'support_lookup', %s, %s)",
                     (cycle_id, actor, f"пошук за адресою: {q}"[:200]))
        return conn.execute(
            """SELECT p.reviewer, coalesce(dr.display_name, p.reviewer) AS reviewer_name,
                      p.reviewee, coalesce(de.display_name, p.reviewee) AS reviewee_name, p.role
                 FROM participant p JOIN cycle c ON c.id = p.cycle_id
                 LEFT JOIN directory dr ON lower(dr.work_email) = lower(p.reviewer)
                 LEFT JOIN directory de ON lower(de.work_email) = lower(p.reviewee)
                WHERE c.status = 'launched' AND p.approved AND p.cycle_id = %s
                  AND lower(p.reviewer) = lower(%s)
                ORDER BY p.role, reviewee_name
                LIMIT %s""", (cycle_id, q, MAX_ROWS)).fetchall()


def reissue(conn, cycle_id, reviewer, reviewee, role, actor) -> None:
    """L5. All checks, the issuance delete, the marker and the audit row are one step in the DB (reissue_ballot);
    a refusal raises `Refused` and changes nothing."""
    try:
        with conn.transaction():
            conn.execute("SELECT reissue_ballot(%s, %s, %s, %s, %s)", (cycle_id, reviewer, reviewee, role, actor))
    except psycopg.Error as e:  # custom SV1xx SQLSTATEs have no psycopg subclass
        refusal = REFUSALS.get(e.sqlstate)
        if refusal is None:
            raise
        raise Refused(*refusal) from None


def mark_done(conn, cycle_id, reviewer, reviewee, role, actor) -> bool:
    """L4: set the done flag of one approved row of a launched cycle and audit it. Nothing else is touched. False =
    no such open row (not launched, not approved, or already done), nothing written."""
    with conn.transaction():
        row = conn.execute(
            """UPDATE participant p SET done = true FROM cycle c
                WHERE c.id = p.cycle_id AND c.status = 'launched' AND p.approved AND NOT p.done
                  AND p.cycle_id = %s AND lower(p.reviewer) = lower(%s)
                  AND lower(p.reviewee) = lower(%s) AND p.role = %s
            RETURNING p.role""", (cycle_id, reviewer, reviewee, role)).fetchone()
        if row is None:
            return False
        conn.execute(
            "INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, 'mark_done', %s, %s)",
            (cycle_id, actor, f"позначено виконаним ({row['role']})"))  # F-d: no reviewer, no reviewee
    return True


def reissue_counts(conn, cycle_id) -> dict:
    """r (A1: threshold k + r; J6: assigned + r): {(reviewee lower-case, role): number of L5 re-issues}. Runs as
    `surveys_aggregate` through the definer function; a pair with no re-issue is absent (r = 0)."""
    out = {}
    for row in conn.execute("SELECT reviewee, role, r FROM reissue_counts(%s)", (cycle_id,)).fetchall():
        reviewee, role, r = row.values() if isinstance(row, dict) else row  # dict rows (web) or tuples (the job)
        out[(reviewee, role)] = r
    return out
