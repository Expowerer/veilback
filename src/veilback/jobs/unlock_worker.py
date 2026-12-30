"""Unlock worker for one key-holder window (RULES U2, U5, U7-U9). Not security audited.

    SURVEYS_AGGREGATE_DATABASE_URL=... python -m veilback.jobs.unlock_worker --window <uuid> [--k 3]

An admin opens the window in the web app (U1); the operator then starts this process. It makes a one-time X25519 key that
lives only in this process's memory, publishes the public half and its fingerprint on the window row, and prints the
fingerprint to the operator only: the operator sends it to the holders outside the app (U2). Holders' browsers encrypt
their share to that key (U5). At 2 shares (3 if present) the worker decrypts them in memory, rebuilds the answer key and
runs the J job (U7). Every share of the window is deleted afterwards, success or refusal. A restart makes a new key and
deletes the old shares, so holders confirm again. DB access is only as `surveys_aggregate`. Key and share bytes are never
logged, printed or stored; audit rows and the window's result message are fixed text.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
import time
import uuid
from typing import Any, Sequence

if __name__ == "__main__":  # run as a file (`python veilback/jobs/x.py --help`): repo root on sys.path first
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import psycopg  # noqa: E402
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey  # noqa: E402

from veilback.core import db_guard, hpke, protocol, schema_check, shamir  # noqa: E402
from veilback.core.run_mode import run_mode  # noqa: E402
from veilback.core.report_crypto import ReportKeyError  # noqa: E402
from veilback.jobs import aggregate_destroy as job  # noqa: E402
from veilback.jobs import lifecycle  # noqa: E402
from veilback.jobs import pulse_aggregate_destroy as pulse_job  # noqa: E402
from veilback.web import report_seal  # noqa: E402

ACTOR = "unlock-worker"
REFUSED_MESSAGE = "the shares do not rebuild this cycle's key"  # U8: names no holder
RUN_REFUSED_MESSAGE = "the run was refused, nothing changed"
OK_MESSAGE = "reports built, raw answers destroyed"
EXIT_REFUSED, EXIT_CLOSED = 3, 5
ENV_IMAGE = "DEPLOYED_IMAGE_SHA"
IMAGE_RE = re.compile(r"[A-Za-z0-9:._@/-]{1,100}")
THIRD_WAIT_SECONDS = 30.0  # U7: after the 2nd share, wait this long for a 3rd (S3 line check) before running


def _audit(conn, cycle_id, action: str, detail: str) -> None:
    conn.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, %s, %s, %s)",
                 (cycle_id, action, ACTOR, detail))


def image_identity(env: Any) -> str:
    """U14: the deployed image this process runs (DEPLOYED_IMAGE_SHA, a git sha or digest), or "unknown". It is the
    worker's own statement, not proof; the value is restricted to a fixed charset (the 0023 CHECK agrees)."""
    value = env.get(ENV_IMAGE, "").strip()
    return value if IMAGE_RE.fullmatch(value) else "unknown"


def paraphraser_from_env(env: Any, real_data: bool | None = None, *, summaries_only: bool = False,
                         no_keys: bool = False) -> Any:
    """P4: the same paraphraser aggregate_destroy.main builds (real data unless the run mode is test; caps from env).
    `real_data` (from `job.real_data_for`, per cycle) overrides the env test; None = the env decides."""
    if real_data is None:
        real_data = run_mode(env) != "test"
    raw_calls, raw_tokens = env.get(job.ENV_AI_MAX_CALLS, ""), env.get(job.ENV_AI_MAX_TOKENS, "")
    if no_keys:
        env = {k: v for k, v in env.items() if k not in (job.ENV_AI_KEY, job.ENV_OPENROUTER_KEY)}
    return job.make_paraphraser(
        env.get(job.ENV_AI_KEY) or None, openrouter_key=env.get(job.ENV_OPENROUTER_KEY) or None,
        summaries_only=summaries_only,
        openrouter_model=env.get(job.ENV_OPENROUTER_MODEL) or None, real_data=real_data, env=env,
        max_calls=int(raw_calls) if raw_calls.isdigit() and int(raw_calls) > 0 else job.DEFAULT_MAX_CALLS,
        max_tokens=int(raw_tokens) if raw_tokens.isdigit() and int(raw_tokens) > 0 else job.DEFAULT_MAX_TOKENS)


