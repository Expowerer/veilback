from itertools import combinations
from pathlib import Path

import pytest

from veilback.core import shamir
from veilback.core.shamir import PRIME, Share, ShamirError, reconstruct_secret, split_secret

SECRET = bytes([0x08]) + bytes(range(2, 32)) + bytes([0x41])  # canonical (clamped) X25519
OTHER = bytes([0x10]) + bytes(range(102, 132)) + bytes([0x7F])


# rules: S1, S2
def test_all_pairs_reconstruct_and_shares_carry_metadata():
    shares = split_secret(SECRET)
    assert [s.index for s in shares] == [1, 2, 3]
    assert len({s.split_id for s in shares}) == 1
    fp = shamir.public_key_fingerprint(SECRET)
    assert all(s.fingerprint == fp for s in shares)
    for pair in combinations(shares, 2):
        assert reconstruct_secret(list(pair)) == SECRET
        assert reconstruct_secret(list(reversed(pair))) == SECRET
    assert reconstruct_secret(shares) == SECRET


# rule: S1
def test_one_share_is_consistent_with_a_different_secret():
    a = 12345678901234567890
    share = split_secret(SECRET, _rand_below=lambda n: a)[0]
    # same y under OTHER needs slope a2 = y - s2 (index 1): constructive proof
    a2 = (share.y - int.from_bytes(OTHER, "big")) % PRIME
    twin = split_secret(OTHER, _rand_below=lambda n: a2)[0]
    assert twin.y == share.y and twin.index == share.index
    assert PRIME > 2**256


# rule: S2
def test_encoding_round_trip_and_display_form():
    for s in split_secret(SECRET):
        assert Share.decode(s.encode()) == s
    shown = shamir.display_fingerprint(shamir.public_key_fingerprint(SECRET))
    assert len(shown) == 19 and [len(g) for g in shown.split(" ")] == [4, 4, 4, 4]
    with pytest.raises(ShamirError):
        Share.decode("garbage")


# rule: S3
def test_refusals():
    a, b, c = split_secret(SECRET)
    other = split_secret(SECRET)
    with pytest.raises(ShamirError, match="at least 2"):
        reconstruct_secret([a])
    with pytest.raises(ShamirError, match="different splits"):
        reconstruct_secret([a, other[1]])
    with pytest.raises(ShamirError, match="duplicate"):
        reconstruct_secret([a, a])
    bad = Share(b.split_id, b.index, b.y, shamir.public_key_fingerprint(OTHER))
    with pytest.raises(ShamirError):
        reconstruct_secret([a, bad])
    # fingerprint consistently wrong across all shares: caught by the derived-key check
    wrong = [Share(s.split_id, s.index, s.y, bad.fingerprint) for s in (a, b)]
    with pytest.raises(ShamirError, match="fingerprint"):
        reconstruct_secret(wrong)


# rule: S3
def test_tampered_ignored_bits_refused_and_secret_must_be_canonical():
    a, b, _c = split_secret(SECRET)
    # the attack: lowering share 2's y by 64 flips bits 6-7 of the last byte, which X25519
    # ignores, so the fingerprint alone would still match
    tampered = Share(b.split_id, b.index, b.y - 64, b.fingerprint)
    with pytest.raises(ShamirError, match="canonical"):
        reconstruct_secret([a, tampered])
    with pytest.raises(ShamirError, match="canonical"):
        split_secret(bytes(range(1, 33)))
    fresh = shamir.new_secret()
    assert shamir.is_canonical_secret(fresh) and len(fresh) == 32
    assert reconstruct_secret(split_secret(fresh)[:2]) == fresh


# rule: S3
def test_reconstruct_validates_inputs_itself_and_decode_is_strict():
    a, b, _c = split_secret(SECRET)
    for bad in (
        Share(b.split_id, 1 + PRIME, b.y, b.fingerprint),
        Share(b.split_id, 0, b.y, b.fingerprint),
        Share(b.split_id, 4, b.y, b.fingerprint),
        Share(b.split_id, 2, PRIME, b.fingerprint),
        Share(b.split_id, 2, -1, b.fingerprint),
        Share(b.split_id, True, b.y, b.fingerprint),
    ):
        with pytest.raises(ShamirError, match="out of range"):
            reconstruct_secret([a, bad])
    good = a.encode()
    for text in (good.replace(":1:", ":+1:"), good.replace(":1:", ":0_1:"), good.replace(":1:", ":١:")):
        with pytest.raises(ShamirError):
            Share.decode(text)
    with pytest.raises(ShamirError):
        Share.decode(f"fps1:{a.split_id}:1:0x{a.y:x}:{a.fingerprint}")


# rule: S4
def test_no_random_module_in_source():
    src = Path(shamir.__file__).read_text(encoding="utf-8")
    assert "import random" not in src and "from random" not in src
    assert "secrets" in src
