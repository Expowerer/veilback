"""HPKE answer encryption (rules H1-H4)."""

from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from veilback.core import protocol
from veilback.core.hpke import (
    HpkeError,
    decrypt_answer,
    encrypt_answer,
    info_for,
)

V = json.loads(
    (Path(__file__).parent / "fixtures" / "surveys_rfc9180_vectors.json").read_text()
)
SUITE_ID = b"KEM" + (32).to_bytes(2, "big")
HPKE_SUITE = b"HPKE" + (32).to_bytes(2, "big") + (1).to_bytes(2, "big") + (1).to_bytes(2, "big")


def _kp():
    sk = X25519PrivateKey.generate()
    raw_sk = sk.private_bytes_raw()
    raw_pk = sk.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return raw_sk, raw_pk


# --- minimal independent RFC 9180 reference (base mode) used to check the vector ---
def _hkdf_extract(salt, ikm):
    return hmac.new(salt or b"\0" * 32, ikm, hashlib.sha256).digest()


def _hkdf_expand(prk, info, length):
    out, t, i = b"", b"", 1
    while len(out) < length:
        t = hmac.new(prk, t + info + bytes([i]), hashlib.sha256).digest()
        out += t
        i += 1
    return out[:length]


def _lx(suite, label, ikm):
    return b"HPKE-v1" + suite + label + ikm


def _key_schedule(dh, enc, pk_r, info):
    kem_suite = SUITE_ID
    secret_kem = _hkdf_extract(b"", b"HPKE-v1" + kem_suite + b"eae_prk" + dh)
    shared = _hkdf_expand(
        secret_kem,
        (32).to_bytes(2, "big") + b"HPKE-v1" + kem_suite + b"shared_secret" + enc + pk_r,
        32,
    )
    psk_id_hash = _hkdf_extract(b"", _lx(HPKE_SUITE, b"psk_id_hash", b""))
    info_hash = _hkdf_extract(b"", _lx(HPKE_SUITE, b"info_hash", info))
    ksc = b"\x00" + psk_id_hash + info_hash
    secret = _hkdf_extract(shared, _lx(HPKE_SUITE, b"secret", b""))
    key = _hkdf_expand(secret, (16).to_bytes(2, "big") + _lx(HPKE_SUITE, b"key", ksc), 16)
    nonce = _hkdf_expand(secret, (12).to_bytes(2, "big") + _lx(HPKE_SUITE, b"base_nonce", ksc), 12)
    return key, nonce


def _ref_open(sk_r, enc, info, aad, ct):
    sk = X25519PrivateKey.from_private_bytes(sk_r)
    dh = sk.exchange(X25519PublicKey.from_public_bytes(enc))
    pk_r = sk.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    key, nonce = _key_schedule(dh, enc, pk_r, info)
    return AESGCM(key).decrypt(nonce, ct, aad)


def _ref_seal(sk_e, pk_r, info, aad, pt):
    sk = X25519PrivateKey.from_private_bytes(sk_e)
    enc = sk.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    dh = sk.exchange(X25519PublicKey.from_public_bytes(pk_r))
    key, nonce = _key_schedule(dh, enc, pk_r, info)
    return enc + AESGCM(key).encrypt(nonce, pt, aad)


# rule: H3
def test_rfc9180_a1_vector_decrypts_exactly():
    # The library's one-shot API has no aad parameter, so the vector (aad="Count-0")
    # is proven through an independent RFC key schedule written above; it must give
    # the vector's key/nonce path and decrypt ct to pt.
    e = V["encryptions"][0]
    pt = _ref_open(
        bytes.fromhex(V["skRm"]), bytes.fromhex(V["enc"]), bytes.fromhex(V["info"]),
        bytes.fromhex(e["aad"]), bytes.fromhex(e["ct"]),
    )
    assert pt == bytes.fromhex(e["pt"])


# rule: H3
def test_library_interoperates_with_rfc_key_schedule_using_vector_keys():
    # Same vector keys/info, empty aad (the only case the library can express):
    # reference seals with the vector's ephemeral key, library must open it.
    info = bytes.fromhex(V["info"])
    sealed = _ref_seal(
        bytes.fromhex(V["skEm"]), bytes.fromhex(V["pkRm"]), info, b"", b"hello"
    )
    assert sealed[:32] == bytes.fromhex(V["enc"])
    from veilback.core import hpke as mod

    priv = X25519PrivateKey.from_private_bytes(bytes.fromhex(V["skRm"]))
    assert mod._SUITE.decrypt(sealed, priv, info=info) == b"hello"


def test_roundtrip():
    sk, pk = _kp()
    env = encrypt_answer(pk, "c1", b"answer")
    assert decrypt_answer(sk, "c1", env) == b"answer"


# rule: H2
def test_info_is_prefix_plus_cycle_and_other_cycle_fails(monkeypatch):
    monkeypatch.setattr(protocol, "namespace", lambda: "veilback")
    assert info_for("c-é") == b"veilback/v1/c-\xc3\xa9"
    sk, pk = _kp()
    env = encrypt_answer(pk, "c1", b"x")
    with pytest.raises(HpkeError):
        decrypt_answer(sk, "c2", env)


# rule: H1
def test_other_suite_byte_is_refused():
    sk, pk = _kp()
    env = encrypt_answer(pk, "c1", b"x")
    assert env[0] == 1
    for bad in (b"\x00", b"\x02", b"\xff"):
        with pytest.raises(HpkeError):
            decrypt_answer(sk, "c1", bad + env[1:])
    with pytest.raises(HpkeError):
        decrypt_answer(sk, "c1", b"")


# rule: H4
def test_wrong_key_and_tamper_give_identical_error():
    sk, pk = _kp()
    other_sk, _ = _kp()
    env = encrypt_answer(pk, "c1", b"secret")
    tampered = env[:-1] + bytes([env[-1] ^ 1])
    errs = []
    for key, e in ((other_sk, env), (sk, tampered), (sk, env[:10]), (b"short", env)):
        with pytest.raises(HpkeError) as ei:
            decrypt_answer(key, "c1", e)
        errs.append((type(ei.value), str(ei.value), ei.value.__cause__))
    assert len(set(errs)) == 1
    assert errs[0][2] is None
