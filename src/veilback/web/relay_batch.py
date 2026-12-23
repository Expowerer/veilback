"""Relay batch pool (RULES G3, G4): accepted answers wait in memory and are written in random order
in one transaction. Nothing here is time-stamped in storage and there is no timer: a batch is written when ONE
cycle has the batch size waiting (N6: never counted across cycles), when its cycle closes (`flush_cycle`, driven by the relay tick) or on normal shutdown.
Also the small bounded connection pool the relay uses (psycopg_pool is not a dependency).
"""

from __future__ import annotations

import logging
import secrets
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Callable, Iterator

import psycopg

from veilback.core import db_guard

log = logging.getLogger("surveys.relay")

BATCH_SIZE = 10
POOL_MAX = 4
CONNECT_TIMEOUT = 5  # seconds, for a new connection and for waiting on a free pool slot
FLUSHED_SQLSTATE = "SV002"  # raised by the flushed-cycle trigger (migration 0010, G7)


class PoolTimeout(Exception):
    """No free connection within the timeout (the relay answers 503)."""


class ConnPool:
    """At most `maxsize` connections to the surveys database, ever. Connections are autocommit
    and reused; one that raised inside `connection()` is closed, never returned."""

    def __init__(self, dsn: str, maxsize: int = POOL_MAX, timeout: float = CONNECT_TIMEOUT) -> None:
        self._dsn, self._timeout = dsn, timeout
        self._slots = threading.BoundedSemaphore(maxsize)
        self._idle: list[psycopg.Connection] = []
        self._lock = threading.Lock()

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection]:
        if not self._slots.acquire(timeout=self._timeout):
            raise PoolTimeout
        try:
            conn = None
            while conn is None:
                with self._lock:
                    conn = self._idle.pop() if self._idle else None
                if conn is None:
                    conn = db_guard.connect(self._dsn, autocommit=True, connect_timeout=int(self._timeout))
                elif conn.closed:
                    conn = None
            try:
                yield conn
            except BaseException:
                conn.close()
                raise
            if conn.closed or conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
                conn.close()
            else:
                with self._lock:
                    self._idle.append(conn)
        finally:
            self._slots.release()

    def close(self) -> None:
        with self._lock:
            idle, self._idle = self._idle, []
        for conn in idle:
            conn.close()


@contextmanager
def _lease(src: "ConnPool | str") -> Iterator[psycopg.Connection]:
    if isinstance(src, str):  # a bare DSN: one short-lived connection (tests, scripts)
        with db_guard.connect(src, autocommit=True, connect_timeout=CONNECT_TIMEOUT) as conn:
            yield conn
    else:
        with src.connection() as conn:
            yield conn


@dataclass(frozen=True)
class Accepted:
    token: bytes
    cycle_id: str
    target_commit: bytes  # stored instead of reviewee and role
    ciphertext: bytes
    version: int = 0  # 0 = an unchangeable ballot (no marker, no slot); else 1.. (core/edit_ballot.py)
    marker: bytes | None = None
    slot: bytes | None = None
    new: bool = True  # this process had not seen the ballot: only these count towards the batch size


def shuffled(items: list) -> list:
    """G3: Fisher-Yates driven by `secrets` (never `random`)."""
    out = list(items)
    for i in range(len(out) - 1, 0, -1):
        j = secrets.randbelow(i + 1)
        out[i], out[j] = out[j], out[i]
    return out


class _Refused(Exception):
    """A submission insert was refused by G7; carries the ballot so the batch is redone without it."""

    def __init__(self, item: Accepted) -> None:
        self.item = item


def write_batch(src: "ConnPool | str", items: list[Accepted], close_cycle: str | None = None) -> int:
    """One transaction, two passes (RULES T4): all spent tokens first, in one random order, then all
    submissions, in a second independent random order, each its own statement and with NO per-ballot savepoint. So
    no ballot's two rows share a subtransaction id and their heap positions are not paired. What they still share
    is the batch's transaction id in `xmin`: the batch (>= BATCH_SIZE ballots, except a closing flush) is the
    anonymity set, not one ballot. G4: a token already stored (also a replay after a restart) makes ON CONFLICT DO NOTHING insert nothing
    (rowcount 0), so that ballot is skipped and the rest still commits. G7: a refused submission means the
    ballot is not accepted and its token stays unspent; with no savepoint to undo only that token, the whole
    transaction rolls back and is redone without that ballot (each retry drops one, so it ends).
    Needs INSERT only (surveys_submit has no SELECT on these tables).
    A changeable ballot (version > 0) may come again: each new version is one more submission row, the token is spent
    once, and `ballot_slot` keeps a replayed version out. Nothing is updated or deleted.
    G7: with `close_cycle` the cycle's flushed marker is set in this same transaction, after the rows."""
    todo = list(items)
    with _lease(src) as conn:
        while True:
            try:
                return _write_once(conn, todo, close_cycle)
            except _Refused as refused:
                todo = [w for w in todo if w is not refused.item]


