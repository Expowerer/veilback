"""RSA blind-signature ballots: RFC 9474 RSABSSA-SHA384-PSS-Randomized, and with public metadata `info` the
partially blind RSAPBSSA-SHA384-PSS-Randomized of draft-irtf-cfrg-partially-blind-rsa-02 (RULES B7).

Pure logic, no I/O. Rules: section B.
Randomness comes from `secrets`; the `_`-prefixed keyword arguments exist for test vectors only.
`info=None` means plain RFC 9474; a cycle ballot always uses `info` = `ballot_info(...)`.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from veilback.core import openssl_prime, protocol

_HASH = hashlib.sha384
_HLEN = 48
_SLEN = 48
_PREFIX_LEN = 32

PublicKey = rsa.RSAPublicKey
PrivateKey = rsa.RSAPrivateKey


class BallotError(ValueError):
    pass


@dataclass(frozen=True)
class BlindedBallot:
    message: bytes  # prepared message (prefix || msg); stays with the voter
    blinded_msg: bytes  # the only thing sent to the signer
    inv: int  # blinding inverse; stays with the voter
    info: bytes | None = None  # B7 public metadata the ballot was blinded for


_SIEVE = [3, 5, 7] + [x for x in range(11, 4000, 2) if all(x % d for d in range(3, int(x**0.5) + 1, 2))]


def _probable_prime(n: int, rounds: int) -> bool:
    d, s = n - 1, 0
    while d % 2 == 0:
        d //= 2
        s += 1
    for i in range(rounds):
        a = 2 if i == 0 else secrets.randbelow(n - 3) + 2
        x = pow(a, d, n)
        if x in (1, n - 1):
            continue
        for _ in range(s - 1):
            x = pow(x, 2, n)
            if x == n - 1:
                break
        else:
            return False
    return True


def _is_safe_prime(p: int, bits: int) -> bool:
    """p of exactly `bits` bits with the top two set, p and (p - 1) / 2 prime (draft 4.1)."""
    return (p.bit_length() == bits and p >> (bits - 2) == 0b11 and p % 4 == 3
            and _probable_prime((p - 1) // 2, 24) and _probable_prime(p, 24))


def _safe_prime(bits: int) -> int:
    """A safe prime from OpenSSL, checked here in full; the pure Python search when OpenSSL gives none or a wrong one."""
    p = openssl_prime.safe_prime(bits)
    return p if p is not None and _is_safe_prime(p, bits) else _safe_prime_python(bits)


def _safe_prime_python(bits: int) -> int:
    """p = 2q + 1 with p and q prime, p of exactly `bits` bits, top two bits set (draft 4.1 SafePrime).
    Windowed sieve over q and 2q + 1, then Fermat and Miller-Rabin; pure Python."""
    window = 1 << 15
    while True:
        q0 = secrets.randbits(bits - 1) | (0b11 << (bits - 3)) | 1
        bad = bytearray(window)
        for ell in _SIEVE:
            for target in (0, (ell - 1) // 2):  # q = 0, or 2q + 1 = 0 (mod ell)
                start = ((target - q0) * ((ell + 1) // 2)) % ell
                bad[start::ell] = b"\x01" * len(range(start, window, ell))
        for k in range(window):
            if bad[k]:
                continue
            q = q0 + 2 * k
            p = 2 * q + 1
            if p.bit_length() != bits:
                break
            if pow(2, q - 1, q) == 1 and pow(2, p - 1, p) == 1 and _probable_prime(q, 24) and _probable_prime(p, 24):
                return p


def generate_keypair(bits: int = 4096) -> PrivateKey:
    """B4/B7: the cycle x role signing key. RSAPBSSA needs n = p*q with p and q safe primes (draft 4.1), so that
    every metadata-derived exponent has an inverse; e = 65537. Seconds with OpenSSL, minutes without it: a
    launch/setup step, never a request."""
    if bits % 16:
        raise BallotError("modulus bits must be a multiple of 16")
    p = _safe_prime(bits // 2)
    q = _safe_prime(bits // 2)
    while q == p:
        q = _safe_prime(bits // 2)
    return private_from_primes(p, q)


def private_from_primes(p: int, q: int, e: int = 65537) -> PrivateKey:
    d = pow(e, -1, (p - 1) * (q - 1))
    return rsa.RSAPrivateNumbers(
        p, q, d, d % (p - 1), d % (q - 1), pow(q, -1, p), rsa.RSAPublicNumbers(e, p * q)
    ).private_key(unsafe_skip_rsa_key_validation=True)


def _pb_exponent(n: int, info: bytes) -> int:
    """Draft 4.6 DerivePublicKey: the metadata-specific public exponent e'."""
    if n.bit_length() % 16:
        raise BallotError("modulus bits must be a multiple of 16")
    k_len = n.bit_length() // 8
    lam = k_len // 2
    okm = bytearray(
        HKDF(hashes.SHA384(), lam + 16, n.to_bytes(k_len, "big"), b"PBRSA").derive(b"key" + info + b"\x00")
    )
    okm[0] &= 0x3F
    okm[lam - 1] |= 0x01
    return int.from_bytes(okm[:lam], "big")


