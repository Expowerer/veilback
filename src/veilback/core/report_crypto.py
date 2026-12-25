"""Encryption of finished 360 reports at rest (migration 0095). Pure logic, no I/O.

One X25519 report key pair per deployment, made offline: the private half lives only in the web process environment,
the public half in the environment of the jobs. Each cycle has its own random data key, stored wrapped (HPKE) to the
public half. Every stored field is one AES-256-GCM envelope `{"v": 1, "n": ..., "ct": ...}` whose associated data names
the cycle, the person and the field, so a value moved to another person, cycle or column does not open. The report
version is deliberately not bound: a correction of a published report keeps the stored payload.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hpke
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from veilback.core import protocol

PAYLOAD, CALIBRATED, REASON, POTENTIAL = "payload", "calibrated", "reason", "potential"
SUMMARY = "summary"  # HR's general description (0120)
RECOMMENDATIONS = "recommendations"  # the report's own copy of the texts (0165)
PADDED = {CALIBRATED: 8, POTENTIAL: 8}  # short values: one length for all, so the ciphertext does not tell which
_SUITE = hpke.Suite(hpke.KEM.X25519, hpke.KDF.HKDF_SHA256, hpke.AEAD.AES_128_GCM)


class ReportKeyError(Exception):
    """No key, a wrong key or a value that does not open. The message never carries content or key material."""


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _raw_key(text: str | None, name: str) -> bytes:
    if not (text or "").strip():
        raise ReportKeyError(f"{name} is not set")
    try:
        raw = base64.b64decode(text.strip(), validate=True)
    except (binascii.Error, ValueError):
        raw = b""
    if len(raw) != 32:
        raise ReportKeyError(f"{name} is not a report key (base64 of 32 bytes)")
    return raw


def parse_private(text: str | None, name: str) -> bytes:
    return _raw_key(text, name)


def parse_public(text: str | None, name: str) -> bytes:
    return _raw_key(text, name)


def public_of(private_raw: bytes) -> bytes:
    return X25519PrivateKey.from_private_bytes(private_raw).public_key().public_bytes_raw()


def new_key_pair() -> tuple[str, str]:
    """(private, public), base64. For the operator's offline step and for tests."""
    private = X25519PrivateKey.generate()
    return _b64(private.private_bytes_raw()), _b64(private.public_key().public_bytes_raw())


def fingerprint(public_raw: bytes) -> str:
    return hashlib.sha256(public_raw).hexdigest()


def _wrap_info(cycle_id: str) -> bytes:
    return protocol.prefix(1) + b"report-key/" + cycle_id.encode("utf-8")


def new_data_key() -> bytes:
    return AESGCM.generate_key(bit_length=256)


def wrap_data_key(public_raw: bytes, cycle_id: str, data_key: bytes) -> bytes:
    return _SUITE.encrypt(data_key, X25519PublicKey.from_public_bytes(public_raw), info=_wrap_info(cycle_id))


def unwrap_data_key(private_raw: bytes, cycle_id: str, wrapped: bytes) -> bytes:
    try:
        return _SUITE.decrypt(wrapped, X25519PrivateKey.from_private_bytes(private_raw), info=_wrap_info(cycle_id))
    except Exception:
        raise ReportKeyError("the report key of this cycle does not open") from None


def _aad(cycle_id: str, person: str, field: str) -> bytes:
    parts = (b"veilback/report/1", cycle_id.encode("utf-8"), person.encode("utf-8"), field.encode("ascii"))
    return b"".join(len(p).to_bytes(4, "big") + p for p in parts)


def seal(data_key: bytes, cycle_id: str, person: str, field: str, text: str) -> dict:
    nonce = os.urandom(12)
    plain = text.ljust(PADDED.get(field, 0)).encode("utf-8")
    ct = AESGCM(data_key).encrypt(nonce, plain, _aad(cycle_id, person, field))
    return {"v": 1, "n": _b64(nonce), "ct": _b64(ct)}


def open_sealed(data_key: bytes, cycle_id: str, person: str, field: str, envelope) -> str:
    """The text of one envelope. Anything else, plain text included, is refused: a reader never shows an unsealed value."""
    try:
        if not isinstance(envelope, dict) or set(envelope) != {"v", "n", "ct"} or envelope["v"] != 1:
            raise ValueError
        nonce, ct = (base64.b64decode(envelope[k], validate=True) for k in ("n", "ct"))
        text = AESGCM(data_key).decrypt(nonce, ct, _aad(cycle_id, person, field)).decode("utf-8")
    except (ValueError, TypeError, KeyError, InvalidTag):
        raise ReportKeyError("a stored report value does not open") from None
    return text.rstrip(" ") if field in PADDED else text