def _write_once(conn: psycopg.Connection, items: list[Accepted], close_cycle: str | None) -> int:
    current: Accepted | None = None
    slot_sql = "INSERT INTO ballot_slot (cycle_id, slot) VALUES (%s, %s) ON CONFLICT DO NOTHING"
    try:
        with conn.transaction():
            fresh_tokens: set[bytes] = set()  # a batch holds one item per ballot (Batcher)
            for current in shuffled(items):
                cur = conn.execute(
                    "INSERT INTO spent_token (cycle_id, token) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    (current.cycle_id, current.token),
                )
                if cur.rowcount == 1:
                    fresh_tokens.add(current.token)
            fresh = [w for w in items if not w.version and w.token in fresh_tokens]
            changeable = [w for w in items if w.version]
            for current in shuffled(changeable):
                cur = conn.execute(slot_sql, (current.cycle_id, current.marker))
                # marker new for a ballot spent earlier: it was sent unchangeable then, and one ballot counts once
                if cur.rowcount == 1 and current.token not in fresh_tokens:
                    raise _Refused(current)  # rolls the marker back with the rest; redone without this ballot
            for current in shuffled(changeable):
                if conn.execute(slot_sql, (current.cycle_id, current.slot)).rowcount == 1:  # else: a replay
                    fresh.append(current)
            for current in shuffled(fresh):  # independent of the orders above
                conn.execute(
                    "INSERT INTO submission (id, cycle_id, target_commit, ciphertext) VALUES (%s, %s, %s, %s)",
                    (uuid.uuid4(), current.cycle_id, current.target_commit, current.ciphertext),
                )
            current = None
            if close_cycle is not None:
                conn.execute("SELECT relay_mark_flushed(%s)", (close_cycle,))
    except psycopg.Error as exc:
        if current is None or exc.sqlstate != FLUSHED_SQLSTATE:
            raise
        raise _Refused(current) from None
    return len(fresh)


def relay_start(src: "ConnPool | str") -> int:
    """G8: called once at start. Returns the number of unclean-start events recorded (0 = clean or first start)."""
    with _lease(src) as conn:
        return int(conn.execute("SELECT relay_start()").fetchone()[0])


def relay_clean_shutdown(src: "ConnPool | str") -> None:
    """G8: the relay flushed everything and is stopping normally."""
    with _lease(src) as conn:
        conn.execute("SELECT relay_clean_shutdown()")


def unflushed_closed_cycles(src: "ConnPool | str") -> list[str]:
    """G7: closed cycles still lacking the flushed marker."""
    with _lease(src) as conn:
        return [str(r[0]) for r in conn.execute("SELECT relay_unflushed_closed()").fetchall()]


def pending_unclean_starts(src: "ConnPool | str") -> list[dict]:
    """G8: unclean-start events nobody has notified yet, oldest first; read as `surveys_web`. Each carries what the
    participant notice needs: the cycle and the window ("if you sent between window_from and window_to ...").
    Admin/HR notice and L5 build on these rows; sending is not done here."""
    with _lease(src) as conn:
        rows = conn.execute(
            "SELECT id, cycle_id, window_from, window_to FROM relay_unclean_start"
            " WHERE notified_at IS NULL ORDER BY window_to, id"
        ).fetchall()
    return [{"id": r[0], "cycle_id": r[1], "window_from": r[2], "window_to": r[3]} for r in rows]


class Batcher:
    def __init__(self, writer: Callable[[list[Accepted]], int], *, size: int = BATCH_SIZE) -> None:
        self._writer = writer
        self._size = size
        self._lock = threading.Lock()
        self._items: list[Accepted] = []
        # G4: highest version accepted per token in this process, per cycle; dropped at the cycle's close flush
        self._seen: dict[str, dict[bytes, int]] = {}

    def add(self, item: Accepted) -> bool:
        """False when the same token with the same or a higher version was already accepted in this process (G4);
        otherwise queued, in place of an earlier version still waiting. N6: the batch size is counted per cycle, so a
        flush writes one cycle's answers only, and only by ballots new to this process: a person who sends their own
        answer again and again cannot force a batch out around someone else's."""
        with self._lock:
            seen = self._seen.setdefault(item.cycle_id, {})
            last = seen.get(item.token)
            if last is not None and item.version <= last:
                return False
            seen[item.token] = item.version
            for i, waiting in enumerate(self._items):
                if waiting.cycle_id == item.cycle_id and waiting.token == item.token:
                    self._items[i] = replace(item, new=waiting.new)
                    break
            else:
                self._items.append(replace(item, new=last is None))
            mine = [w for w in self._items if w.cycle_id == item.cycle_id]
            if sum(w.new for w in mine) >= self._size:
                self._flush_locked(mine)
        return True

    def cycles_waiting(self) -> set[str]:
        with self._lock:
            return {w.cycle_id for w in self._items}

    def pending(self) -> int:
        with self._lock:
            return len(self._items)

    def flush_cycle(self, cycle_id: str) -> None:
        """G3: the cycle is no longer launched; write everything waiting for it (may be a small batch, may be
        empty). G7: the same transaction sets the cycle's flushed marker, so this is the cycle's last write."""
        with self._lock:
            mine = [w for w in self._items if w.cycle_id == cycle_id]
            self._flush_locked(mine, close_cycle=cycle_id)
            if not any(w.cycle_id == cycle_id for w in self._items):
                self._seen.pop(cycle_id, None)  # the cycle is closed: nothing more is accepted for it

    def flush(self) -> None:
        """Normal shutdown (G3)."""
        with self._lock:
            if self._items:
                self._flush_locked(list(self._items))

    def _flush_locked(self, items: list[Accepted], close_cycle: str | None = None) -> None:
        try:
            if close_cycle is None:
                self._writer(shuffled(items))
            else:
                self._writer(shuffled(items), close_cycle=close_cycle)
        except Exception as exc:  # keep the answers and try again on the next trigger
            log.error("batch write failed: %s", type(exc).__name__)  # never the body or the cause text
            return
        gone = {id(w) for w in items}
        self._items = [w for w in self._items if id(w) not in gone]
