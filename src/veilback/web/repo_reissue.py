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
    "SV105": ("closed_form", "Дедлайн минув: повторний доступ до форми вже не дається."),
}


class Refused(Exception):
    def __init__(self, key: str, message: str):
        super().__init__(message)
        self.key, self.message = key, message


def list_launched(conn):
    return conn.execute(
        "SELECT id, name, kind, owner_rules FROM cycle WHERE status = 'launched' AND trial_owner IS NULL "
        "ORDER BY launched_at DESC NULLS LAST, name").fetchall()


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


def find_wave_person(conn, cycle_id, email: str, actor: str):
    """The same lookup for a launched pulse wave: the person of this exact address when the wave asks them. Audited like
    `find_rows`; nothing about a ballot is returned."""
    q = email.strip()
    if not q:
        return []
    with conn.transaction():
        conn.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, 'support_lookup', %s, %s)",
                     (cycle_id, actor, f"пошук за адресою: {q}"[:200]))
        return conn.execute(
            """SELECT lower(d.work_email) AS email, d.display_name AS name FROM pulse_audience a
                 JOIN directory d ON d.person_key = a.person_key JOIN cycle c ON c.id = a.cycle_id
                WHERE c.status = 'launched' AND c.kind = 'pulse' AND a.cycle_id = %s AND lower(d.work_email) = lower(%s)
                LIMIT 1""", (cycle_id, q)).fetchall()


def reissue_wave(conn, cycle_id, email, actor) -> None:
    """L5 for a pulse wave, one step in the DB (reissue_pulse_ballot); a refusal raises `Refused` and changes nothing."""
    _call(conn, "SELECT reissue_pulse_ballot(%s, %s, %s)", (cycle_id, email, actor))


def reissue(conn, cycle_id, reviewer, reviewee, role, actor) -> None:
    """L5. All checks, the issuance delete, the marker and the audit row are one step in the DB (reissue_ballot);
    a refusal raises `Refused` and changes nothing.

    With the new rules the journal must not tell whether the form had arrived: a refused request writes the same row as a
    carried-out one (the database writes that one inside reissue_ballot)."""
    try:
        _call(conn, "SELECT reissue_ballot(%s, %s, %s, %s, %s)", (cycle_id, reviewer, reviewee, role, actor))
    except Refused:
        with conn.transaction():
            conn.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) SELECT c.id, 'ballot_reissue', %s, "
                         "left('повторна видача (' || %s::text || ')', 200) FROM cycle c WHERE c.id = %s AND c.owner_rules",
                         (actor, role, cycle_id))
        raise


def _call(conn, sql, args) -> None:
    try:
        with conn.transaction():
            conn.execute(sql, args)
    except psycopg.Error as e:  # custom SV1xx SQLSTATEs have no psycopg subclass
        refusal = REFUSALS.get(e.sqlstate)
        if refusal is None:
            raise
        raise Refused(*refusal) from None


class NoMarkDone(Exception):
    """A cycle with the new rules (0190) has no «mark done»: nothing there needs it (a colleague may decline, a manager's
    form is not to be taken away, the deadline ends the rest)."""


def mark_done(conn, cycle_id, reviewer, reviewee, role, actor) -> bool:
    """L4: set the done flag of one approved row of a launched cycle and audit it. Nothing else is touched. The journal
    line is the same whether the form was open or had been sent: it must not tell which. False = no such row (not
    launched or not approved), nothing written. Raises NoMarkDone for a cycle with the new rules, for every row alike."""
    with conn.transaction():
        cycle = conn.execute("SELECT owner_rules FROM cycle WHERE id = %s", (cycle_id,)).fetchone()
        if cycle and cycle["owner_rules"]:
            raise NoMarkDone
        key = (cycle_id, reviewer, reviewee, role)
        match = """c.id = p.cycle_id AND c.status = 'launched' AND p.approved AND p.cycle_id = %s
                   AND lower(p.reviewer) = lower(%s) AND lower(p.reviewee) = lower(%s) AND p.role = %s"""
        if conn.execute("SELECT 1 FROM participant p, cycle c WHERE " + match, key).fetchone() is None:
            return False
        row = conn.execute("UPDATE participant p SET done = true, declined = false FROM cycle c WHERE NOT p.done AND "
                           + match + " RETURNING p.cycle_id, p.reviewee, p.reviewer, p.role", key).fetchone()
        if row is not None:
            conn.execute(  # 0105: done without an answer, so the «too few answers» check does not count it
                "INSERT INTO hr_marked_done (cycle_id, reviewee, reviewer, role) VALUES (%s, %s, %s, %s)",
                (row["cycle_id"], row["reviewee"], row["reviewer"], row["role"]))
        conn.execute(
            "INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, 'mark_done', %s, %s)",
            (cycle_id, actor, f"позначено виконаним ({role})"))  # F-d: no reviewer, no reviewee
    return True


def reissue_counts(conn, cycle_id) -> dict:
    """r (A1: threshold k + r; J6: assigned + r): {(reviewee lower-case, role): number of L5 re-issues}. Runs as
    `surveys_aggregate` through the definer function; a pair with no re-issue is absent (r = 0)."""
    out = {}
    for row in conn.execute("SELECT reviewee, role, r FROM reissue_counts(%s)", (cycle_id,)).fetchall():
        reviewee, role, r = row.values() if isinstance(row, dict) else row  # dict rows (web) or tuples (the job)
        out[(reviewee, role)] = r
    return out
