"""Key confirmation proof of possession (veilback/core/holder_pop.py): wrong key, expiry, reuse for another holder or key."""
import hashlib

import pytest
from cryptography.hazmat.primitives import serialization as s
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from veilback.core import holder_pop


def _key():
    sk = X25519PrivateKey.generate()
    priv = sk.private_bytes(s.Encoding.Raw, s.PrivateFormat.Raw, s.NoEncryption())
    pub = sk.public_key().public_bytes(s.Encoding.Raw, s.PublicFormat.Raw)
    return priv, pub, hashlib.sha256(pub).hexdigest()


def test_the_real_key_opens_the_challenge_and_it_checks_out():
    priv, pub, fp = _key()
    token, sealed = holder_pop.issue("mk", "a@x.test", pub, fp, 1000)
    answer = holder_pop.open_sealed(priv, "A@x.test", fp, sealed)
    assert holder_pop.check("mk", "a@x.test", fp, token, answer, 1000 + holder_pop.TTL_SECONDS)


def test_a_wrong_key_or_wrong_context_cannot_open_the_challenge():
    priv, pub, fp = _key()
    _, sealed = holder_pop.issue("mk", "a@x.test", pub, fp, 1000)
    with pytest.raises(Exception):
        holder_pop.open_sealed(_key()[0], "a@x.test", fp, sealed)  # another key file
    with pytest.raises(Exception):
        holder_pop.open_sealed(priv, "b@x.test", fp, sealed)  # sealed for another holder id


def test_expired_wrong_reused_and_foreign_answers_are_refused():
    priv, pub, fp = _key()
    token, sealed = holder_pop.issue("mk", "a@x.test", pub, fp, 1000)
    answer = holder_pop.open_sealed(priv, "a@x.test", fp, sealed)
    assert not holder_pop.check("mk", "a@x.test", fp, token, answer, 1000 + holder_pop.TTL_SECONDS + 1)  # expired
    assert not holder_pop.check("mk", "a@x.test", fp, token, b"\0" * 32, 1001)  # wrong plaintext
    assert not holder_pop.check("mk", "b@x.test", fp, token, answer, 1001)  # another holder's session
    assert not holder_pop.check("mk", "a@x.test", "00" * 32, token, answer, 1001)  # another key
    assert not holder_pop.check("other", "a@x.test", fp, token, answer, 1001)  # another master key
    assert not holder_pop.check("mk", "a@x.test", fp, token[:-1], answer, 1001)  # malformed token
    token2, _ = holder_pop.issue("mk", "a@x.test", pub, fp, 1000)
    assert not holder_pop.check("mk", "a@x.test", fp, token2, answer, 1001)  # another challenge's answer
