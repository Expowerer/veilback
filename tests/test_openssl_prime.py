"""Safe primes from OpenSSL: checked like our own, never trusted blindly, with the Python search behind them."""
import pytest

from veilback.core import blind_ballot as bb
from veilback.core import openssl_prime
from veilback.web import repo_web


def test_openssl_is_found_and_gives_different_safe_primes_of_the_exact_size():
    primes = [openssl_prime.safe_prime(512) for _ in range(4)]
    assert None not in primes and len(set(primes)) == 4
    assert all(bb._is_safe_prime(p, 512) for p in primes)


@pytest.mark.parametrize("bad", [None, 0, 15, (1 << 256) - 1, 3 << 254, (1 << 255) + 95])
def test_a_missing_or_wrong_answer_of_openssl_falls_back_to_the_python_search(monkeypatch, bad):
    monkeypatch.setattr(openssl_prime, "safe_prime", lambda bits: bad)
    p = bb._safe_prime(256)
    assert p != bad and bb._is_safe_prime(p, 256)


def test_a_prime_whose_half_is_not_prime_is_refused():
    p = next(n for n in range((0b11 << 62) + 3, 1 << 64, 4) if bb._probable_prime(n, 24) and not bb._probable_prime(n // 2, 24))
    assert not bb._is_safe_prime(p, 64)


def test_no_library_means_none(monkeypatch):
    monkeypatch.setattr(openssl_prime, "_lib", lambda: None)
    assert openssl_prime.safe_prime(256) is None


def test_four_role_keys_made_at_once_are_different_and_each_signs():
    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives import serialization

    from veilback.core import role_keys
    master = Fernet.generate_key().decode()
    keys = repo_web.generate_role_keys(master, 2048)
    assert tuple(keys) == role_keys.ROLES and len({k["sign_fingerprint"] for k in keys.values()}) == 4
    for k in keys.values():
        pk = serialization.load_der_public_key(k["sign_public_key"])
        b = bb.blind(pk, b"msg", info=b"info")
        sig = bb.finalize(pk, b, role_keys.sign_blinded(k["sign_private_key_enc"], master, b.blinded_msg, b"info"))
        assert bb.verify(pk, b.message, sig, info=b"info") and not bb.verify(pk, b.message, sig, info=b"other")
        assert pk.key_size == 2048
