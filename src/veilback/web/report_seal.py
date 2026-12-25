"""Where the report keys meet the database (migration 0095). `core/report_crypto.py` does the cryptography.

The web process holds the private half (env SURVEYS_REPORT_KEY) and proves it at start (`register_web_key`); the jobs
hold only the public half (env SURVEYS_REPORT_PUBLIC_KEY). Every failure is a `ReportKeyError`: nothing is written or
shown in plain text instead."""
from __future__ import annotations

import json
import os
import uuid
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from psycopg.rows import tuple_row

from veilback.core import report_crypto as rc
from veilback.core.report_crypto import ReportKeyError

ENV_PRIVATE = "SURVEYS_REPORT_KEY"  # web process only
ENV_PUBLIC = "SURVEYS_REPORT_PUBLIC_KEY"  # aggregate / unlock jobs
_COLUMNS = {"payload": rc.PAYLOAD, "calibrated": rc.CALIBRATED, "calibration_reason": rc.REASON,
            "potential": rc.POTENTIAL, "summary": rc.SUMMARY,
            "recommendations": rc.RECOMMENDATIONS}


def private_key(env=None) -> bytes:
    env = os.environ if env is None else env
    return rc.parse_private(env.get(ENV_PRIVATE), ENV_PRIVATE)


def public_key(env=None) -> bytes:
    env = os.environ if env is None else env
    return rc.parse_public(env.get(ENV_PUBLIC), ENV_PUBLIC)


def _rows(conn, sql, params=()):
    with conn.cursor(row_factory=tuple_row) as cur:  # the web connection gives dicts, a job's gives tuples
        return cur.execute(sql, params).fetchall()


class CycleSeal:
    """The open data key of one cycle. `person` is the report's stored `reviewee` (the person key for a potential)."""

    def __init__(self, cycle_id, data_key: bytes):
        self.cycle_id, self._key = str(uuid.UUID(str(cycle_id))), data_key

    def seal(self, person: str, column: str, value):
        """The JSON text to store (cast it with `::jsonb`); None stays None."""
        if value is None:
            return None
        if column == "payload":
            text = json.dumps(value, ensure_ascii=False)
        elif column == "calibrated":
            text = str(score(value))
        else:
            text = str(value)
        return json.dumps(rc.seal(self._key, self.cycle_id, person, _COLUMNS[column], text))

    def open(self, person: str, column: str, envelope):
        if envelope is None:
            return None
        text = rc.open_sealed(self._key, self.cycle_id, person, _COLUMNS[column], envelope)
        if column == "payload":
            return json.loads(text)
        return Decimal(text) if column == "calibrated" else text

    def open_row(self, row: dict, person: str) -> dict:
        """A copy of a report row with every encrypted column it holds opened."""
        return {k: self.open(person, k, v) if k in _COLUMNS else v for k, v in row.items()}


def score(value) -> Decimal:
    """A calibrated score, one decimal, 1 to 5 (the database can no longer check the stored ciphertext)."""
    try:
        number = Decimal(str(value)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        raise ValueError("a calibrated score is a number") from None
    if not Decimal(1) <= number <= Decimal(5):
        raise ValueError("a calibrated score is between 1 and 5")
    return number


def for_cycle(conn, cycle_id) -> CycleSeal:
    """The web process's view of one cycle's key."""
    private = private_key()
    found = _rows(conn, "SELECT kid, wrapped FROM cycle_report_key WHERE cycle_id = %s", (str(cycle_id),))
    if not found:
        raise ReportKeyError("this cycle has no report key")
    kid, wrapped = found[0]
    if kid != rc.fingerprint(rc.public_of(private)):
        raise ReportKeyError(f"{ENV_PRIVATE} is not the key these reports were encrypted for")
    return CycleSeal(cycle_id, rc.unwrap_data_key(private, str(uuid.UUID(str(cycle_id))), bytes(wrapped)))


def register_web_key(conn, env=None) -> None:
    """At web start: refuse a key that cannot open what is stored, then record the proof the jobs rely on."""
    kid = rc.fingerprint(rc.public_of(private_key(env)))
    with conn.transaction():
        if _rows(conn, "SELECT 1 FROM cycle_report_key WHERE kid <> %s LIMIT 1", (kid,)):
            raise ReportKeyError(f"{ENV_PRIVATE} is not the key the stored reports were encrypted for")
        conn.execute("INSERT INTO report_key_registry (kid) VALUES (%s) "
                     "ON CONFLICT (kid) DO UPDATE SET verified_at = now()", (kid,))


def verified_by_web(conn, kid: str) -> bool:
    """True = `kid` is the key the web app LAST started with."""
    found = _rows(conn, "SELECT kid FROM report_key_registry ORDER BY verified_at DESC LIMIT 1")
    return bool(found) and found[0][0] == kid


def new_cycle_key(conn, cycle_id, public_raw: bytes) -> CycleSeal:
    """In the aggregate job's transaction: a fresh data key, stored wrapped to the report key."""
    cycle_id = str(uuid.UUID(str(cycle_id)))
    data_key = rc.new_data_key()
    conn.execute("INSERT INTO cycle_report_key (cycle_id, kid, wrapped) VALUES (%s, %s, %s)",
                 (cycle_id, rc.fingerprint(public_raw), rc.wrap_data_key(public_raw, cycle_id, data_key)))
    return CycleSeal(cycle_id, data_key)


def job_public_key(conn, env=None) -> bytes:
    """The jobs' preflight, before anything is decrypted or destroyed: a public key the web app can open."""
    public = public_key(env)
    if not verified_by_web(conn, rc.fingerprint(public)):
        raise ReportKeyError(f"{ENV_PUBLIC} does not match the key the web app last started with; "
                             f"start the web app with {ENV_PRIVATE} first")
    return public