WINDOW_LOCK_SPACE = 715360102  # session advisory lock (space, hashtext(window id)): one live worker per window


def claim(conn: psycopg.Connection, window_id: str) -> bool:
    """Take the window for this connection; False = a live worker (service or hand-started) already serves it."""
    return bool(conn.execute("SELECT pg_try_advisory_lock(%s, hashtext(%s))",
                             (WINDOW_LOCK_SPACE, str(uuid.UUID(window_id)))).fetchone()[0])


def release(conn: psycopg.Connection, window_id: str) -> None:
    conn.execute("SELECT pg_advisory_unlock(%s, hashtext(%s))", (WINDOW_LOCK_SPACE, str(uuid.UUID(window_id))))


def start(conn: psycopg.Connection, window_id: str, image: str = "unknown", signer: Any = None) -> tuple[bytes, str]:
    """U2: make the one-time key, delete any shares sent to an older key, publish the public half and the image identity
    (U14). `signer(cycle_id, window_id, public key, expiry epoch) -> signature` is the unlock service's (0102); a worker
    started by hand signs nothing and clears any older signature.
    Returns the private key (memory only, the caller keeps it) and the full fingerprint hex."""
    window_id = str(uuid.UUID(window_id))
    private = X25519PrivateKey.generate()
    raw = private.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    pub = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    fp = hashlib.sha256(pub).hexdigest()
    with conn.transaction():
        if conn.execute("SELECT current_user").fetchone()[0] != job.ROLE:
            raise job.AggregateError(f"must run as {job.ROLE}")
        row = conn.execute("SELECT status, expires_at > now(), cycle_id, floor(extract(epoch FROM expires_at))::bigint "
                           "FROM unlock_window WHERE id = %s FOR UPDATE", (window_id,)).fetchone()
        if row is None or row[0] != "open" or not row[1]:
            raise job.AggregateError("the window is not open")
        conn.execute("DELETE FROM unlock_share WHERE window_id = %s", (window_id,))  # restart: old shares are useless
        signature = signer(str(row[2]), window_id, pub, row[3]) if signer else None
        conn.execute("UPDATE unlock_window SET worker_public_key = %s, worker_fingerprint = %s, worker_image = %s, "
                     "worker_signature = %s WHERE id = %s", (pub, fp, image, signature, window_id))
    return raw, fp


def _lock_busy(exc: BaseException) -> bool:
    """The 10 s cycle-transition lock (db_guard.take_transition_lock) timed out: lock_not_available, SQLSTATE 55P03."""
    return isinstance(exc, psycopg.errors.LockNotAvailable) or getattr(exc, "sqlstate", None) == "55P03"


def _finish(conn, window_id, cycle_id, status: str, message: str, audit_detail: str) -> None:
    db_guard.take_transition_lock(conn)
    conn.execute("DELETE FROM unlock_share WHERE window_id = %s", (window_id,))
    conn.execute("UPDATE unlock_window SET status = %s, result_message = %s WHERE id = %s", (status, message, window_id))
    _audit(conn, cycle_id, "unlock_run" if status in ("done", "refused") else "unlock_expire", audit_detail)


