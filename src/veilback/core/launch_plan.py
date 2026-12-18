"""K4: the launch step's crypto, pure. A fresh cycle answer key is made, split 2-of-3 (S1-S4), each share
is HPKE-wrapped to its holder's registered public key (K7: the frozen copy), and the private key is dropped.
Returns only public values and the 3 ciphertexts; the secret and the plaintext shares never leave this function."""

from __future__ import annotations

from dataclasses import dataclass

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from veilback.core import hpke, shamir


@dataclass(frozen=True)
class LaunchKeys:
    hpke_public_key: bytes  # 32 raw bytes, published to the answer form
    hpke_fingerprint: str  # full SHA-256 hex (what the aggregate job compares)
    wrapped: tuple[tuple[int, bytes], ...]  # (share index 1..3, ciphertext)


def build_launch_keys(cycle_id: str, holder_public_keys: list[bytes]) -> LaunchKeys:
    n = len(holder_public_keys)
    if n not in (shamir.THRESHOLD, shamir.N_SHARES) or len(set(holder_public_keys)) != n:
        raise ValueError("need 3 distinct holder keys (2 only for the dev TEST launch)")
    secret = shamir.new_secret()
    pub = X25519PrivateKey.from_private_bytes(secret).public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    shares = shamir.split_secret(secret, n_shares=n)
    wrapped = tuple((sh.index, hpke.wrap_share(holder_public_keys[sh.index - 1], cycle_id, sh.index, sh.encode()))
                    for sh in shares)
    return LaunchKeys(pub, shamir.public_key_fingerprint(secret), wrapped)