def _prime_msg(msg: bytes, info: bytes | None) -> bytes:
    if info is None:
        return msg
    return b"msg" + len(info).to_bytes(4, "big") + info + msg


def _mgf1(seed: bytes, length: int) -> bytes:
    out = b""
    counter = 0
    while len(out) < length:
        out += _HASH(seed + counter.to_bytes(4, "big")).digest()
        counter += 1
    return out[:length]


def _emsa_pss_encode(msg: bytes, em_bits: int, salt: bytes) -> bytes:
    em_len = (em_bits + 7) // 8
    if em_len < _HLEN + len(salt) + 2:
        raise BallotError("modulus too small")
    h = _HASH(b"\x00" * 8 + _HASH(msg).digest() + salt).digest()
    db = b"\x00" * (em_len - len(salt) - _HLEN - 2) + b"\x01" + salt
    masked = bytearray(a ^ b for a, b in zip(db, _mgf1(h, em_len - _HLEN - 1)))
    masked[0] &= 0xFF >> (8 * em_len - em_bits)
    return bytes(masked) + h + b"\xbc"


def _emsa_pss_verify(msg: bytes, em: bytes, em_bits: int) -> bool:
    em_len = (em_bits + 7) // 8
    if len(em) != em_len or em_len < _HLEN + _SLEN + 2 or em[-1] != 0xBC:
        return False
    masked, h = em[: em_len - _HLEN - 1], em[em_len - _HLEN - 1 : -1]
    top = 8 * em_len - em_bits
    if top and masked[0] >> (8 - top):
        return False
    db = bytearray(a ^ b for a, b in zip(masked, _mgf1(h, em_len - _HLEN - 1)))
    db[0] &= 0xFF >> top
    pad = em_len - _HLEN - _SLEN - 2
    if any(db[:pad]) or db[pad] != 0x01:
        return False
    salt = bytes(db[pad + 1 :])
    return secrets.compare_digest(_HASH(b"\x00" * 8 + _HASH(msg).digest() + salt).digest(), h)


def _nums(pk: PublicKey) -> tuple[int, int, int]:
    n = pk.public_numbers()
    return n.n, n.e, (n.n.bit_length() + 7) // 8


ROLES = ("self", "manager", "peer", "report")  # the 360 roles: iterated for key sets, never extended
# The second manager of one person: an own role in the ballot's public metadata, so the two managers' answers are told
# apart, signed with the `manager` key (another metadata = another derived key, so neither can be turned into the other).
SECOND_MANAGER = "manager2"
MANAGER_ROLES = ("manager", SECOND_MANAGER)
BALLOT_ROLES = ROLES + ("pulse",)  # the roles with a signing key of their own; `pulse` = a pulse wave's one key
NAMED_ROLES = BALLOT_ROLES + (SECOND_MANAGER,)  # roles a ballot may name (membership checks only)
_NONCE_LEN = 32
_MAX_FIELD = 0xFFFF


def key_role(role: str) -> str:
    """The role whose signing key (and whose questions and wording) serve `role`."""
    return "manager" if role == SECOND_MANAGER else role


