"""Aggregate and destroy a closed survey cycle (RULES J1-J5).

    python -m veilback.jobs.aggregate_destroy --cycle <uuid> --k 3   < shares.txt
    python -m veilback.jobs.aggregate_destroy --cycle <uuid> --reshuffle      # U1a, before the unlock window

Two key shares (`fps1:...`, one per line) come from stdin: never argv, a file, the DB or a log.
The DB is reached only as `surveys_aggregate`, via env SURVEYS_AGGREGATE_DATABASE_URL.
Everything happens in one transaction: reports in, submissions + spent tokens + signing
private keys out, counts set. Any error rolls it all back and the job can run again.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from typing import Any, Sequence

if __name__ == "__main__":  # run as a file (`python veilback/jobs/x.py --help`): repo root on sys.path first
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import psycopg  # noqa: E402

from veilback.web import report_seal  # noqa: E402
from veilback.web.repo_guest import outside_counts  # noqa: E402
from veilback.web.repo_late import late_counts  # noqa: E402
from veilback.web.repo_reissue import reissue_counts  # noqa: E402
from veilback.core import comment_summary, comparison, db_guard, protocol, report_crypto, schema_check, scoring  # noqa: E402
from veilback.core.run_mode import run_mode  # noqa: E402
from veilback.core.hpke import HpkeError, decrypt_answer  # noqa: E402
from veilback.core.report_crypto import ReportKeyError  # noqa: E402
from veilback.core.report_build import ConflictingAnswers, build_reports, without_surplus  # noqa: E402
from veilback.core.shamir import Share, public_key_fingerprint, reconstruct_secret  # noqa: E402
from veilback.jobs import ai_summary  # noqa: E402
from veilback.jobs.ai_paraphrase import (CALLS_PER_COMMENT, DEFAULT_MAX_CALLS, DEFAULT_MAX_TOKENS,  # noqa: E402
                                        MIN_REPORTS_FOR_HIDDEN_NOTE, Paraphraser, comment_texts, estimate_tokens,
                                        make_paraphraser)

ROLE = "surveys_aggregate"
ENV_DSN = "SURVEYS_AGGREGATE_DATABASE_URL"
ENV_AI_KEY = "SURVEYS_ANTHROPIC_API_KEY"  # P2; empty or unset = no AI, the quotes stay (P3)
ENV_OPENROUTER_KEY = "SURVEYS_OPENROUTER_API_KEY"  # P2: wins over the Anthropic key when set
ENV_OPENROUTER_MODEL = "SURVEYS_OPENROUTER_MODEL"
ENV_TEST_MODE = "SURVEYS_TEST_MODE"  # "1" = test/demo data: quote fallback allowed; anything else = real data: drop
ENV_DEV_TEST_LAUNCH = "SURVEYS_DEV_TEST_LAUNCH"  # dev only, TEST cycles keep the quote fallback
ENV_AI_MAX_CALLS = "SURVEYS_AI_MAX_CALLS"
ENV_AI_MAX_TOKENS = "SURVEYS_AI_MAX_TOKENS"


class AggregateError(RuntimeError):
    """The job refused or failed. Messages never carry answer content or key material."""


CONFLICT_MESSAGE = "conflicting answers: possible tampering, nothing changed"
EXIT_CONFLICT = 3  # J6: its own exit code


class ConflictError(AggregateError):
    """J6: more answers than assigned. The message is fixed: no person, no count."""


# J7 cut-off (proposed, adjustable): stop when rejected > max(SCHEMA_CUTOFF_MIN, FRACTION x received).
SCHEMA_CUTOFF_MIN = 2
SCHEMA_CUTOFF_FRACTION = 0.05
SCHEMA_CUTOFF_MESSAGE = "too many submissions fail the schema: possible form or schema bug, nothing changed"
EXIT_SCHEMA_CUTOFF = 4


class SchemaCutoffError(AggregateError):
    """J7: too many rejected submissions. Fixed message, no counts."""


AI_FAILED_MESSAGE = "the AI service failed: nothing changed, open the reports again later"
AI_LIMIT_MESSAGE = "AI limit too low for the summaries: nothing changed, open the reports again after it is raised"
AI_NO_KEY_MESSAGE = "no AI key for the summaries of the comments: nothing changed, open the reports again after it is set"
EXIT_AI = 5
NOMINAL_COMMENT_CHARS = 300  # the length assumed for a comment when the token cap is checked before the first call


class AiError(AggregateError):
    """The rewrite cannot be done in full: rolled back, nothing destroyed. Counts only, never text."""


def check_ai_caps(pp: Paraphraser, payloads: list) -> None:
    """Before the first call: the caps must cover every comment, else nearly all would be lost without a word."""
    texts = comment_texts(payloads)
    needed, calls = sum(estimate_tokens(t) for t in texts), CALLS_PER_COMMENT * len(texts)
    if not texts:
        return
    print(f"ai rewrite: {len(texts)} comments, about {calls} calls; "
          f"{len(texts)} comments x about {needed // len(texts)} = about {needed} tokens "
          f"(limits: {pp.max_calls} calls, {pp.max_tokens} tokens)", file=sys.stderr)
    if calls > pp.max_calls or needed > pp.max_tokens:
        raise AiError(f"AI limit too low, nothing changed: needs {ENV_AI_MAX_CALLS}={calls} and "
                      f"{ENV_AI_MAX_TOKENS}={needed} or more")


def check_summary_caps(pp: Paraphraser, assigned: dict, questions: dict) -> None:
    """Before the first call, as `check_ai_caps`, but against every person and competency of the cycle with a nominal
    comment per peer and direct report form, whoever wrote: a refusal that followed the real texts, or a figure in it,
    would tell for how many competencies enough people wrote."""
    given: dict[str, int] = {}
    for (who, role), n in assigned.items():
        given[who] = given.get(who, 0) + (n if role in comment_summary.SOURCE_ROLES else 0)
    competencies = len(set(questions.values()))
    calls = ai_summary.CALLS_PER_SUMMARY * competencies * len(given)
    needed = sum(competencies * ai_summary.estimate_tokens(["x" * NOMINAL_COMMENT_CHARS] * n) for n in given.values())
    if calls > pp.max_calls or needed > pp.max_tokens:
        raise AiError(AI_LIMIT_MESSAGE)


def summary_rules(conn: psycopg.Connection, cycle_id: str, form: Sequence, free_text: bool) -> dict[str, Any]:
    """What `build_reports` needs in a cycle with comment summaries ({} = any other cycle). `form` = the rows of
    cycle_question: (question_id, roles, scored, competency)."""
    if not free_text or not comment_summary.on(
            {"owner_rules": conn.execute("SELECT owner_rules FROM cycle WHERE id = %s", (cycle_id,)).fetchone()[0],
             "free_text": free_text}):
        return {}
    return {"signed_comments": conn.execute("SELECT summary FROM comment_notice(%s)", (cycle_id,)).fetchone()[0],
            "summary_questions": comment_summary.collected((q, name, scored) for q, _, scored, name in form),
            "summary_extra": dict(conn.execute("SELECT reviewee, people FROM summary_double_roles(%s)",
                                               (cycle_id,)).fetchall())}


def real_data_for(conn: psycopg.Connection, cycle_id: str, env: Any) -> bool:
    """P4: True = real data, a comment without a paraphrase is dropped (never quoted). A cycle launched as real
    (`cycle.real_run`) is real data whatever mode the job runs in, and so is a cycle that is not there. False only for test data:
    SURVEYS_TEST_MODE=1, or SURVEYS_DEV_TEST_LAUNCH=1 on the `surveys_dev` database (this job's own DSN), where every
    cycle is test data. Every other environment stays real. A set flag on any other database refuses
    the job."""
    mode = run_mode(env)  # invalid or contradictory value raises RunModeError (the job fails closed)
    if mode == "real":
        return True
    if mode == "dev":
        from veilback.web.settings import dev_test_launch_reasons
        reasons = dev_test_launch_reasons(env, ENV_DSN)
        if reasons:
            raise AggregateError(f"{ENV_DEV_TEST_LAUNCH}=1 refused: " + "; ".join(reasons))
    # Only the flag is read: this role has no grant on cycle.name, and in test / dev the name decides nothing here.
    row = conn.execute("SELECT real_run FROM cycle WHERE id = %s", (str(uuid.UUID(cycle_id)),)).fetchone()
    return row is None or bool(row[0])


def require_ai_client(conn: psycopg.Connection, cycle_id: str, paraphraser: Paraphraser | None) -> None:
    """A cycle with comment summaries and the AI on, but no key to make them with: refused, as after an outage. The
    summaries cannot be made later, because the originals go with this transaction."""
    if not conn.execute("SELECT ai_paraphrase FROM cycle WHERE id = %s", (cycle_id,)).fetchone()[0]:
        return
    if paraphraser is None:  # what `run` would use
        paraphraser = make_paraphraser(None, real_data=real_data_for(conn, cycle_id, os.environ))
    if paraphraser.client is None:
        raise AiError(AI_NO_KEY_MESSAGE)


def ai_for_cycle(conn: psycopg.Connection, cycle_id: str, env: Any) -> dict[str, bool]:
    """What the paraphraser of one cycle gets beyond the usual (0333): {} for nearly every one, `summaries_only` = the
    keys may serve this real cycle's summaries, `no_keys` = they are left out.
    A real installation that runs a confirmed summaries cycle keeps its key set: its other cycles are opened without
    it. Everywhere else a key in real mode is refused, as before."""
    cycle_id = str(uuid.UUID(cycle_id))
    if run_mode(env) != "real":
        return {}
    if conn.execute("SELECT summary_ai_allowed(%s)", (cycle_id,)).fetchone()[0]:
        return {"summaries_only": True}
    return {"no_keys": True} if conn.execute("SELECT summary_ai_ever()").fetchone()[0] else {}


def keep_originals(conn: psycopg.Connection, cycle_id: str, report_public: bytes, built: Any) -> None:
    """The pilot comparison (0334): in the job's transaction, in random order, with no log line and no count."""
    if not conn.execute("SELECT comparison_open_for_storing(%s)", (cycle_id,)).fetchone()[0]:
        return
    items = comparison.items(built.reports, built.summary_texts)
    if not items:
        return
    data_key = report_crypto.new_data_key()
    conn.execute("INSERT INTO comparison_key (cycle_id, kid, wrapped) VALUES (%s, %s, %s)",
                 (cycle_id, report_crypto.fingerprint(report_public),
                  report_crypto.wrap_data_key(report_public, cycle_id, data_key)))
    for kind, text in items:
        item_id = str(uuid.uuid4())
        conn.execute("INSERT INTO comparison_item (id, cycle_id, sealed) VALUES (%s, %s, %s::jsonb)",
                     (item_id, cycle_id, json.dumps(comparison.seal(data_key, cycle_id, item_id, kind, text))))


def rewrite_comments(pp, payloads) -> None:
    """P1: every report of the cycle in one go (F-b). The "some comments were hidden" line goes on the reports only when
    enough of them HAD comments: otherwise it would point at the few people who received any."""
    had = sum(any(c for b in [*p.get("questions", []), p.get("total") or {}] for c in (b.get("comments") or {}).values())
              for p in payloads)
    pp.apply_all(payloads)  # F-b: one shuffle across every report of the cycle
    if had < MIN_REPORTS_FOR_HIDDEN_NOTE:
        for p in payloads:
            p.get("ai", {}).pop("hidden_some", None)


def run(conn: psycopg.Connection, cycle_id: str, shares: Sequence[Share], *, k: int, rng: Any = None,
        paraphraser: Paraphraser | None = None) -> dict[str, int]:
    """Aggregate and destroy one closed cycle in one transaction; return the published counts.
    `paraphraser` (P1-P3) is used only when the cycle's ai_paraphrase setting is on; None then means no key: every
    comment stays an A6 quote. A cycle with comment summaries is refused without a key: they cannot be made later."""
    cycle_id = str(uuid.UUID(cycle_id))
    with conn.transaction():
        db_guard.take_transition_lock(conn)  # the run destroys ballots and moves the cycle on: serialized with dumps
        # J1: only as surveys_aggregate, only for a closed cycle whose relay close flush is done (G7 marker).
        if conn.execute("SELECT current_user").fetchone()[0] != ROLE:
            raise AggregateError(f"must run as {ROLE}")
        row = conn.execute("SELECT status FROM cycle WHERE id = %s", (cycle_id,)).fetchone()
        if row is None or row[0] != "closed":
            raise AggregateError("cycle is not closed")
        if conn.execute("SELECT 1 FROM cycle_flushed WHERE cycle_id = %s", (cycle_id,)).fetchone() is None:
            raise AggregateError("relay has not flushed this cycle yet (G7)")
        if conn.execute("SELECT 1 FROM cycle_reshuffled WHERE cycle_id = %s", (cycle_id,)).fetchone() is None:
            raise AggregateError("the cycle's answers are not reshuffled yet (U1a)")
        # J1: a second run would overwrite the published counts with 0 and block the release (V4).
        if conn.execute("SELECT 1 FROM published_counts WHERE cycle_id = %s AND destroyed > 0", (cycle_id,)).fetchone():
            raise AggregateError("cycle is already aggregated (J1)")
        try:  # 0095: reports are stored encrypted; without a key the web app can open, nothing is read or destroyed
            report_public = report_seal.job_public_key(conn)
        except ReportKeyError as exc:
            raise AggregateError(str(exc)) from None

        # J2: rebuild the private key in memory (S3 checks the shares and their own fingerprint).
        secret = reconstruct_secret(list(shares))
        key_row = conn.execute("SELECT hpke_fingerprint FROM cycle_key WHERE cycle_id = %s", (cycle_id,)).fetchone()
        if key_row is None or key_row[0] != public_key_fingerprint(secret):
            raise AggregateError("key shares do not belong to this cycle")

        form = conn.execute(
            "SELECT question_id, roles, scored, competency FROM cycle_question WHERE cycle_id = %s ORDER BY position",
            (cycle_id,)).fetchall()
        question_roles = {q: tuple(roles) for q, roles, _, _ in form}
        unscored = {q for q, _, scored, _ in form if not scored}
        questions = list(question_roles)  # form order
        if not questions:
            raise AggregateError("cycle has no form questions")
        assigned = {(r, ro): n for r, ro, n in conn.execute(
            "SELECT reviewee, role, assigned FROM assigned_role_count WHERE cycle_id = %s", (cycle_id,))}
        free_text = bool(conn.execute("SELECT free_text FROM cycle WHERE id = %s", (cycle_id,)).fetchone()[0])
        try:  # 0130: the formula, weights and levels the cycle stored at launch; none = an older cycle
            rules = scoring.rules_of(conn.execute("SELECT score_rules FROM cycle WHERE id = %s", (cycle_id,)).fetchone()[0])
        except (ValueError, TypeError, KeyError):
            raise AggregateError("the cycle's score rules are not known to this version") from None
        manager_counts = dict(conn.execute(
            "SELECT reviewee, manager_count FROM assigned_manager_count WHERE cycle_id = %s", (cycle_id,)).fetchall())

        # J3: decrypt with the cycle's info (H2); a failed decryption is a rejected submission. The target comes from
        # the payload and is proven by the stored commitment.
        def rows():
            for commit, ct in conn.execute(
                "SELECT target_commit, ciphertext FROM submission WHERE cycle_id = %s", (cycle_id,)
            ):
                try:
                    yield bytes(commit), decrypt_answer(secret, cycle_id, bytes(ct))
                except HpkeError:
                    yield bytes(commit), None

        # r per (reviewee, role) = the L5 re-issues, via the count-only function of 0034 (this role cannot read
        # ballot_reissue): A1 threshold k + r, J6 bound assigned + r.
        reissues = reissue_counts(conn, cycle_id)
        if reissues:  # 0328: a second access of a form cancelled unsent brings no second answer
            for name, role, less in conn.execute("SELECT reviewee, role, r FROM cancelled_reissue_counts(%s)",
                                                 (cycle_id,)).fetchall():
                reissues[(name, role)] -= less
        # F4: k + r + outside reviewers of the reviewee (0080). No fallback: an error here ends the run.
        outside = outside_counts(conn, cycle_id)
        late = late_counts(conn, cycle_id)  # 0087: reviewers added after launch raise their group's threshold
        summaries = summary_rules(conn, cycle_id, form, free_text)
        cancelled = None  # 0328: a group with a cancelled form is never shown from one or two answers
        if conn.execute("SELECT rule_on(%s, 'form_changes')", (cycle_id,)).fetchone()[0]:
            cancelled = {(name, role): n for name, role, n in conn.execute(
                "SELECT reviewee, role, n FROM cancelled_group_counts(%s)", (cycle_id,)).fetchall()}
        if summaries.get("summary_questions"):  # before an answer is read, so a refusal says nothing about them
            require_ai_client(conn, cycle_id, paraphraser)
        try:  # J6 (after decryption, bound assigned + r) and J8 ties raise ConflictingAnswers; nothing written yet
            built = build_reports(rows(), cycle_id=cycle_id, questions=questions, manager_counts=manager_counts,
                                  assigned=assigned, k=k, rng=rng, reissues=reissues, outside=outside,
                                  free_text=free_text, question_roles=question_roles, unscored=unscored, late=late,
                                  rules=rules, competencies={q: name for q, _, _, name in form}, **summaries,  # J4
                                  cancelled=cancelled,
                                  small_groups=conn.execute("SELECT rule_on(%s, 'small_groups')", (cycle_id,)).fetchone()[0])
        except ConflictingAnswers:
            raise ConflictError(CONFLICT_MESSAGE) from None
        del secret
        rows_built = built.received + built.superseded  # every stored row was read
        # further unreadable versions of one permit count neither for J7 nor in the published numbers
        received, rejected = without_surplus(built.received, built.rejected, spent_count(conn, cycle_id))
        # 0 valid submissions = no report row. Count only (no names): the results screen lists them for HR.
        no_report = unanswered_count(assigned, built.reports)
        if no_report:
            print(f"assigned reviewees without a report (no valid answers): {no_report}", file=sys.stderr)
        # J7: a bug in the schema or the form must not destroy a whole cycle. Nothing written yet; the
        # raise rolls the transaction back, so nothing is deleted either.
        if too_many_rejected(received, rejected):
            raise SchemaCutoffError(SCHEMA_CUTOFF_MESSAGE)

        # P1: between decryption and destroy, on the A6-normalised comments; only the paraphrase is stored.
        # On real data a comment reaches a report only when it came out of the rewriting: with AI off there are none.
        ai_counts: dict[str, int] = {}
        real_run, ai_on = conn.execute("SELECT real_run, ai_paraphrase FROM cycle WHERE id = %s", (cycle_id,)).fetchone()
        real = bool(real_run) or (paraphraser.drop_on_fallback if paraphraser is not None
                                  else real_data_for(conn, cycle_id, os.environ))
        if summaries:  # no single comment in any report: one summary per competency, or none (never a fallback)
            if ai_on:
                pp = paraphraser if paraphraser is not None else make_paraphraser(None, real_data=real)
                if pp.client is not None:
                    check_summary_caps(pp, assigned, summaries["summary_questions"])
                names = ai_summary.name_words(n for (n,) in conn.execute("SELECT summary_person_names()").fetchall())
                ai_summary.apply_all(pp, built.reports, built.summary_texts, names)
                # an outage or a used-up limit, not one refused text: roll everything back so the opening can be repeated,
                # in a test cycle too. A summary cannot be made later: the originals go with this transaction
                if pp.stopped in ("error", "cap"):
                    raise AiError(AI_LIMIT_MESSAGE if pp.stopped == "cap" else AI_FAILED_MESSAGE)
            remove_comments(built.reports.values())
        elif ai_on:
            pp = paraphraser if paraphraser is not None else make_paraphraser(None, real_data=real)
            if real:  # whatever the caller built: never a quote, never themes
                pp.drop_on_fallback, pp.themes = True, False
            payloads = list(built.reports.values())
            if pp.client is not None:
                check_ai_caps(pp, payloads)
            rewrite_comments(pp, payloads)
            pp.log_summary()  # counts only
            if pp.stopped in ("error", "cap") or pp.broken():
                if real:  # the raise rolls everything back: raw answers kept, the opening can be repeated
                    raise AiError(AI_FAILED_MESSAGE)
                print(f"ai rewrite incomplete (test data): {pp.counts()['ai_fallback']} comments kept as written",
                      file=sys.stderr)
            ai_counts = pp.counts()
        elif real:
            remove_comments(built.reports.values())

        # J5: reports in, everything sensitive out, counts set.
        seal = report_seal.new_cycle_key(conn, cycle_id, report_public) if built.reports else None
        for reviewee, payload in built.reports.items():
            conn.execute(
                "INSERT INTO report (cycle_id, reviewee, payload) VALUES (%s, %s, %s::jsonb)",
                (cycle_id, reviewee, seal.seal(reviewee, "payload", payload)),
            )
        if summaries:
            keep_originals(conn, cycle_id, report_public, built)
        record_cycle_receipts(conn, cycle_id)  # T3: before the spent tokens go
        destroyed = destroy_cycle_data(conn, cycle_id)
        if destroyed != rows_built:
            raise AggregateError("submissions changed during the run")
        destroyed = received  # published as answers: how often people changed theirs is not published
        set_published_counts(conn, cycle_id, received, rejected, destroyed)
    return {"received": received, "rejected": rejected, "destroyed": destroyed, "reports": len(built.reports),
            **ai_counts}


def remove_comments(payloads) -> None:
    """Take every comment out of the report payloads, before anything is stored."""
    for payload in payloads:
        for block in [*payload.get("questions", []), payload.get("total") or {}]:
            if block.get("comments"):
                block["comments"] = {}
            block.pop("comment_src", None)


def unanswered_count(assigned, reports) -> int:
    """How many assigned reviewees (keys of `assigned` = (reviewee, role)) got no report."""
    return len({reviewee for reviewee, _ in assigned} - set(reports))


def too_many_rejected(received: int, rejected: int) -> bool:
    """J7: more than max(2, 5 %) of the submissions failed the J3 schema."""
    return rejected > max(SCHEMA_CUTOFF_MIN, SCHEMA_CUTOFF_FRACTION * received)


def spent_count(conn: psycopg.Connection, cycle_id: str) -> int:
    """Permits spent in the cycle (0088), count only; before `destroy_cycle_data` deletes the tokens."""
    return conn.execute("SELECT spent_count(%s)", (cycle_id,)).fetchone()[0]


def record_cycle_receipts(conn: psycopg.Connection, cycle_id: str) -> None:
    """T3: one receipt per spent token, derived inside the DB (this role cannot read spent_token), in the
    caller's J5 transaction and before `destroy_cycle_data` deletes the tokens."""
    conn.execute("SELECT record_cycle_receipts(%s)", (cycle_id,))


def destroy_cycle_data(conn: psycopg.Connection, cycle_id: str) -> int:
    """J5 deletes, inside the caller's transaction: every submission (the count is returned), the spent
    tokens, the signing private keys (a no-op after C5 already removed them) and the 3 holder-wrapped shares (K4;
    table wrapped_share, migration 0016). Shared with C4 (abandon)."""
    destroyed = conn.execute("DELETE FROM submission WHERE cycle_id = %s", (cycle_id,)).rowcount
    conn.execute("DELETE FROM wrapped_share WHERE cycle_id = %s", (cycle_id,))
    conn.execute("SELECT destroy_cycle_spent_tokens(%s)", (cycle_id,))
    conn.execute("UPDATE cycle_role_key SET sign_private_key_enc = NULL WHERE cycle_id = %s", (cycle_id,))
    return destroyed


def set_published_counts(conn: psycopg.Connection, cycle_id: str, received: int, rejected: int, destroyed: int) -> None:
    updated = conn.execute(
        # G4/J5: `issued` = the number of issuance rows, via the count-only function of 0028 (this role cannot read issuance)
        "UPDATE published_counts SET received = %s, rejected = %s, destroyed = %s, issued = issued_count(%s) "
        "WHERE cycle_id = %s",
        (received, rejected, destroyed, cycle_id, cycle_id),
    ).rowcount
    if updated != 1:
        raise AggregateError("no published_counts row for the cycle")


def read_shares(stream) -> list[Share]:
    """One encoded share per non-empty line."""
    return [Share.decode(line) for line in stream.read().splitlines() if line.strip()]


def reshuffle(conn: psycopg.Connection, cycle_id: str) -> int:
    """U1a: rewrite the cycle's submission rows in random order with new ids in one transaction (the
    definer function checks closed + G7 marker and sets `cycle_reshuffled`). Returns the number of rows. The old row
    versions go with `VACUUM FULL submission` (an ops step). Needs no key shares."""
    with conn.transaction():
        db_guard.take_transition_lock(conn)
        if conn.execute("SELECT current_user").fetchone()[0] != ROLE:
            raise AggregateError(f"must run as {ROLE}")
        return int(conn.execute("SELECT reshuffle_cycle_submissions(%s)", (str(uuid.UUID(cycle_id)),)).fetchone()[0])


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cycle", required=True)
    ap.add_argument("--k", type=int, help="threshold per group (>= 3); required unless --reshuffle")
    ap.add_argument("--reshuffle", action="store_true", help="U1a: reshuffle the closed cycle's answers, nothing else")
    args = ap.parse_args(argv)
    if not args.reshuffle and args.k is None:
        ap.error("--k is required")
    dsn = os.environ.get(ENV_DSN)
    if not dsn:
        print("the surveys_aggregate connection env var is not set", file=sys.stderr)
        return 2
    if args.reshuffle:
        try:
            with db_guard.connect(dsn) as conn:
                protocol.check_db(conn)
                schema_check.check(conn)
                n = reshuffle(conn, args.cycle)
        except Exception as exc:  # fixed text: the cause could name a table
            print(f"reshuffle failed: {type(exc).__name__}", file=sys.stderr)
            return 1
        print(json.dumps({"reshuffled": n}))
        return 0
    try:
        shares = read_shares(sys.stdin)
        with db_guard.connect(dsn) as conn:
            protocol.check_db(conn)  # refuses to run when the database namespace differs from the configured one
            schema_check.check(conn)
            raw_calls, raw_tokens = os.environ.get(ENV_AI_MAX_CALLS, ""), os.environ.get(ENV_AI_MAX_TOKENS, "")
            how = ai_for_cycle(conn, args.cycle, os.environ)
            no_keys = how.get("no_keys")
            paraphraser = make_paraphraser(  # a bad or missing cap value = the default
                None if no_keys else os.environ.get(ENV_AI_KEY) or None,
                openrouter_key=None if no_keys else os.environ.get(ENV_OPENROUTER_KEY) or None,
                summaries_only=how.get("summaries_only", False),
                openrouter_model=os.environ.get(ENV_OPENROUTER_MODEL) or None,
                real_data=real_data_for(conn, args.cycle, os.environ),  # P4: real data never shows a verbatim quote
                max_calls=int(raw_calls) if raw_calls.isdigit() and int(raw_calls) > 0 else DEFAULT_MAX_CALLS,
                max_tokens=int(raw_tokens) if raw_tokens.isdigit() and int(raw_tokens) > 0 else DEFAULT_MAX_TOKENS)
            counts = run(conn, args.cycle, shares, k=args.k, paraphraser=paraphraser)
    except ConflictError:
        print(CONFLICT_MESSAGE, file=sys.stderr)
        return EXIT_CONFLICT
    except SchemaCutoffError:
        print(SCHEMA_CUTOFF_MESSAGE, file=sys.stderr)
        return EXIT_SCHEMA_CUTOFF
    except AiError as exc:  # fixed text and counts
        print(f"aggregate_destroy refused: {exc}", file=sys.stderr)
        return EXIT_AI
    except AggregateError as exc:  # fixed messages of this module and of the report key: no content, no key material
        print(f"aggregate_destroy refused: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # never print the cause chain: it could carry content
        print(f"aggregate_destroy failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    print(json.dumps(counts))
    return 0


if __name__ == "__main__":
    sys.exit(main())
