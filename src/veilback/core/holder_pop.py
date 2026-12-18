"""Proof that a key holder owns the private key behind a registered fingerprint (key confirmation).

The server makes a challenge, seals it (HPKE, the suite of core/hpke.py, a context label of its own) to the holder's
registered X25519 public key and hands out the ciphertext with an opaque token. Only the real key file can open it;
the browser returns the plaintext and the server compares in constant time. Nothing is stored: the challenge is a
keyed hash (derived from the master key) of the holder, the fingerprint and the token's random nonce and expiry, so the
server recomputes it. A token is therefore bound to one holder and one key, expires, and cannot be turned into another
holder's challenge. A replay is harmless: confirmation only acts on a still-unconfirmed key, so it succeeds once.
Pure logic, no I/O (the clock is a parameter)."""

from __future__ import annotations

import hashlib
import hmac
import os

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey

from veilback.core import protocol
from veilback.core.hpke import SUITE_ID, _SUITE

TTL_SECONDS = 600
_NONCE_LEN = 16


def info_for(email: str, fingerprint: str) -> bytes:
    """HPKE ``info``: a label distinct from the share and answer labels, bound to the holder and the key. The browser
    twin is ``popInfo`` in static/js/holder_key.js; the strings must stay byte-identical."""
    return protocol.prefix(1) + b"holder-pop/" + email.lower().encode("utf-8") + b"/" + fingerprint.encode("ascii")


def _challenge(master_key: str, email: str, fingerprint: str, nonce: bytes, expires: int) -> bytes:
    derived = hmac.new(master_key.encode("utf-8"), b"holder-pop/challenge/v1", hashlib.sha256).digest()
    parts = (email.lower().encode("utf-8"), fingerprint.encode("ascii"), nonce, expires.to_bytes(8, "big"))
    return hmac.new(derived, b"".join(len(p).to_bytes(4, "big") + p for p in parts), hashlib.sha256).digest()


def issue(master_key: str, email: str, public_key_raw: bytes, fingerprint: str, now: int) -> tuple[bytes, bytes]:
    """-> (token, sealed envelope). The envelope is ``0x01 || enc || ciphertext`` like the other HPKE envelopes."""
    nonce, expires = os.urandom(_NONCE_LEN), now + TTL_SECONDS
    challenge = _challenge(master_key, email, fingerprint, nonce, expires)
    sealed = _SUITE.encrypt(challenge, X25519PublicKey.from_public_bytes(public_key_raw), info=info_for(email, fingerprint))
    return nonce + expires.to_bytes(8, "big"), bytes([SUITE_ID]) + sealed


def check(master_key: str, email: str, fingerprint: str, token: bytes, response: bytes, now: int) -> bool:
    """True only for an unexpired token issued for this holder and key whose challenge the response repeats."""
    if len(token) != _NONCE_LEN + 8:
        return False
    nonce, expires = token[:_NONCE_LEN], int.from_bytes(token[_NONCE_LEN:], "big")
    if now > expires:
        return False
    return hmac.compare_digest(_challenge(master_key, email, fingerprint, nonce, expires), response)


def open_sealed(private_key_raw: bytes, email: str, fingerprint: str, envelope: bytes) -> bytes:
    """The holder's side (Python twin of the browser step; used by tests)."""
    if not envelope or envelope[0] != SUITE_ID:
        raise ValueError("suite")
    return _SUITE.decrypt(envelope[1:], X25519PrivateKey.from_private_bytes(private_key_raw), info=info_for(email, fingerprint))
