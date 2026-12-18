"""Surveys blind ballots (RULES section B): RFC 9474 plain, and B7 partially blind (draft-irtf-cfrg-partially-
blind-rsa-02)."""

import base64
import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from veilback.core import blind_ballot as bb

VEC = json.loads(
    (Path(__file__).parent / "fixtures" / "surveys_rfc9474_vectors.json").read_text()
)
# draft-irtf-cfrg-partially-blind-rsa-02 Appendix B, RSAPBSSA-SHA384-PSS-Deterministic, 2048-bit key (p, q are
# safe primes, so the key doubles as the fixed safe-prime test key of the surveys tests)
SAFE_P = int((
    "dcd90af1be463632c0d5ea555256a20605af3db667475e190e3af12a34a3324c46a3094062c59fb4"
    "b249e0ee6afba8bee14e0276d126c99f4784b23009bf6168ff628ac1486e5ae8e23ce4d362889de4"
    "df63109cbd90ef93db5ae64372bfe1c55f832766f21e94ea3322eb2182f10a891546536ba907ad74"
    "b8d72469bea396f3"
), 16)
SAFE_Q = int((
    "f8ba5c89bd068f57234a3cf54a1c89d5b4cd0194f2633ca7c60b91a795a56fa8c8686c0e37b1c449"
    "8b851e3420d08bea29f71d195cfbd3671c6ddc49cf4c1db5b478231ea9d91377ffa98fe95685fca2"
    "0ba4623212b2f2def4da5b281ed0100b651f6db32112e4017d831c0da668768afa7141d45bbc279f"
    "1e0f8735d74395b3"
), 16)
PB_VECTORS = [
    {
        "msg": "68656c6c6f20776f726c64",
        "info": "6d65746164617461",
        "eprime": (
            "30581b1adab07ac00a5057e2986f37caaa68ae963ffbc4d36c16ea5f3689d6f00db79a5bee56053a"
            "dc53c8d0414d4b754b58c7cc4abef99d4f0d0b2e29cbddf746c7d0f4ae2690d82a2757b088820c0d"
            "086a40d180b2524687060d768ad5e431732102f4bc3572d97e01dcd6301368f255faae4606399f91"
            "fa913a6d699d6ef1"
        ),
        "r": (
            "d55491221c9a9ce5687b84669880abbc4db57c8f82864a450a5bf7c3f0902884fa418c74bf663f3b"
            "fcff74a4792356f3ce052f128b084f8b028cf43253327514f4b38430c69f19f155634429803badd1"
            "f6849d8603882eb9b648b697cb2f2c4069b504562e19bb9f1cf99da47c198c2ae04f4bd3add78025"
            "e80f146edce48dc3e9dc0ba3ee14bc97489050e26dc8935f3ecfcaea07c9c1a3d8e41be1e49dc8aa"
            "171ac4cec9d1cddd8066b13767901dcb339e2cce40d11f5cff6c870012bca49109ce6e81e165d383"
            "1531cbf8503f3cfde68340789979cba96602e70613a13869aff57f2170e31ebe85564e3f026d8cd1"
            "835e59144fb8c008391c55d2fb1a5488"
        ),
        "salt": (
            "648ea74482fbab69876817ee3c2055a6921a458648c802c09a23f8825b259724e41c960ef29febe1"
            "6a04e120c8b1cc1a"
        ),
        "blind_msg": (
            "cfd613e27b8eb15ee0b1df0e1bdda7809a61a29e9b6e9f3ec7c345353437638e85593a7309467e36"
            "396b0515686fe87330b312b6f89df26dc1cc88dd222186ca0bfd4ffa0fd16a9749175f3255425eb2"
            "99e1807b76235befa57b28f50db02f5df76cf2f8bcb55c3e2d39d8c4b9a0439e71c5362f35f3db76"
            "8a5865b864fdf979bc48d4a29ae9e7c2ea259dc557503e2938b9c3080974bd86ad8b0daaf1d103c3"
            "1549dcf767798079f88833b579424ed5b3d700162136459dc29733256f18ceb74ccf0bc542db8829"
            "ca5e0346ad3fe36654715a3686ceb69f73540efd20530a59062c13880827607c68d00993b47ad6ba"
            "017b95dfc52e567c4bf65135072b12a4"
        ),
        "blind_sig": (
            "ca7d4fd21085de92b514fbe423c5745680cace6ddfa864a9bd97d29f3454d5d475c6c1c7d45f5da2"
            "b7b6c3b3bc68978bb83929317da25f491fee86ef7e051e7195f3558679b18d6cd3788ac989a39604"
            "29ad0b7086945e8c4d38a1b3b52a3903381d9b1bf9f3d48f75d9bb7a808d37c7ecebfd2fea5e89df"
            "59d4014a1a149d5faecfe287a3e9557ef153299d49a4918a6dbdef3e086eeb264c0c3621bcd73367"
            "195ae9b14e67597eaa9e3796616e30e264dc8c86897ae8a6336ed2cd93416c589a058211688cf35e"
            "dbd22d16e31c28ff4a5c20f1627d09a71c71af372edc18d2d7a6e39df9365fe58a34605fa1d9dc53"
            "efd5a262de849fb083429e20586e210e"
        ),
        "sig": (
            "cdc6243cd9092a8db6175b346912f3cc55e0cf3e842b4582802358dddf6f61decc37b7a9ded0a108"
            "e0c857c12a8541985a6efad3d17f7f6cce3b5ee20016e5c36c7d552c8e8ff6b5f3f7b4ed60d62eae"
            "c7fc11e4077d7e67fc6618ee092e2005964b8cf394e3e409f331dca20683f5a631b91cae0e5e2aa8"
            "9eeef4504d24b45127abdb3a79f9c71d2f95e4d16c9db0e7571a7f524d2f64438dfb32001c00965f"
            "f7a7429ce7d26136a36ebe14644559d3cefc477859dcd6908053907b325a34aaf654b376fade40df"
            "4016ecb3f5e1c89fe3ec500a04dfe5c8a56cad5b086047d2f963ca73848e74cf24bb8bf1720cc9de"
            "4c78c64449e8af3e7cddb0dab1821998"
        ),
    },
    {
        "msg": "",
        "info": "",
        "eprime": (
            "2ed579fcdf2d328ebc686c52ccaec247018832acd530a2ac72c0ec2b92db5d6bd578e91b6341c102"
            "1142b45b9e6e5bf031f3dd62226ec4a0f9ef99e45dd9ccd60aa60a0c59aac271a8caf9ee68a9d9ff"
            "281367dae09d588d3c7bca7f18de48b6981bbc729c4925c65e4b2a7f054facbb7e5fc6e4c6c10110"
            "c62ef0b94eec397b"
        ),
        "r": (
            "35deeb769ae3dce60033cbaeceeec511cd980307f53810c1b33934eeeec194283834419fb1908812"
            "13cfc0d91ff6307862ce143586ad9580057e3af6bb4a405075ed9abf1f3b5a5cfb0c7fc59b952401"
            "cb28c04f9f85a9a3708fd51c74afa1a1028a821beb2f8165678657f0d2effb7a1add5421216f3c50"
            "253a6f8d0d8ed492f947d58b42527a2249b08e5ab05c25362ad8112bdea931544711b2a3d30e61e2"
            "c8a130ea7f90fe915b5c3adaa24a6c300c23d8f670d330b592a7c05f7588324688ae10e06290ab16"
            "0096ce132a5ed220d2fbe6b4722cc30e05316b30f500b2ac15038555289ea405025740a1d2a3098d"
            "34d094b566d0b973e661d855fb90be3c"
        ),
        "salt": (
            "df4fbdf415184c20fad0418f27c35974db8c321e84c54b21e1e2619dbfa0ad70db62c01783ffe796"
            "e8474596d7eb3fd8"
        ),
        "blind_msg": (
            "ba562cba0e69070dc50384456391defa410d36fa853fd235902ff5d015d688a44def6b6a7e71a69b"
            "ff8ee510f5a9aa44e9afddd3e766f2423b3fc783fd1a9ab618586110987c1b3ddce62d25cae500aa"
            "92a6b886cb609829d06e67fbf28fbbf3ee7d5cc125481dd002b908097732e0df06f288cc6eb54565"
            "f8153d480085b56ab6cb5801b482d12f50558eb3cb0eb7a4ff8fcc54d4d7fcc2f8913a401ae1d130"
            "3ead7964f2746e4804e2848bba87f53cf1412afedc82d9c383dd095e0eb6f90cc74bc4bb5ea7529d"
            "ed9cde2d489575d549b884379abe6d7b71969e6a9c09f1963d2719eefccd5f2a407845961ccc1fa5"
            "80a93c72902b2499d96f89e6c53fc888"
        ),
        "blind_sig": (
            "280c5934022fd17f7f810d4f7adf1d29ced47d098834411d672163cc793bcaad239d07c4c45048a6"
            "82995950ce84703064cd8c16d6f2579f7a65b66c274faccc6c73c9d299dcf35c96338c9b81af2f93"
            "554a78528551e04be931c8502ee6a21ef65d1fa3cd049a993e261f85c841b75857d6bf02dd4532e1"
            "4702f8f5e1261f7543535cdf9379243b5b8ca5cd69d2576276a6c25b78ab7c69d2b0c568eb57cf17"
            "31983016dece5b59e75301ca1a148154f2592c8406fee83a434f7b3192649c5be06000866ff40bf0"
            "9b558c7af4bbb9a79d5d13151e7b6e602e30c4ab70bbbce9c098c386e51b98aefab67b8efc03f048"
            "210a785fd538ee6b75ecd484c1340d91"
        ),
        "sig": (
            "b7d45ec4db11f9b74a6b33806e486f7ee5f87c4fa7c57d08caf0ca6d3ba55e66bf0769c84b9187b9"
            "a86e49ba0cb58348f01156ac5bc2e9570fe0a8c33d0ad049a965aeb2a8d8a3cbb30f89a3da6732a9"
            "bb3d9415141be4e9052f49d422301a9cfce49947db7d52a1c620b7106ae43afbcb7cb29b9c215e0c"
            "2b4cf8d62db67224dd3de9f448f7b6607977c608595d29380b591a2bff2dff57ea2c77e9cdf69c18"
            "21ff183a7626d45bbe1197767ac577715473d18571790b1cf59ee35e64362c826246ae83923d7491"
            "17b7ec1b4478ee15f990dc200745a45f175d23c8a13d2dbe58b1f9d10db71917708b19eeeab230fe"
            "6026c249342216ee785d9422c3a8dc89"
        ),
    },
]


