"""2-of-3 Shamir split of the cycle's 32-byte X25519 decryption key (rules S1-S4).

Pure logic, no I/O.

Field: the Mersenne prime P = 2^521 - 1 (> 2^256, as S1 requires). The secret
is the integer value of the 32 key bytes (big-endian), always < 2^256 < P.
The polynomial is f(x) = secret + a*x mod P with a uniform in [0, P); share i
is (i, f(i)) for i in 1..3. One share alone is consistent with every
candidate secret in the field (S1), because a is uniform.

Shares are not secret in transit beyond what they reveal; the text encoding
is plain hex fields so a holder can store it.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

PRIME = 2**521 - 1
SECRET_BYTES = 32
N_SHARES = 3
THRESHOLD = 2
_PREFIX = "fps1"
_DIGITS = re.compile(r"[0-9]{1,3}")
_HEX = re.compile(r"[0-9a-f]{1,131}")  # 521 bits = 131 hex chars


class ShamirError(ValueError):
    """Split or reconstruction refused."""


@dataclass(frozen=True)
class Share:
    split_id: str  # hex, identifies one split
    index: int  # 1..3
    y: int  # f(index) mod PRIME
    fingerprint: str  # full SHA-256 hex of the raw public key

    def encode(self) -> str:
        return f"{_PREFIX}:{self.split_id}:{self.index}:{self.y:x}:{self.fingerprint}"

    @classmethod
    def decode(cls, text: str) -> Share:
        parts = text.strip().split(":")
        if len(parts) != 5 or parts[0] != _PREFIX:
            raise ShamirError("not a share encoding")
        if not (_DIGITS.fullmatch(parts[2]) and _HEX.fullmatch(parts[3])):
            raise ShamirError("malformed share encoding")  # no signs, underscores, 0x, unicode digits
        share = cls(parts[1], int(parts[2]), int(parts[3], 16), parts[4])
        if not 1 <= share.index <= N_SHARES or not 0 <= share.y < PRIME:
            raise ShamirError("share values out of range")
        return share


def is_canonical_secret(secret: bytes) -> bool:
    """Clamped X25519 form: low 3 bits of byte 0 clear, top bit of byte 31 clear, next bit set."""
    return (
        len(secret) == SECRET_BYTES
        and secret[0] & 0b111 == 0
        and secret[31] & 0b1100_0000 == 0b0100_0000
    )


def new_secret() -> bytes:
    """A fresh random X25519 private key in canonical (clamped) form (S3, S4)."""
    b = bytearray(secrets.token_bytes(SECRET_BYTES))
    b[0] &= 0xF8
    b[31] = (b[31] & 0x7F) | 0x40
    return bytes(b)


def public_key_fingerprint(secret: bytes) -> str:
    """SHA-256 hex of the raw X25519 public key derived from the private key."""
    if len(secret) != SECRET_BYTES:
        raise ShamirError("secret must be 32 bytes")
    pub = X25519PrivateKey.from_private_bytes(secret).public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    return hashlib.sha256(pub).hexdigest()


def display_fingerprint(fingerprint: str) -> str:
    """First 16 hex chars as 4 groups of 4, e.g. 'ab12 cd34 ef56 7890'."""
    head = fingerprint[:16]
    return " ".join(head[i : i + 4] for i in range(0, 16, 4))


def split_secret(
    secret: bytes,
    *,
    n_shares: int = N_SHARES,
    _rand_below: Callable[[int], int] = secrets.randbelow,  # tests only
) -> list[Share]:
    """Split into `n_shares` shares (3 normally, any 2 reconstruct; 2 only for the dev TEST launch, then both are needed:
    the threshold is 2 either way). Randomness from `secrets` (S4)."""
    if n_shares not in (THRESHOLD, N_SHARES):
        raise ShamirError("2 or 3 shares only")
    if not is_canonical_secret(secret):
        raise ShamirError("secret is not in canonical (clamped) X25519 form; use new_secret()")
    fingerprint = public_key_fingerprint(secret)
    s = int.from_bytes(secret, "big")
    a = _rand_below(PRIME)
    split_id = secrets.token_hex(8)
    return [Share(split_id, i, (s + a * i) % PRIME, fingerprint) for i in range(1, n_shares + 1)]


def reconstruct_secret(shares: list[Share]) -> bytes:
    """Rebuild the 32-byte secret; refuses per S3."""
    if len(shares) < THRESHOLD:
        raise ShamirError("need at least 2 shares")
    for sh in shares:
        if type(sh.index) is not int or type(sh.y) is not int:
            raise ShamirError("share values out of range")
        if not 1 <= sh.index <= N_SHARES or not 0 <= sh.y < PRIME:
            raise ShamirError("share values out of range")
    if len({sh.split_id for sh in shares}) != 1:
        raise ShamirError("shares come from different splits")
    if len({sh.fingerprint for sh in shares}) != 1:
        raise ShamirError("shares carry different fingerprints")
    if len({sh.index for sh in shares}) != len(shares):
        raise ShamirError("duplicate share index")
    s1, s2 = shares[0], shares[1]
    # line through (x1,y1),(x2,y2): slope a, secret = y1 - a*x1
    a = (s2.y - s1.y) * pow(s2.index - s1.index, -1, PRIME) % PRIME
    s = (s1.y - a * s1.index) % PRIME
    for sh in shares[2:]:  # stricter: every extra share must lie on the same line
        if (s + a * sh.index) % PRIME != sh.y:
            raise ShamirError("shares are inconsistent with each other")
    if s >> (8 * SECRET_BYTES):
        raise ShamirError("reconstructed value is not a 32-byte secret")
    secret = s.to_bytes(SECRET_BYTES, "big")
    if not is_canonical_secret(secret):  # bits X25519 ignores were changed
        raise ShamirError("reconstructed value is not a canonical X25519 key")
    if public_key_fingerprint(secret) != s1.fingerprint:
        raise ShamirError("reconstructed key does not match the fingerprint")
    return secret
