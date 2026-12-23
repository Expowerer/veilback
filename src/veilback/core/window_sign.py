"""The unlock service's signature over one window key. ECDSA P-256 with SHA-256: every browser that runs the holder page
has it in WebCrypto. The private half exists only in the service's key file; the public half is registered in the database
and each holder pins its fingerprint from outside the application. Pure: no I/O. Not independently reviewed."""
from __future__ import annotations

import base64
import hashlib

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils

from veilback.core import protocol

CURVE = ec.SECP256R1()
ALGORITHM = ec.ECDSA(hashes.SHA256())


def public_bytes(private: ec.EllipticCurvePrivateKey) -> bytes:
    """The 65-byte uncompressed point: WebCrypto's "raw" format."""
    return private.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def fingerprint(public_key: bytes) -> str:
    return hashlib.sha256(public_key).hexdigest()


def display(fp: str) -> str:
    """The first 128 bits in groups of 4: what holders type."""
    return " ".join(fp[i:i + 4] for i in range(0, 32, 4))


def message(cycle_id: str, window_id: str, window_public_key: bytes, expires: int, version: str) -> bytes:
    """What is signed; static/js/holder_key.js windowMessage() builds the same bytes. No field can hold a newline."""
    return "\n".join((f"{protocol.namespace()}/v1/unlock-window", str(cycle_id), str(window_id),
                      base64.b64encode(window_public_key).decode(), str(int(expires)), version)).encode("ascii")


def sign(private: ec.EllipticCurvePrivateKey, data: bytes) -> bytes:
    """r || s, 32 bytes each (WebCrypto's form of the signature)."""
    r, s = utils.decode_dss_signature(private.sign(data, ALGORITHM))
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def verify(public_key: bytes, signature: bytes, data: bytes) -> bool:
    if len(signature) != 64:
        return False
    try:
        key = ec.EllipticCurvePublicKey.from_encoded_point(CURVE, public_key)
        key.verify(utils.encode_dss_signature(int.from_bytes(signature[:32], "big"), int.from_bytes(signature[32:], "big")),
                   data, ALGORITHM)
    except (InvalidSignature, ValueError):
        return False
    return True
