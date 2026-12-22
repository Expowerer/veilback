"""Aggregate and destroy a closed pulse wave: the total, by the wave's one dimension when it has a segment frame, and the
shuffled answers to its open question when enough people wrote one (pulse rules P1, P5, P7, P8, P16, P18).

Called by the unlock worker for a cycle of kind 'pulse' (`python -m veilback.jobs.unlock_worker`); there is no separate
command line. Same preconditions as the 360 job (`aggregate_destroy.run`): surveys_aggregate, closed, relay flushed,
reshuffled, not yet aggregated, holder shares that rebuild the wave key. ONE transaction: decrypt, check each ballot's
commitment, parse, cut off on too many rejects, aggregate, write the total and segment result cells, publish counts, destroy the raw
data, destroy the roster. Under the threshold the wave is abandoned: nothing but the counts is published. Any error
rolls everything back. Nothing here logs, prints or raises answer content, keys or person keys: counts only.
"""

from __future__ import annotations

import dataclasses
import hmac
import json
import uuid
from typing import Sequence

import psycopg

from veilback.core import db_guard
from veilback.core.hpke import HpkeError, decrypt_answer
from veilback.core.pulse_aggregate import K_SEG, K_TOTAL, aggregate_wave, open_texts, suppress_segments, uniformity_hides
from veilback.core.pulse_schema import (
    PulseSchemaError, SCALES, SEG_DIM, TEXT_SCALE, parse_pulse_answer, pulse_target_commit)
from veilback.core.shamir import Share, public_key_fingerprint, reconstruct_secret
from veilback.jobs.aggregate_destroy import (
    CONFLICT_MESSAGE, SCHEMA_CUTOFF_MESSAGE, ROLE, AggregateError, ConflictError, SchemaCutoffError,
    destroy_cycle_data, record_cycle_receipts, too_many_rejected)

ABANDON_ACTOR = "system:pulse"  # audit actor of a wave abandoned under the threshold (no person)


def _publish_counts(conn: psycopg.Connection, cycle_id: str, received: int, rejected: int, destroyed: int) -> None:
    """`issued` from the pulse roster via the count-only function (0054): call BEFORE the roster is destroyed."""
    updated = conn.execute(
        "UPDATE published_counts SET received = %s, rejected = %s, destroyed = %s, issued = pulse_issued_count(%s) "
        "WHERE cycle_id = %s", (received, rejected, destroyed, cycle_id, cycle_id)).rowcount
    if updated != 1:
        raise AggregateError("no published_counts row for the cycle")


def _total_payload(result) -> dict:
    return {"v": 1, "received": result.received, "questions": [dataclasses.asdict(q) for q in result.questions]}


def _segment_cells(result, frame: dict[str, int], valid: list, k_seg: int = K_SEG) -> dict[str, list[dict]]:
    """Label -> the shown question cells of that label. `frame` = label -> headcount, `valid` = (answers, label) per counted
    ballot. Only questions whose total is shown are broken down. A label with more ballots than people hides the whole
    dimension (the label is what the browser says): every label keeps an empty list. So does a question whose breakdown
    would be hidden for uniform answers: which labels are hidden would itself show who answered uniformly."""
    cells: dict[str, list[dict]] = {lab: [] for lab in frame}
    by_label: dict[str, list] = {lab: [] for lab in frame}
    for answers, lab in valid:
        by_label[lab].append(answers)
    if any(len(by_label[lab]) > headcount for lab, headcount in frame.items()):
        return cells
    asked = [(q, {lab: [a.get(q.code) for a in ballots] for lab, ballots in by_label.items()})
             for q in result.questions if q.shown]
    if any(uniformity_hides(scores, q.scale, k_seg=k_seg) for q, scores in asked):
        return cells
    for q, scores in asked:
        for lab, cell in suppress_segments(scores, q.scale, k_seg=k_seg).items():
            if cell.shown:
                cells[lab].append({"code": q.code, "n": cell.n, "score": int(cell.score) if q.scale == "nps11" else cell.score})
    return cells


