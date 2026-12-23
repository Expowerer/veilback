"""A changeable 360 ballot: what lets the person who sent an answer send a later version of it. Pure logic, no I/O.

The B6 nonce of such a ballot is the hash of a one-time ECDSA P-256 public key made in the browser, so the blind
signature covers the key without the signer seeing it. Every version is signed with that key and stored as one more
submission; nothing is overwritten or deleted, so the database cannot tell which earlier row a later one replaces.
The ballot's id and the version travel inside the encrypted answer, and aggregation keeps the highest version.

The stored commitment has its own domain tag and covers id and version: an answer of the unchangeable form (v2) cannot
match it, and a changeable one (v3) must name the ballot and version the relay checked. The same labels and layouts are
in `web/static/js/answer_form.js`.
"""

from __future__ import annotations

import hashlib
import hmac

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, utils

from veilback.core import protocol
from veilback.core.blind_ballot import ballot_info

MAX_VERSIONS = 50
PUBLIC_KEY_BYTES = 65  # uncompressed P-256 point
SIGNATURE_BYTES = 64  # r || s, as WebCrypto gives it
ID_BYTES = 32
_SALT_BYTES = 32


def _label(name: bytes) -> bytes:
    return protocol.prefix(2) + name + b"\x00"


def nonce(public_key: bytes) -> bytes:
    """The B6 nonce that ties a ballot to its key."""
    return hashlib.sha256(_label(b"edit-key") + public_key).digest()


def ballot_id(message: bytes) -> bytes:
    """Constant across versions. From the secret prepared message, so it is not the spent token or the receipt."""
    return hashlib.sha256(_label(b"edit-id") + message).digest()


def marker(message: bytes) -> bytes:
    """Says "this spent ballot is a changeable one"; not computable from the stored token."""
    return hashlib.sha384(_label(b"edit-marker") + message).digest()


def slot(message: bytes, version: int) -> bytes:
    """One per (ballot, version): a replayed version is not stored again."""
    return hashlib.sha384(_label(b"edit-slot") + bytes([version]) + message).digest()


def commit(cycle_id: str, reviewee: str, role: str, ballot: bytes, version: int, salt: bytes) -> bytes:
    if len(ballot) != ID_BYTES or len(salt) != _SALT_BYTES or not 1 <= version <= MAX_VERSIONS:
        raise ValueError("bad ballot id, version or salt")
    return hashlib.sha256(
        _label(b"target-edit") + ballot_info(cycle_id, reviewee, role) + ballot + bytes([version]) + salt).digest()


def signed_bytes(message: bytes, version: int, salt: bytes, ciphertext: bytes) -> bytes:
    return (_label(b"edit-sig") + hashlib.sha384(message).digest() + bytes([version]) + salt
            + hashlib.sha256(ciphertext).digest())


def verify(public_key: bytes, message: bytes, version: int, salt: bytes, ciphertext: bytes, signature: bytes) -> bool:
    """True iff `public_key` is the one the ballot was made with and it signed this version."""
    if len(public_key) != PUBLIC_KEY_BYTES or len(signature) != SIGNATURE_BYTES or not 1 <= version <= MAX_VERSIONS:
        return False
    if not hmac.compare_digest(message[-32:], nonce(public_key)):
        return False
    r, s = int.from_bytes(signature[:32], "big"), int.from_bytes(signature[32:], "big")
    try:
        key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), public_key)
        key.verify(utils.encode_dss_signature(r, s), signed_bytes(message, version, salt, ciphertext),
                   ec.ECDSA(hashes.SHA256()))
    except (InvalidSignature, ValueError):
        return False
    return True