def ballot_info(cycle_id: str, reviewee_id: str, role: str) -> bytes:
    """B7: the public metadata = len2||cycle_id || len2||reviewee_id || len2||role (canonical, no nonce)."""
    if role not in NAMED_ROLES:
        raise BallotError("unknown role")
    out = b""
    for field in (cycle_id, reviewee_id, role):
        if not isinstance(field, str) or not field:
            raise BallotError("ids must be non-empty strings")
        raw = field.encode("utf-8")
        if len(raw) > _MAX_FIELD:
            raise BallotError("id too long")
        out += len(raw).to_bytes(2, "big") + raw
    return out


def ballot_message(
    cycle_id: str, reviewee_id: str, role: str, *, _nonce: bytes | None = None
) -> bytes:
    """B6: canonical message = `ballot_info` || 32-byte nonce.

    This is the `msg` given to `prepare` (the prepared message is prefix || this).
    """
    nonce = secrets.token_bytes(_NONCE_LEN) if _nonce is None else _nonce
    if len(nonce) != _NONCE_LEN:
        raise BallotError("nonce must be 32 bytes")
    return ballot_info(cycle_id, reviewee_id, role) + nonce


def parse_ballot_message(msg: bytes) -> tuple[str, str, str]:
    """B6: strict inverse of `ballot_message`; returns (cycle_id, reviewee_id, role)."""
    fields: list[str] = []
    pos = 0
    for _ in range(3):
        if pos + 2 > len(msg):
            raise BallotError("truncated ballot message")
        size = int.from_bytes(msg[pos : pos + 2], "big")
        pos += 2
        if size == 0 or pos + size > len(msg):
            raise BallotError("malformed ballot message")
        try:
            fields.append(msg[pos : pos + size].decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise BallotError("malformed ballot message") from exc
        pos += size
    if len(msg) - pos != _NONCE_LEN:
        raise BallotError("malformed ballot message (nonce or trailing bytes)")
    if fields[2] not in NAMED_ROLES:
        raise BallotError("unknown role in ballot message")
    return fields[0], fields[1], fields[2]


def check_target(msg: bytes, cycle_id: str, reviewee_id: str, role: str) -> None:
    """B6: refuse a ballot whose cycle, reviewee or role differs from the submission's."""
    if parse_ballot_message(msg) != (cycle_id, reviewee_id, role):
        raise BallotError("ballot is not for this cycle, reviewee and role")


def prepare(msg: bytes, *, _prefix: bytes | None = None) -> bytes:
    prefix = secrets.token_bytes(_PREFIX_LEN) if _prefix is None else _prefix
    return prefix + msg


def blind(
    pk: PublicKey,
    prepared_msg: bytes,
    info: bytes | None = None,
    *,
    _salt: bytes | None = None,
    _inv: int | None = None,
) -> BlindedBallot:
    # rules: B1, B7 (with `info`: the draft's Blind, blinding under the derived exponent)
    n, e, k_len = _nums(pk)
    if info is not None:
        e = _pb_exponent(n, info)
    salt = secrets.token_bytes(_SLEN) if _salt is None else _salt
    em = _emsa_pss_encode(_prime_msg(prepared_msg, info), n.bit_length() - 1, salt)
    m = int.from_bytes(em, "big")
    if m >= n or _gcd(m, n) != 1:
        raise BallotError("encoded message not invertible")
    inv = _inv
    while inv is None:
        r = secrets.randbelow(n - 2) + 2
        if _gcd(r, n) == 1:
            inv = pow(r, -1, n)
    r = pow(inv, -1, n)
    z = (m * pow(r, e, n)) % n
    return BlindedBallot(prepared_msg, z.to_bytes(k_len, "big"), inv, info)


def _gcd(a: int, b: int) -> int:
    while b:
        a, b = b, a % b
    return a


def blind_sign(sk: PrivateKey, blinded_msg: bytes, info: bytes | None = None) -> bytes:
    # rules: B1, B7 (with `info`: signs under the key derived for this metadata only)
    nums = sk.private_numbers()
    n, d = nums.public_numbers.n, nums.d
    k_len = (n.bit_length() + 7) // 8
    if len(blinded_msg) != k_len:
        raise BallotError("bad blinded message length")
    z = int.from_bytes(blinded_msg, "big")
    if z >= n:
        raise BallotError("blinded message out of range")
    if info is None:
        return pow(z, d, n).to_bytes(k_len, "big")
    e_prime = _pb_exponent(n, info)
    try:
        d_prime = pow(e_prime, -1, (nums.p - 1) * (nums.q - 1))
    except ValueError:
        raise BallotError("metadata exponent not invertible (not a safe-prime key)") from None
    s = pow(z, d_prime, n)
    if pow(s, e_prime, n) != z:
        raise BallotError("signing failure")
    return s.to_bytes(k_len, "big")


def finalize(pk: PublicKey, ballot: BlindedBallot, blind_sig: bytes) -> bytes:
    # rule: B1
    n, _e, k_len = _nums(pk)
    if len(blind_sig) != k_len:
        raise BallotError("bad blind signature length")
    z = int.from_bytes(blind_sig, "big")
    if z >= n:
        raise BallotError("blind signature out of range")
    sig = ((z * ballot.inv) % n).to_bytes(k_len, "big")
    if not verify(pk, ballot.message, sig, ballot.info):
        raise BallotError("invalid signature")
    return sig


def verify(pk: PublicKey, prepared_msg: bytes, sig: bytes, info: bytes | None = None) -> bool:
    # rules: B1, B4 (a signature under any other key fails here), B7 (another `info` is another key)
    n, e, k_len = _nums(pk)
    if info is not None:
        e = _pb_exponent(n, info)
    if len(sig) != k_len:
        return False
    s = int.from_bytes(sig, "big")
    if s >= n:
        return False
    em = pow(s, e, n).to_bytes(k_len, "big")
    em_bits = n.bit_length() - 1
    em_len = (em_bits + 7) // 8
    if any(em[: k_len - em_len]):  # B1: the byte dropped when bits % 8 == 1 must be zero
        return False
    return _emsa_pss_verify(_prime_msg(prepared_msg, info), em[k_len - em_len :], em_bits)


def fingerprint_hex(pk: PublicKey) -> str:
    der = pk.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    h = hashes.Hash(hashes.SHA256())
    h.update(der)
    return h.finalize().hex()


def fingerprint(pk: PublicKey) -> str:
    """S2 display format: first 16 hex chars of SHA-256(DER SPKI) as 4 groups of 4."""
    f = fingerprint_hex(pk)[:16]
    return " ".join(f[i : i + 4] for i in range(0, 16, 4))


def keyset_code(role_keys_der: dict[str, bytes], hpke_public: bytes) -> str:
    """F2: the code the launch announcement carries. Full SHA-256 (hex) over the SHA-256 digests of the four role keys
    (DER SPKI, in ROLES order) and the 32-byte HPKE public key. The browser compares it in full; 4 x 4 hex is display."""
    h = hashlib.sha256()
    for role in ROLES:
        h.update(hashlib.sha256(role_keys_der[role]).digest())
    h.update(hashlib.sha256(hpke_public).digest())
    return h.hexdigest()


PULSE_KEYSET_LABEL = b"pulse-keyset"


def pulse_keyset_code(sign_key_der: bytes, hpke_public: bytes) -> str:
    """F2 for a pulse wave (one `pulse` signing key, no 360 roles): full SHA-256 (hex) over the SHA-256 digests of the
    label `pulse-keyset`, the wave's signing key (DER SPKI) and the 32-byte HPKE public key. The label keeps a pulse code
    apart from a 360 code; `keyset_code` above is unchanged."""
    h = hashlib.sha256()
    for part in (PULSE_KEYSET_LABEL, sign_key_der, hpke_public):
        h.update(hashlib.sha256(part).digest())
    return h.hexdigest()


def ballot_token(prepared_msg: bytes) -> bytes:
    # rule: B3
    return hashlib.sha384(prepared_msg).digest()


def receipt_hash(token: bytes) -> bytes:
    # rule: T2. Public receipt of one counted ballot; the browser computes the same from its finalized message.
    return hashlib.sha256(protocol.prefix(1) + b"receipt/" + token).digest()


def try_spend(spent: set[bytes], token: bytes) -> bool:
    """Accept (True, token recorded) the first time, refuse (False) every repeat."""
    # rule: B3
    if token in spent:
        return False
    spent.add(token)
    return True