def run(conn: psycopg.Connection, cycle_id: str, shares: Sequence[Share], *, k: int = K_TOTAL) -> dict[str, int]:
    """Aggregate (or abandon) and destroy one closed pulse wave in one transaction; return the published counts.
    `k` is the total threshold; aggregate_wave refuses a value below the engine floor. A wave with r re-issued ballots
    (0078) is held to k + r in total and K_SEG + r per group, as a 360 report is (A1): one person may count twice."""
    cycle_id = str(uuid.UUID(cycle_id))
    with conn.transaction():
        db_guard.take_transition_lock(conn)
        if conn.execute("SELECT current_user").fetchone()[0] != ROLE:
            raise AggregateError(f"must run as {ROLE}")
        row = conn.execute("SELECT status, kind FROM cycle WHERE id = %s", (cycle_id,)).fetchone()
        if row is None or row[0] != "closed":
            raise AggregateError("cycle is not closed")
        if row[1] != "pulse":
            raise AggregateError("cycle is not a pulse wave")
        if conn.execute("SELECT 1 FROM cycle_flushed WHERE cycle_id = %s", (cycle_id,)).fetchone() is None:
            raise AggregateError("relay has not flushed this cycle yet (G7)")
        if conn.execute("SELECT 1 FROM cycle_reshuffled WHERE cycle_id = %s", (cycle_id,)).fetchone() is None:
            raise AggregateError("the cycle's answers are not reshuffled yet (U1a)")
        if conn.execute("SELECT 1 FROM published_counts WHERE cycle_id = %s AND destroyed > 0", (cycle_id,)).fetchone():
            raise AggregateError("cycle is already aggregated (P1)")

        secret = reconstruct_secret(list(shares))
        key_row = conn.execute("SELECT hpke_fingerprint FROM cycle_key WHERE cycle_id = %s", (cycle_id,)).fetchone()
        if key_row is None or key_row[0] != public_key_fingerprint(secret):
            raise AggregateError("key shares do not belong to this cycle")

        questions = {c: s for c, s in conn.execute(
            "SELECT question_code, scale FROM pulse_wave_question WHERE cycle_id = %s ORDER BY position", (cycle_id,))}
        scored = {c: s for c, s in questions.items() if s != TEXT_SCALE}
        if not scored or any(s not in SCALES for s in scored.values()):
            raise AggregateError("wave has no usable questions")

        rows = conn.execute("SELECT dim, label, headcount FROM pulse_segment_frame WHERE cycle_id = %s ORDER BY label",
                            (cycle_id,)).fetchall()
        dim = rows[0][0] if rows else SEG_DIM  # one dimension per wave (0071)
        frame = {lab: n for _, lab, n in rows}

        reissued = conn.execute("SELECT pulse_reissue_count(%s)", (cycle_id,)).fetchone()[0]
        k += reissued
        stored = conn.execute("SELECT target_commit, ciphertext FROM submission WHERE cycle_id = %s", (cycle_id,)).fetchall()
        valid: list[tuple[dict, str | None]] = []  # (answers, segment label)
        texts: list[str | None] = []
        rejected = 0
        if len(stored) >= k:  # P8: a wave that cannot reach the threshold is destroyed unread
            seen_salts: set[bytes] = set()
            for commit, ct in stored:
                try:
                    plaintext = decrypt_answer(secret, cycle_id, bytes(ct))
                    parsed = parse_pulse_answer(plaintext, questions=questions, labels=frame, dim=dim)
                except (HpkeError, PulseSchemaError):
                    rejected += 1
                    continue
                if not hmac.compare_digest(pulse_target_commit(cycle_id, parsed.salt), bytes(commit)):
                    rejected += 1  # not a ballot of this wave: wrong cycle, wrong target, forged salt
                elif parsed.salt in seen_salts:
                    rejected += 1  # the same salt twice = a replayed answer: only the first is counted
                else:
                    seen_salts.add(parsed.salt)
                    valid.append((parsed.answers, parsed.seg))
                    texts.append(parsed.text)
        del secret
        if too_many_rejected(len(stored), rejected):
            raise SchemaCutoffError(SCHEMA_CUTOFF_MESSAGE)
        issued = conn.execute("SELECT pulse_issued_count(%s)", (cycle_id,)).fetchone()[0]
        if len(valid) > issued:  # more counted answers than ballots issued: tampering, nothing changes
            raise ConflictError(CONFLICT_MESSAGE)

        result = aggregate_wave([a for a, _ in valid], scored, k_total=k) if len(stored) >= k else None
        if result is None:  # P8: abandoned. Same published counts as the 360 abandon: every deleted row received+destroyed
            destroyed = destroy_cycle_data(conn, cycle_id)
            if destroyed != len(stored):
                raise AggregateError("submissions changed during the run")
            _publish_counts(conn, cycle_id, destroyed, 0, destroyed)
            conn.execute("SELECT pulse_destroy_roster(%s)", (cycle_id,))
            conn.execute("SELECT abandon_cycle_finish(%s, %s, %s)", (cycle_id, ABANDON_ACTOR, ABANDON_ACTOR))
            return {"received": destroyed, "rejected": 0, "destroyed": destroyed, "results": 0}

        conn.execute(
            "INSERT INTO pulse_result (cycle_id, dim, label, shown, payload) VALUES (%s, 'total', 'total', true, %s::jsonb)",
            (cycle_id, json.dumps(_total_payload(result))))
        if frame and any(q.shown for q in result.questions):
            for lab, cells in _segment_cells(result, frame, valid, K_SEG + reissued).items():
                conn.execute(
                    "INSERT INTO pulse_result (cycle_id, dim, label, shown, payload) VALUES (%s, %s, %s, %s, %s::jsonb)",
                    (cycle_id, dim, lab, bool(cells), json.dumps({"v": 1, "questions": cells}) if cells else None))
        written = open_texts(texts, k_total=k)
        if written is not None:  # under the threshold nothing is written: the texts go with the raw answers, unread
            conn.execute(
                "INSERT INTO pulse_result (cycle_id, dim, label, shown, payload) VALUES (%s, 'open', 'open', true, %s::jsonb)",
                (cycle_id, json.dumps({"v": 1, "texts": written})))
        record_cycle_receipts(conn, cycle_id)  # T3: before the spent tokens go
        destroyed = destroy_cycle_data(conn, cycle_id)
        if destroyed != len(stored):
            raise AggregateError("submissions changed during the run")
        _publish_counts(conn, cycle_id, len(stored), rejected, destroyed)
        conn.execute("SELECT pulse_destroy_roster(%s)", (cycle_id,))
    return {"received": len(stored), "rejected": rejected, "destroyed": destroyed, "results": 1}