def safe_jwk(p: int = SAFE_P, q: int = SAFE_Q) -> dict:
    """The fixed safe-prime test key as a JWK, for the node side of the browser tests."""
    d = pow(65537, -1, (p - 1) * (q - 1))
    b = lambda x: base64.urlsafe_b64encode(x.to_bytes((x.bit_length() + 7) // 8, "big")).rstrip(b"=").decode()  # noqa: E731
    return {"kty": "RSA", "alg": "PS384", "n": b(p * q), "e": "AQAB", "d": b(d), "p": b(p), "q": b(q),
            "dp": b(d % (p - 1)), "dq": b(d % (q - 1)), "qi": b(pow(q, -1, p))}


def _vector_key() -> rsa.RSAPrivateKey:
    p, q, d, e, n = (int(VEC[k], 16) for k in ("p", "q", "d", "e", "n"))
    pub = rsa.RSAPublicNumbers(e, n)
    return rsa.RSAPrivateNumbers(
        p, q, d, rsa.rsa_crt_dmp1(d, p), rsa.rsa_crt_dmq1(d, q), rsa.rsa_crt_iqmp(p, q), pub
    ).private_key()


@pytest.fixture(scope="module")
def key():
    return _vector_key()


@pytest.fixture(scope="module")
def key2048():
    return bb.private_from_primes(SAFE_P, SAFE_Q)


# rule: B1
def test_rfc9474_vector_exact(key):
    pk = key.public_key()
    prepared = bb.prepare(bytes.fromhex(VEC["msg"]), _prefix=bytes.fromhex(VEC["msg_prefix"]))
    assert prepared == bytes.fromhex(VEC["prepared_msg"])
    ballot = bb.blind(pk, prepared, _salt=bytes.fromhex(VEC["salt"]), _inv=int(VEC["inv"], 16))
    assert ballot.blinded_msg == bytes.fromhex(VEC["blinded_msg"])
    blind_sig = bb.blind_sign(key, ballot.blinded_msg)
    assert blind_sig == bytes.fromhex(VEC["blind_sig"])
    sig = bb.finalize(pk, ballot, blind_sig)
    assert sig == bytes.fromhex(VEC["sig"])
    assert bb.verify(pk, prepared, sig)


# rule: B1
def test_roundtrip_random_and_tamper(key2048):
    pk = key2048.public_key()
    prepared = bb.prepare(b"ballot-payload")
    ballot = bb.blind(pk, prepared)
    sig = bb.finalize(pk, ballot, bb.blind_sign(key2048, ballot.blinded_msg))
    assert bb.verify(pk, prepared, sig)
    assert not bb.verify(pk, prepared + b"x", sig)
    assert not bb.verify(pk, prepared, sig[:-1] + bytes([sig[-1] ^ 1]))
    with pytest.raises(bb.BallotError):
        bb.finalize(pk, ballot, bytes(len(sig)))


# rule: B4
def test_fingerprint_format_and_foreign_key_refused(key, key2048):
    fp = bb.fingerprint(key.public_key())
    groups = fp.split(" ")
    assert len(groups) == 4 and all(len(g) == 4 for g in groups)
    assert "".join(groups) == bb.fingerprint_hex(key.public_key())[:16]
    assert bb.fingerprint(key2048.public_key()) != fp

    prepared = bb.prepare(b"x")
    ballot = bb.blind(key.public_key(), prepared)
    sig = bb.finalize(key.public_key(), ballot, bb.blind_sign(key, ballot.blinded_msg))
    assert bb.verify(key.public_key(), prepared, sig)
    assert not bb.verify(key2048.public_key(), prepared, sig)


# rule: B2
def test_issuance_and_submission_share_no_value(key2048):
    pk = key2048.public_key()
    prepared = bb.prepare(b"role=peer;reviewee=7;answers=...")
    ballot = bb.blind(pk, prepared)
    blind_sig = bb.blind_sign(key2048, ballot.blinded_msg)
    sig = bb.finalize(pk, ballot, blind_sig)
    issuance = {ballot.blinded_msg, blind_sig}
    submission = {prepared, sig, bb.ballot_token(prepared)}
    assert not issuance & submission
    # no long common substring either (the blinded values are not a re-encoding)
    for i in issuance:
        for s in submission:
            assert not any(i[j : j + 16] in s for j in range(0, len(i) - 16, 8))


# rule: B6
def test_ballot_bound_to_target_and_strict_parsing():
    msg = bb.ballot_message("c1", "reviewee-A", "peer")
    assert bb.parse_ballot_message(msg) == ("c1", "reviewee-A", "peer")
    bb.check_target(msg, "c1", "reviewee-A", "peer")
    assert msg != bb.ballot_message("c1", "reviewee-A", "peer")  # fresh nonce each time
    for other in (("c1", "reviewee-B", "peer"), ("c2", "reviewee-A", "peer"), ("c1", "reviewee-A", "report")):
        with pytest.raises(bb.BallotError):
            bb.check_target(msg, *other)
    for bad in (msg[:-1], msg + b"\x00", msg[:5], b"", b"\x00\x00" + msg[2:]):
        with pytest.raises(bb.BallotError):
            bb.parse_ballot_message(bad)
    with pytest.raises(bb.BallotError):
        bb.ballot_message("c1", "r", "boss")
    with pytest.raises(bb.BallotError):
        bb.ballot_message("c1", "r", "peer", _nonce=b"short")
    forged_role = bb.ballot_message("c1", "r", "peer")[:-32]
    forged_role = forged_role.replace(b"\x00\x04peer", b"\x00\x04boss") + bytes(32)
    with pytest.raises(bb.BallotError):
        bb.parse_ballot_message(forged_role)


# rule: B6
def test_signed_ballot_for_a_refused_when_submitted_against_b(key2048):
    pk = key2048.public_key()
    prepared = bb.prepare(bb.ballot_message("c1", "A", "peer"))
    ballot = bb.blind(pk, prepared)
    sig = bb.finalize(pk, ballot, bb.blind_sign(key2048, ballot.blinded_msg))
    assert bb.verify(pk, prepared, sig)
    bb.check_target(prepared[bb._PREFIX_LEN :], "c1", "A", "peer")
    with pytest.raises(bb.BallotError):
        bb.check_target(prepared[bb._PREFIX_LEN :], "c1", "B", "peer")


# rule: B1
def test_modulus_not_multiple_of_8_bits_roundtrips():
    sk = rsa.generate_private_key(public_exponent=65537, key_size=2049)  # nosemgrep: python.cryptography.security.insufficient-rsa-key-size.insufficient-rsa-key-size -- 2049 is >=2048, a deliberate non-byte-aligned test key; bit length % 8 == 1: verify drops (and now checks) the top byte
    pk = sk.public_key()
    prepared = bb.prepare(b"m")
    ballot = bb.blind(pk, prepared)
    sig = bb.finalize(pk, ballot, bb.blind_sign(sk, ballot.blinded_msg))
    assert bb.verify(pk, prepared, sig)


# rule: B7
@pytest.mark.parametrize("v", PB_VECTORS)
def test_partially_blind_draft_vector_exact(v):
    h, n = bytes.fromhex, SAFE_P * SAFE_Q
    sk = bb.private_from_primes(SAFE_P, SAFE_Q)
    info, msg = h(v["info"]), h(v["msg"])
    assert bb._pb_exponent(n, info) == int(v["eprime"], 16)
    ballot = bb.blind(sk.public_key(), msg, info, _salt=h(v["salt"]), _inv=pow(int(v["r"], 16), -1, n))
    assert ballot.blinded_msg == h(v["blind_msg"])
    blind_sig = bb.blind_sign(sk, ballot.blinded_msg, info)
    assert blind_sig == h(v["blind_sig"])
    sig = bb.finalize(sk.public_key(), ballot, blind_sig)
    assert sig == h(v["sig"]) and bb.verify(sk.public_key(), msg, sig, info)


# rule: B7
def test_a_ballot_cannot_be_aimed_at_another_reviewee(key2048):
    pk = key2048.public_key()
    info_a, info_b = bb.ballot_info("c1", "A", "peer"), bb.ballot_info("c1", "B", "peer")
    msg_a = bb.ballot_message("c1", "A", "peer")
    assert msg_a.startswith(info_a) and len(msg_a) == len(info_a) + 32
    prepared = bb.prepare(msg_a)
    ballot = bb.blind(pk, prepared, info_a)
    sig = bb.finalize(pk, ballot, bb.blind_sign(key2048, ballot.blinded_msg, info_a))
    assert bb.verify(pk, prepared, sig, info_a)
    assert not bb.verify(pk, prepared, sig, info_b)  # the relay derives B's key: refused
    assert not bb.verify(pk, prepared, sig)  # and the plain key
    # the attack: a message built for B, signed by the signer under A's key (the only one it uses for this row)
    aimed = bb.blind(pk, bb.prepare(bb.ballot_message("c1", "B", "peer")), info_b)
    with pytest.raises(bb.BallotError):
        bb.finalize(pk, aimed, bb.blind_sign(key2048, aimed.blinded_msg, info_a))


# rule: B7
def test_generated_cycle_key_is_a_safe_prime_key_and_signs_for_any_metadata():
    sk = bb.generate_keypair(1024)
    nums = sk.private_numbers()
    for prime in (nums.p, nums.q):
        assert bb._probable_prime(prime, 8) and bb._probable_prime((prime - 1) // 2, 8)
    for i in range(6):
        info = bb.ballot_info("c1", f"r{i}@x.test", "peer")
        ballot = bb.blind(sk.public_key(), bb.prepare(b"m"), info)
        sig = bb.finalize(sk.public_key(), ballot, bb.blind_sign(sk, ballot.blinded_msg, info))
        assert bb.verify(sk.public_key(), ballot.message, sig, info)


# rules: B3
def test_spent_set_refuses_second_submit_with_or_without_same_signature():
    spent: set[bytes] = set()
    token = bb.ballot_token(b"prefix-and-msg")
    assert bb.try_spend(spent, token) is True
    assert bb.try_spend(spent, token) is False  # same message, signature irrelevant
    assert bb.try_spend(spent, bb.ballot_token(b"other")) is True
