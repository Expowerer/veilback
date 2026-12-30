"""SQL of the trial cycle on yourself (migration 0231). Runs as `surveys_web`. Everything else a trial needs (launch, the
form, closing, the unlock window, the check marks, publication) is the code of any test cycle."""
from veilback.core import db_guard, trial
from veilback.i18n import tr
from veilback.web import repo_calibrate, repo_copy
from veilback.web.repo_report import OPEN_REPORT

_QUESTIONS = repo_copy.COPIED["cycle_question"]
# A trial has no free text: a question answered only by text is left out, a scored one loses its comment box.
_COPIED_SCORED = ", ".join("false" if c == "has_comment" else c for c in _QUESTIONS)


def purge(conn) -> None:
    with conn.transaction():
        db_guard.take_transition_lock(conn)
        conn.execute("SELECT purge_trial_cycles()")


def mine(conn, person_key):
    """The person's trial, or None."""
    return conn.execute("SELECT id, name, status, test_keys, trial_started FROM cycle WHERE trial_owner = %s",
                        (person_key,)).fetchone()


def drafts(conn, actor) -> list:
    """The drafts the person administers that have a scored question."""
    return conn.execute(
        """SELECT c.id, c.name FROM cycle c WHERE c.kind = '360' AND c.status = 'draft' AND c.trial_owner IS NULL
              AND c.archived_at IS NULL AND administers(%s, c.id)
              AND EXISTS (SELECT 1 FROM cycle_question q WHERE q.cycle_id = c.id AND q.scored)
            ORDER BY c.name, c.id""", (actor,)).fetchall()


def create(conn, person_key, draft_id=None):
    """A new trial draft of the person with the questions of `draft_id` (already checked to be theirs) or the sample."""
    with conn.transaction():
        conn.execute("SELECT set_config('surveys.trial', 'on', true)")  # 0231: the database starts none without it
        cid = conn.execute(
            "INSERT INTO cycle (name, created_by, trial_owner, trial_started, closes_at, free_text, ai_paraphrase, "
            "forms_together, reviewer_mode) VALUES (%s, %s, %s, now(), now() + make_interval(days => %s), false, false, "
            "false, 'admin') RETURNING id",
            (tr("Пробний цикл (спробувати на собі)"), person_key, person_key, trial.DAYS)).fetchone()["id"]
        if draft_id is not None:
            conn.execute(f"INSERT INTO cycle_question (cycle_id, {', '.join(_QUESTIONS)}) SELECT %s, {_COPIED_SCORED} "
                         "FROM cycle_question WHERE cycle_id = %s AND scored", (cid, draft_id))
        else:
            for position, (title, text, competency) in enumerate(trial.SAMPLE, 1):
                conn.execute(
                    "INSERT INTO cycle_question (cycle_id, position, question_id, text, has_comment, title, competency, scored) "
                    "VALUES (%s, %s, %s, %s, false, %s, %s, true)",
                    (cid, position, f"trial{position}", tr(text), tr(title), tr(competency)))
    return cid


def listed(conn, cycle_id) -> bool:
    return conn.execute("SELECT EXISTS (SELECT 1 FROM participant WHERE cycle_id = %s) AS yes", (cycle_id,)).fetchone()["yes"]


def set_people(conn, cycle_id, email, peers) -> None:
    """The person's own form, the made-up manager and the chosen made-up colleagues, all approved."""
    with conn.transaction():
        if conn.execute("SELECT 1 FROM cycle WHERE id = %s AND status = 'draft' FOR UPDATE", (cycle_id,)).fetchone() is None:
            return
        conn.execute("DELETE FROM participant WHERE cycle_id = %s", (cycle_id,))
        rows = [(email.lower(), "self"), (trial.MANAGER[0], "manager"), *((p, "peer") for p in peers)]
        for reviewer, role in rows:
            conn.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, %s, true)",
                         (cycle_id, email.lower(), reviewer, role))


def people(conn, cycle_id) -> list:
    return conn.execute("SELECT reviewer, role, done FROM participant WHERE cycle_id = %s ORDER BY role, reviewer",
                        (cycle_id,)).fetchall()


def made_up_open(conn, cycle_id) -> list:
    """The forms of the made-up people nobody filled in yet, as the fill takes them."""
    return [{"reviewer": r["reviewer"], "reviewee": r["reviewee"], "role": r["role"]} for r in conn.execute(
        "SELECT reviewer, reviewee, role FROM participant WHERE cycle_id = %s AND approved AND NOT done AND NOT form_cancelled(cycle_id, reviewee, reviewer, role) AND made_up(reviewer) "
        "ORDER BY role, reviewer", (cycle_id,)).fetchall()]


def report_counts(conn, cycle_id) -> dict:
    return conn.execute(
        "SELECT count(*) AS reports, count(*) FILTER (WHERE checked_at IS NULL) AS unchecked, "
        "count(*) FILTER (WHERE released_at IS NULL) AS unreleased, min(reviewee) AS reviewee, min(link_key::text) AS link_key FROM report r WHERE cycle_id = %s "
        "AND " + OPEN_REPORT,
        (cycle_id,)).fetchone()


def check(conn, cycle_id, actor) -> None:
    """The HR step, done by the system for the owner (0232 admits it in a trial only)."""
    with conn.transaction():
        repo_calibrate.lock_closed(conn, cycle_id)
        n = conn.execute("UPDATE report r SET checked_at = now(), checked_by = %s WHERE cycle_id = %s AND checked_at IS NULL "
                         "AND EXISTS (SELECT 1 FROM cycle c WHERE c.id = r.cycle_id AND c.trial_owner IS NOT NULL) AND " + OPEN_REPORT,
                         (actor.lower(), cycle_id)).rowcount
        if n:
            repo_calibrate.audit(conn, cycle_id, "report_check", actor, f"пробний цикл: {n}")


def remove(conn, cycle_id, actor) -> bool:
    with conn.transaction():
        db_guard.take_transition_lock(conn)
        return conn.execute("SELECT remove_trial_cycle(%s, %s) AS ok", (cycle_id, actor)).fetchone()["ok"]
