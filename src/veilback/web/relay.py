"""surveys-relay: the only process that receives ballots.

Serves `POST /b/submit` and the compose healthcheck `GET /healthz` (fixed text, nothing else). Never sets or reads a cookie, never logs a request or a client
address, connects only as `surveys_submit` (env SURVEYS_SUBMIT_DATABASE_URL).

Request body (JSON, <= 64 KiB), binary fields standard base64:
  {"cycle_id": uuid, "reviewee": str, "role": str, "salt": b64 (32 bytes), "message": b64, "signature": b64,
   "ciphertext": b64}
`message` is the prepared ballot message (32-byte prefix || B6 canonical message) the signature covers; the
signature is checked under the key derived (B7) from the cycle x role key for this cycle | reviewee | role.
Reviewee, role and salt are used in memory only, to check B4/B6/B7 and to derive the stored
`target_commit`; nothing target-shaped is stored, and no SQL per submit names a target or a token.
A changeable ballot (core/edit_ballot.py) adds "key" (b64, 65 bytes), "version" (int, 1..50) and
"version_signature" (b64, 64 bytes), on its first send and on every later one: the two look the same here.
Answers: 200 {"status":"stored"} | 200 {"status":"already_stored"} | 400 {"status":"not_accepted"} (one fixed
body for every check failure) | 400 {"status":"past_deadline"} (the cycle is launched and its deadline has passed:
nothing was checked, the browser keeps its ballot for an extension) | 503 {"status":"unavailable"} (the database,
never a check).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import json
import logging
import os
import uuid
from typing import Protocol

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route

from veilback.web.relay_batch import (
    Accepted,
    Batcher,
    ConnPool,
    relay_clean_shutdown,
    relay_start,
    unflushed_closed_cycles,
    write_batch,
)
from veilback.core import blind_ballot, edit_ballot
from veilback.core.answer_schema import SALT_BYTES, target_commit
from veilback.core.hpke import SUITE_ID

log = logging.getLogger("surveys.relay")

MAX_BODY = 64 * 1024
_PREFIX_LEN = 32  # blind_ballot.prepare(): random prefix before the B6 message
_MIN_ENVELOPE = 1 + 32 + 16  # suite byte + X25519 enc + AES-GCM tag
_MAX_REVIEWEE = 320
_FIELDS = {"cycle_id", "reviewee", "role", "salt", "message", "signature", "ciphertext"}
_EDIT_FIELDS = _FIELDS | {"key", "version", "version_signature"}
_NOT_ACCEPTED ={"status": "not_accepted"}


class Store(Protocol):
    def sign_key(self, cycle_id: str, role: str) -> bytes | None:
        """DER public key for the cycle x role, only while the cycle accepts answers (launched, and before the deadline
        where the rules say so, view cycle_accepting); else None."""

    def cycle_launched(self, cycle_id: str) -> bool:
        """False once the cycle is closed (G3: the relay then writes what it still holds for it)."""

    def cycle_accepting(self, cycle_id: str) -> bool:
        """False for a launched cycle only when its deadline has passed (view cycle_accepting)."""

    def unflushed_closed(self) -> list[str]:
        """G7: closed cycles that still lack the flushed marker (the tick marks them even with nothing waiting)."""

    def record_start(self) -> int:
        """G8: a start without the previous clean-shutdown record persists one event per launched cycle."""

    def record_clean_shutdown(self) -> None:
        """G8: everything was flushed and the relay is stopping normally."""


class PgStore:
    def __init__(self, pool: ConnPool) -> None:
        self._pool = pool

    def sign_key(self, cycle_id: str, role: str) -> bytes | None:
        with self._pool.connection() as conn:
            row = conn.execute(
                "SELECT k.public_key FROM cycle_accepting c"
                " JOIN cycle_key_public k ON k.cycle_id = c.id AND k.role = %s WHERE c.id = %s",
                (blind_ballot.key_role(role), cycle_id),
            ).fetchone()
        return bytes(row[0]) if row else None

    def cycle_launched(self, cycle_id: str) -> bool:
        with self._pool.connection() as conn:
            return conn.execute("SELECT 1 FROM cycle_launched WHERE id = %s", (cycle_id,)).fetchone() is not None

    def cycle_accepting(self, cycle_id: str) -> bool:
        with self._pool.connection() as conn:
            return conn.execute("SELECT 1 FROM cycle_accepting WHERE id = %s", (cycle_id,)).fetchone() is not None

    def unflushed_closed(self) -> list[str]:
        return unflushed_closed_cycles(self._pool)

    def record_start(self) -> int:
        return relay_start(self._pool)

    def record_clean_shutdown(self) -> None:
        relay_clean_shutdown(self._pool)


class _Refuse(Exception):
    pass


class _PastDeadline(Exception):
    pass


def _b64(value: object) -> bytes:
    if not isinstance(value, str):
        raise _Refuse
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise _Refuse from None


async def _read_body(request: Request) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isdigit() or int(declared) > MAX_BODY):
        raise _Refuse
    buf = bytearray()
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > MAX_BODY:
            raise _Refuse
    return bytes(buf)


def _check(store: Store, raw: bytes) -> Accepted:
    """G2: every check, nothing kept. Raises _Refuse on any failure."""
    try:
        data = json.loads(raw)
    except ValueError:
        raise _Refuse from None
    if not isinstance(data, dict) or set(data) not in (_FIELDS, _EDIT_FIELDS):
        raise _Refuse
    cycle_raw, reviewee, role = data["cycle_id"], data["reviewee"], data["role"]
    if not (isinstance(cycle_raw, str) and isinstance(reviewee, str) and isinstance(role, str)):
        raise _Refuse
    try:
        cycle_id = str(uuid.UUID(cycle_raw))
    except ValueError:
        raise _Refuse from None
    if cycle_id != cycle_raw or role not in blind_ballot.NAMED_ROLES or not 0 < len(reviewee) <= _MAX_REVIEWEE:
        raise _Refuse
    message, signature, ciphertext = _b64(data["message"]), _b64(data["signature"]), _b64(data["ciphertext"])
    salt = _b64(data["salt"])
    if len(salt) != SALT_BYTES:
        raise _Refuse

    key_der = store.sign_key(cycle_id, role)  # None = cycle not accepting, or no key for this role
    if key_der is None:
        # by the server's clock, never the device's: only this answer lets the browser keep its ballot
        if store.cycle_launched(cycle_id) and not store.cycle_accepting(cycle_id):
            raise _PastDeadline
        raise _Refuse
    try:
        pk = serialization.load_der_public_key(key_der)
        info = blind_ballot.ballot_info(cycle_id, reviewee, role)  # B7: the key derived for this target
        if not isinstance(pk, rsa.RSAPublicKey) or not blind_ballot.verify(pk, message, signature, info):  # B4
            raise _Refuse
        blind_ballot.check_target(message[_PREFIX_LEN:], cycle_id, reviewee, role)  # B6
    except (ValueError, TypeError):  # BallotError is a ValueError
        raise _Refuse from None
    if len(ciphertext) < _MIN_ENVELOPE or ciphertext[0] != SUITE_ID:  # H1
        raise _Refuse
    token = blind_ballot.ballot_token(message)
    if set(data) == _FIELDS:
        return Accepted(token, cycle_id, target_commit(cycle_id, reviewee, role, salt), ciphertext)
    key, vsig, version = _b64(data["key"]), _b64(data["version_signature"]), data["version"]
    # a pulse wave has no changeable ballots; type() so that True and 1.0 are refused
    if role == "pulse" or type(version) is not int:
        raise _Refuse
    if not edit_ballot.verify(key, message, version, salt, ciphertext, vsig):
        raise _Refuse
    commit = edit_ballot.commit(cycle_id, reviewee, role, edit_ballot.ballot_id(message), version, salt)
    return Accepted(token, cycle_id, commit, ciphertext, version=version,
                    marker=edit_ballot.marker(message), slot=edit_ballot.slot(message, version))


def _handle(store: Store, batcher: Batcher, raw: bytes) -> dict:
    item = _check(store, raw)
    if not batcher.add(item):  # B3 / G4: a token seen in this process; a replay after a restart hits ON CONFLICT
        return {"status": "already_stored"}
    return {"status": "stored"}


def database_url() -> str:
    return os.environ["SURVEYS_SUBMIT_DATABASE_URL"]


def _pg_batcher(pool) -> Batcher:
    """The production writer: the Batcher calls it as writer(items) and, at a cycle close, writer(items, close_cycle=...)."""
    return Batcher(lambda items, close_cycle=None: write_batch(pool, items, close_cycle))


def create_app(store: Store | None = None, batcher: Batcher | None = None, *, tick: float = 15.0) -> Starlette:
    state: dict = {}

    def deps() -> tuple[Store, Batcher]:
        if "store" not in state:
            pool = None if store and batcher else ConnPool(database_url())
            state["pool"] = pool
            state["store"] = store or PgStore(pool)
            state["batcher"] = batcher or _pg_batcher(pool)
        return state["store"], state["batcher"]

    async def submit(request: Request) -> JSONResponse:
        try:
            raw = await _read_body(request)
            st, ba = deps()
            return JSONResponse(await run_in_threadpool(_handle, st, ba, raw))
        except _Refuse:
            return JSONResponse(_NOT_ACCEPTED, status_code=400)
        except _PastDeadline:
            return JSONResponse({"status": "past_deadline"}, status_code=400)
        except Exception as exc:  # no request body, no cause text in the log (G1)
            log.error("submit failed: %s", type(exc).__name__)
            return JSONResponse({"status": "unavailable"}, status_code=503)

    async def healthz(_request: Request) -> PlainTextResponse:  # compose healthcheck: no DB, no state, no log line
        return PlainTextResponse("ok")

    @contextlib.asynccontextmanager
    async def lifespan(_app: Starlette):
        st, ba = deps()

        def close_check() -> None:
            # G3: no timer; a cycle that is no longer launched is written out. G7: that write is the cycle's last
            # and sets the flushed marker, also for a closed cycle the relay holds nothing for.
            for cycle_id in ba.cycles_waiting() | set(st.unflushed_closed()):
                if not st.cycle_launched(cycle_id):
                    ba.flush_cycle(cycle_id)

        def clean_stop() -> None:
            ba.flush()  # G3: flush on normal shutdown
            if ba.pending() == 0:  # G8: a clean shutdown is recorded only when nothing was left behind
                try:
                    st.record_clean_shutdown()
                except Exception as exc:
                    log.error("clean shutdown record failed: %s", type(exc).__name__)
            else:
                log.error("shutdown with answers still waiting")

        async def ticker() -> None:
            while True:
                await asyncio.sleep(tick)
                try:
                    await run_in_threadpool(close_check)
                except Exception as exc:  # the tick must survive a database blip (G1: type name only)
                    log.error("close check failed: %s", type(exc).__name__)

        events = await run_in_threadpool(st.record_start)  # G8: start without a clean-shutdown record = event rows
        if events:
            log.error("unclean start: %d event(s) recorded", events)
        task = asyncio.create_task(ticker())
        try:
            yield
        finally:
            task.cancel()
            await run_in_threadpool(clean_stop)
            if state.get("pool"):
                state["pool"].close()

    return Starlette(routes=[Route("/b/submit", submit, methods=["POST"]), Route("/healthz", healthz, methods=["GET"])],
                     lifespan=lifespan)


def main() -> None:
    import uvicorn

    uvicorn.run(
        create_app(),
        host=os.environ.get("SURVEYS_RELAY_HOST", "127.0.0.1"),
        port=int(os.environ.get("SURVEYS_RELAY_PORT", "8091")),
        access_log=False,
        server_header=False,
    )


if __name__ == "__main__":
    main()
