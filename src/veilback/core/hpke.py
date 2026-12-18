"""Survey answer encryption: HPKE base mode (RFC 9180), one fixed suite.

Suite: DHKEM(X25519, HKDF-SHA256), HKDF-SHA256, AES-128-GCM.
Envelope = 1 version/suite byte (0x01 = that suite) + the library's ``enc || ciphertext``.
Pure logic, no I/O.
"""

from __future__ import annotations

from cryptography.hazmat.primitives import hpke
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)

from veilback.core import protocol

SUITE_ID = 0x01  # H1: the only accepted suite/version byte
_SUITE = hpke.Suite(hpke.KEM.X25519, hpke.KDF.HKDF_SHA256, hpke.AEAD.AES_128_GCM)


class HpkeError(Exception):
    """Every decryption failure; one fixed message (H4)."""

    def __init__(self) -> None:
        super().__init__("answer could not be decrypted")


def info_for(cycle_id: str) -> bytes:
    """H2: HPKE ``info`` binding a ciphertext to one cycle."""
    return protocol.prefix(1) + cycle_id.encode("utf-8")


def encrypt_answer(public_key_raw: bytes, cycle_id: str, plaintext: bytes) -> bytes:
    pub = X25519PublicKey.from_public_bytes(public_key_raw)
    return bytes([SUITE_ID]) + _SUITE.encrypt(plaintext, pub, info=info_for(cycle_id))


def share_info(cycle_id: str, idx: int) -> bytes:
    """K4: HPKE ``info`` binding a wrapped key share to one cycle and one share index. The browser twin is
    ``shareInfo`` in static/js/holder_key.js; the strings must stay byte-identical."""
    return protocol.prefix(1) + b"share/" + cycle_id.encode("utf-8") + b"/" + str(idx).encode("ascii")


def wrap_share(holder_public_key_raw: bytes, cycle_id: str, idx: int, share_text: str) -> bytes:
    """K4: the share's text line (``fps1:...``) encrypted to its holder's public key; same envelope as answers."""
    pub = X25519PublicKey.from_public_bytes(holder_public_key_raw)
    return bytes([SUITE_ID]) + _SUITE.encrypt(share_text.encode("ascii"), pub, info=share_info(cycle_id, idx))


def unwrap_share(holder_private_key_raw: bytes, cycle_id: str, idx: int, envelope: bytes) -> str:
    try:
        if not envelope or envelope[0] != SUITE_ID:
            raise ValueError
        priv = X25519PrivateKey.from_private_bytes(holder_private_key_raw)
        return _SUITE.decrypt(envelope[1:], priv, info=share_info(cycle_id, idx)).decode("ascii")
    except Exception:
        raise HpkeError() from None


def unlock_info(cycle_id: str, window_id: str, idx: int) -> bytes:
    """U5: HPKE ``info`` binding a share sent to an unlock worker to one cycle, one window and one share index. The browser
    twin is ``unlockInfo`` in static/js/unlock.js; the strings must stay byte-identical."""
    return (protocol.prefix(1) + b"unlock/" + cycle_id.encode("utf-8") + b"/" + window_id.encode("utf-8") + b"/"
            + str(idx).encode("ascii"))


def seal_unlock_share(worker_public_key_raw: bytes, cycle_id: str, window_id: str, idx: int, share_text: str) -> bytes:
    """U5 (Python twin of the browser step; used by tests): the share's text line encrypted to the window's one-time key."""
    pub = X25519PublicKey.from_public_bytes(worker_public_key_raw)
    return bytes([SUITE_ID]) + _SUITE.encrypt(share_text.encode("ascii"), pub,
                                              info=unlock_info(cycle_id, window_id, idx))


def open_unlock_share(worker_private_key_raw: bytes, cycle_id: str, window_id: str, idx: int, envelope: bytes) -> str:
    """U7: the worker decrypts one holder's share in memory. Any failure is the same fixed error (H4)."""
    try:
        if not envelope or envelope[0] != SUITE_ID:
            raise ValueError
        priv = X25519PrivateKey.from_private_bytes(worker_private_key_raw)
        return _SUITE.decrypt(envelope[1:], priv, info=unlock_info(cycle_id, window_id, idx)).decode("ascii")
    except Exception:
        raise HpkeError() from None


def decrypt_answer(private_key_raw: bytes, cycle_id: str, envelope: bytes) -> bytes:
    # H1/H4: any failure, whatever the cause, is the same error with no detail.
    try:
        if not envelope or envelope[0] != SUITE_ID:
            raise ValueError
        priv = X25519PrivateKey.from_private_bytes(private_key_raw)
        return _SUITE.decrypt(envelope[1:], priv, info=info_for(cycle_id))
    except Exception:
        raise HpkeError() from None