def _public_of(private_raw: bytes) -> bytes:
    return X25519PrivateKey.from_private_bytes(private_raw).public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def poll_once(conn: psycopg.Connection, window_id: str, private_raw: bytes, *, k: int = 3, rng: Any = None,
              paraphraser: Any = None, wait_third: bool = False) -> str:
    """One pass. Returns the window state: waiting | two (only with wait_third: exactly 2 usable shares, the caller
    decides how long to wait for a 3rd) | done | refused | expired | cancelled | replaced (another worker key owns
    the window now: this process does nothing more).

    Decrypted shares live only inside ONE transaction that holds the window row lock from the first read to the run:
    nothing decrypted survives a commit. Right before the run, still under that lock, the clock, the worker key and
    the stored share set are checked again; any change aborts and the decrypted material is dropped."""
    window_id = str(uuid.UUID(window_id))
    shares: list | None = None
    running = False
    try:
        with conn.transaction():
            row = conn.execute("SELECT cycle_id, status, expires_at <= clock_timestamp(), worker_public_key "
                               "FROM unlock_window WHERE id = %s FOR UPDATE", (window_id,)).fetchone()
            if row is None:
                raise job.AggregateError("no such window")
            cycle_id, status, due = str(row[0]), row[1], row[2]
            if status == "open" and due:  # U1: expiry deletes every share of the window
                _finish(conn, window_id, cycle_id, "expired", "window expired", "window expired, shares deleted")
                return "expired"
            if status != "open":  # cancelled or finished elsewhere: nothing may stay behind
                conn.execute("DELETE FROM unlock_share WHERE window_id = %s", (window_id,))
                return status
            if row[3] is None or bytes(row[3]) != _public_of(private_raw):
                return "replaced"  # a newer worker key owns the window and its shares: touch nothing
            stored = conn.execute("SELECT idx, ciphertext FROM unlock_share WHERE window_id = %s ORDER BY idx",
                                  (window_id,)).fetchall()
            shares, bad = [], []
            for idx, ct in stored:
                try:
                    text = hpke.open_unlock_share(private_raw, cycle_id, window_id, idx, bytes(ct))
                    share = shamir.Share.decode(text)
                    if share.index != idx:
                        raise shamir.ShamirError("share index differs from its slot")
                    shares.append(share)
                except (hpke.HpkeError, shamir.ShamirError):
                    bad.append(idx)
            if bad:  # sent to an older key (restart race) or damaged: drop it so that holder can confirm again
                conn.execute("DELETE FROM unlock_share WHERE window_id = %s AND idx = ANY(%s)", (window_id, bad))
            if len(shares) < shamir.THRESHOLD:
                return "waiting"
            n_shares = conn.execute("SELECT count(*) FROM wrapped_share WHERE cycle_id = %s", (cycle_id,)).fetchone()[0]
            if wait_third and len(shares) < n_shares:  # a 2-holder dev cycle has no third share: both are needed  # U7: the caller waits a little for the 3rd share, then asks again
                return "two"
            # Final recheck under the same lock, right before the run (U7: all shares present are used).
            now_row = conn.execute("SELECT status, expires_at <= clock_timestamp(), worker_public_key "
                                   "FROM unlock_window WHERE id = %s", (window_id,)).fetchone()
            if now_row is None or now_row[0] != "open":
                conn.execute("DELETE FROM unlock_share WHERE window_id = %s", (window_id,))
                return now_row[0] if now_row else "cancelled"
            if now_row[1]:  # the window ran out between the first read and now
                _finish(conn, window_id, cycle_id, "expired", "window expired", "window expired, shares deleted")
                return "expired"
            if now_row[2] is None or bytes(now_row[2]) != _public_of(private_raw):
                return "replaced"
            current = conn.execute("SELECT idx, ciphertext FROM unlock_share WHERE window_id = %s ORDER BY idx",
                                   (window_id,)).fetchall()
            if [(i, bytes(c)) for i, c in current] != [(i, bytes(c)) for i, c in stored if i not in bad]:
                return "waiting"  # the share set moved since it was decrypted: nothing is run, the next pass re-reads
            running = True
            if conn.execute("SELECT kind FROM cycle WHERE id = %s", (cycle_id,)).fetchone()[0] == "pulse":
                pulse_job.run(conn, cycle_id, shares)  # the pulse threshold is an engine constant, not the 360 --k
            else:
                job.run(conn, cycle_id, shares, k=k, rng=rng, paraphraser=paraphraser)
            _finish(conn, window_id, cycle_id, "done", OK_MESSAGE, "unlock run ok")
            return "done"
    except (shamir.ShamirError, job.AggregateError) as exc:  # U8: nothing changed; fixed message, no holder named
        if not running:  # the failure came before the run (e.g. no such window): as before, it propagates
            raise
        message = str(exc)[:200] if isinstance(exc, job.AiError) else {job.ConflictError: job.CONFLICT_MESSAGE, job.SchemaCutoffError: job.SCHEMA_CUTOFF_MESSAGE}.get(
            type(exc), REFUSED_MESSAGE if isinstance(exc, shamir.ShamirError) or "key shares" in str(exc)
            else RUN_REFUSED_MESSAGE)
    except Exception as exc:  # any other failure of the run (bad --k, DB error): the run is rolled back, shares still go
        if _lock_busy(exc):  # transition lock busy: the transaction rolled back, window and shares untouched, retry next poll
            return "waiting"
        if not running:
            raise
        message = RUN_REFUSED_MESSAGE
    shares = None  # drop the decrypted material before the refusal transaction
    try:
        with conn.transaction():
            row = conn.execute("SELECT status FROM unlock_window WHERE id = %s FOR UPDATE", (window_id,)).fetchone()
            if row is not None and row[0] == "open":
                _finish(conn, window_id, cycle_id, "refused", message, "unlock run refused, nothing changed")
                return "refused"
            conn.execute("DELETE FROM unlock_share WHERE window_id = %s", (window_id,))
            return row[0] if row else "cancelled"
    except Exception as exc:
        if _lock_busy(exc):  # could not record the refusal now: nothing changed, the next poll runs and records it
            return "waiting"
        raise


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--window", required=True)
    ap.add_argument("--k", type=int, default=3, help="threshold per group (>= 3)")
    ap.add_argument("--poll-seconds", type=float, default=5.0)
    ap.add_argument("--third-wait-seconds", type=float, default=THIRD_WAIT_SECONDS,
                    help="after the 2nd share, wait this long for a 3rd before running (U7)")
    args = ap.parse_args(argv)
    dsn = os.environ.get(job.ENV_DSN)
    if not dsn:
        print("the surveys_aggregate connection env var is not set", file=sys.stderr)
        return 2
    try:
        with db_guard.connect(dsn, autocommit=True) as conn:
            protocol.check_db(conn)  # refuses to run when the database namespace differs from the configured one
            schema_check.check(conn)
            for cycle_id in lifecycle.carry_out_cancellations(conn):  # 0350: confirmed stops (and test cancels)
                print(f"cycle {cycle_id} was cancelled: answers destroyed")
            for cycle_id in lifecycle.abandon_unopenable(conn):  # C4/K14/U3-L: leaked or holder-less cycles end here
                print(f"cycle {cycle_id} can never be opened: abandoned, answers destroyed")
            for cycle_id in lifecycle.awaiting_operator(conn):  # a real cycle is never destroyed on the directory's word alone
                print(f"cycle {cycle_id} is a real one and two of its key holders are not in the directory: nothing was destroyed, "
                      "it stays closed. Check the directory first. To abandon it for good: python -m veilback.jobs.lifecycle "
                      f"--abandon {cycle_id} --operator <your work email>")
            # 0095: ask for the report key BEFORE the holders are called; without it the run would only spend their shares
            kind = conn.execute("SELECT c.kind FROM unlock_window w JOIN cycle c ON c.id = w.cycle_id WHERE w.id = %s",
                                (str(uuid.UUID(args.window)),)).fetchone()
            if kind is not None and kind[0] != "pulse":
                try:
                    report_seal.job_public_key(conn)
                except ReportKeyError as exc:
                    print(f"refused, nothing changed: {exc}", file=sys.stderr)
                    return EXIT_REFUSED
            if not claim(conn, args.window):
                print("another worker serves this window: nothing done", file=sys.stderr)
                return EXIT_CLOSED
            private_raw, fp = start(conn, args.window, image_identity(os.environ))
            print("window key fingerprint (send to the 3 holders outside the app): " + shamir.display_fingerprint(fp))
            print("full: " + fp)
            print("image recorded on the window row (U14): " + image_identity(os.environ), flush=True)
            win_cycle = conn.execute("SELECT cycle_id FROM unlock_window WHERE id = %s",
                                     (str(uuid.UUID(args.window)),)).fetchone()[0]
            how = job.ai_for_cycle(conn, str(win_cycle), os.environ)
            paraphraser = paraphraser_from_env(os.environ, job.real_data_for(conn, str(win_cycle), os.environ),  # P4: as aggregate_destroy.main; real data drops the quote fallback
                                               **how)
            deadline = None
            while True:
                state = poll_once(conn, args.window, private_raw, k=args.k, paraphraser=paraphraser,
                                  wait_third=deadline is None or time.monotonic() < deadline)
                if state == "two":  # U7: give a 3rd holder a short while, then run with the 2
                    if deadline is None:
                        deadline = time.monotonic() + args.third_wait_seconds
                    state = "waiting"
                if state == "done":
                    print("done: reports built, raw answers destroyed")
                    return 0
                if state == "refused":
                    print(REFUSED_MESSAGE + " (see the window row for the fixed result)", file=sys.stderr)
                    return EXIT_REFUSED
                if state in ("expired", "cancelled", "replaced"):
                    print(f"window {state}; shares deleted", file=sys.stderr)
                    return EXIT_CLOSED
                time.sleep(args.poll_seconds)
    except Exception as exc:  # never print the cause chain: it could carry content
        print(f"unlock_worker failed: {type(exc).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
