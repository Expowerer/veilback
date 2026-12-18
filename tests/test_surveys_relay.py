"""Relay unit tests (RULES G1-G4 with B3/B4/B6/B7/H1): fake store and writer, real blind-signature crypto."""
import base64
import json
import time
import uuid

import pytest
from cryptography.hazmat.primitives import serialization
from starlette.testclient import TestClient

from veilback.web import relay
from veilback.web.relay_batch import Batcher, shuffled
from veilback.core.answer_schema import target_commit
from veilback.core import blind_ballot as bb
from veilback.core.hpke import encrypt_answer
from test_surveys_ballot import SAFE_P, SAFE_Q
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

CYCLE = str(uuid.uuid4())
SK = bb.private_from_primes(SAFE_P, SAFE_Q)  # safe-prime keys (B7); signing needs no random key generation here
OTHER_PRIMES = (  # another 2048-bit safe-prime key (B4: a signature under any other key is refused)
    int((
    "e091c6804f5648ee28abb8d382ec51ad1a7e94dee308273453dc1a2c74c2376ae6fed1500993db7c"
    "a869d57715e128fd902e6c0efdc5bf0fff167a0e3bd928a9d170b134b6c5c188f17ae8310746f9b9"
    "1c7f1e4d50e6eb9126c4bf030ef7586f01e717de7e86e64e425f460868a94dd4ce0481f98434823a"
    "13df22ca40f237ff"
), 16),
    int((
    "e3a3689df73fa2ccdcf73a8be06716f1e4add82b61621593bb34f60e3300163dbee4993ee31c58d8"
    "54eb40f64a65c63bf0f9e07ef0eee50a52a285c4ca226e066ea27b0c694b3af5c77b25aad342166f"
    "f60e66b718748ec3be2abd53051419261233ee88288433abcd114226b3f20a326bb9aaa2eaa39f94"
    "96724c47270e121f"
), 16),
)
OTHER_SK = bb.private_from_primes(*OTHER_PRIMES)
HPKE_PUB = X25519PrivateKey.generate().public_key().public_bytes_raw()


def _der(sk):
    return sk.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


class FakeStore:
    def __init__(self, key=SK, launched=True):
        self.key, self.launched = key, launched
        self.unflushed, self.starts, self.clean = [], 0, 0

    def unflushed_closed(self):
        return list(self.unflushed)

    def record_start(self):
        self.starts += 1
        return 0

    def record_clean_shutdown(self):
        self.clean += 1

    def sign_key(self, cycle_id, role):
        return _der(self.key) if self.launched and cycle_id == CYCLE else None

    def cycle_launched(self, cycle_id):
        return self.launched and cycle_id == CYCLE


SALT = b"" * 32


def _body(reviewee="bob@x", role="peer", *, sk=SK, cycle=CYCLE, msg_for=None, info_for=None, envelope=None,
          nonce=None, salt=SALT):
    """`msg_for`: the target written into the ballot message; `info_for`: the target the signer signed for
    (default: the same as the message, i.e. an honest ballot for that target)."""
    msg = bb.prepare(bb.ballot_message(*(msg_for or (cycle, reviewee, role)), _nonce=nonce))
    info = bb.ballot_info(*(info_for or msg_for or (cycle, reviewee, role)))
    ballot = bb.blind(sk.public_key(), msg, info)
    sig = bb.finalize(sk.public_key(), ballot, bb.blind_sign(sk, ballot.blinded_msg, info))
    ct = envelope if envelope is not None else encrypt_answer(HPKE_PUB, cycle, b'{"a":1}')
    enc = lambda b: base64.b64encode(b).decode()
    return {"cycle_id": cycle, "reviewee": reviewee, "role": role, "salt": enc(salt), "message": enc(msg),
            "signature": enc(sig), "ciphertext": enc(ct)}


@pytest.fixture
def written():
    return []


@pytest.fixture
def make(written):
    def _make(store=None, size=3):
        batcher = Batcher(lambda items: written.append(items) or len(items), size=size)
        return TestClient(relay.create_app(store or FakeStore(), batcher)), batcher
    return _make


def _post(client, body, **kw):
    return client.post("/b/submit", content=json.dumps(body), **kw)


def test_g1_only_post_b_submit(make):
    # rule: G1
    client, _ = make()
    routes = [(r.path, sorted(r.methods)) for r in client.app.routes]
    assert routes == [("/b/submit", ["POST"]), ("/healthz", ["GET", "HEAD"])]  # healthz: fixed text, SURVDEPLOY2
    assert client.get("/b/submit").status_code == 405
    assert client.post("/anything").status_code == 404
    assert client.get("/").status_code == 404


def test_g1_never_sets_cookie_and_ignores_received(make):
    # rule: G1
    client, _ = make()
    ok = _post(client, _body(), headers={"Cookie": "session=abc"})
    bad = _post(client, {"x": 1}, headers={"Cookie": "session=abc"})
    assert ok.status_code == 200 and bad.status_code == 400
    assert "set-cookie" not in ok.headers and "set-cookie" not in bad.headers


def test_g1_error_log_has_no_body(make, caplog):
    # rule: G1
    class Boom(FakeStore):
        def sign_key(self, *a):
            raise RuntimeError("secret-detail alice@x")

    client, _ = make(Boom())
    with caplog.at_level("DEBUG"):
        r = _post(client, _body())
    assert r.status_code == 503
    text = caplog.text
    assert "RuntimeError" in text and "secret-detail" not in text and "alice" not in text and "bob@x" not in text


def test_g2_valid_ballot_is_stored_after_checks(make):
    # rule: G2
    client, batcher = make()
    r = _post(client, _body())
    assert (r.status_code, r.json()) == (200, {"status": "stored"})
    assert len(batcher._items) == 1
    stored = batcher._items[0]  # the stored shape names no target, only the commitment
    assert stored.target_commit == target_commit(CYCLE, "bob@x", "peer", SALT)
    assert not hasattr(stored, "reviewee") and not hasattr(stored, "role")


def test_g2_size_limit(make):
    # rule: G2
    client, batcher = make()
    big = _body()
    big["pad"] = "x" * (relay.MAX_BODY + 1)
    assert _post(client, big).json() == {"status": "not_accepted"}
    assert _post(client, _body(), headers={"Content-Length": "999999"}).status_code == 400
    assert not batcher._items


@pytest.mark.parametrize("case", [
    "not_launched", "bad_json", "extra_field", "bad_cycle", "bad_role", "bad_b64", "short_salt",
    "wrong_key", "wrong_reviewee", "wrong_cycle_in_msg", "wrong_role_in_msg", "bad_suite", "short_envelope",
    "b7_signed_for_alice", "b7_signed_for_other_cycle", "b7_signed_for_other_role",
    "b6_msg_names_alice", "b6_msg_names_other_cycle", "b6_msg_names_other_role",
])
def test_g2_every_failure_is_the_same_fixed_answer(make, case):
    # rules: G2, B4 (wrong_key), B6 (b6_*: signed for this target, the message names another), B7 (b7_*: the
    # message names this target, the signer signed for another), H1 (bad_suite)
    store = FakeStore(launched=case != "not_launched")
    client, batcher = make(store)
    body = _body()
    raw = None
    if case == "bad_json":
        raw = "{nope"
    elif case == "extra_field":
        body["extra"] = 1
    elif case == "bad_cycle":
        body["cycle_id"] = "not-a-uuid"
    elif case == "bad_role":
        body["role"] = "boss"
    elif case == "bad_b64":
        body["signature"] = "***"
    elif case == "short_salt":
        body = _body(salt=b"" * 31)
    elif case == "wrong_key":
        body = _body(sk=OTHER_SK)  # B4: signed under any other key
    elif case == "wrong_reviewee":
        body = _body(msg_for=(CYCLE, "alice@x", "peer"))  # B6: ballot for A used against B
    elif case == "wrong_cycle_in_msg":
        body = _body(msg_for=(str(uuid.uuid4()), "bob@x", "peer"))
    elif case == "wrong_role_in_msg":
        body = _body(msg_for=(CYCLE, "bob@x", "manager"))
    elif case.startswith("b7_signed_for_"):  # the HIGH gap: a ballot for another row aimed at this one
        other = {"alice": (CYCLE, "alice@x", "peer"), "other_cycle": (str(uuid.uuid4()), "bob@x", "peer"),
                 "other_role": (CYCLE, "bob@x", "manager")}[case.removeprefix("b7_signed_for_")]
        body = _body(msg_for=(CYCLE, "bob@x", "peer"), info_for=other)
    elif case.startswith("b6_msg_names_"):
        other = {"alice": (CYCLE, "alice@x", "peer"), "other_cycle": (str(uuid.uuid4()), "bob@x", "peer"),
                 "other_role": (CYCLE, "bob@x", "manager")}[case.removeprefix("b6_msg_names_")]
        body = _body(msg_for=other, info_for=(CYCLE, "bob@x", "peer"))
    elif case == "bad_suite":
        body = _body(envelope=b"\x02" + b"\x00" * 60)  # H1
    elif case == "short_envelope":
        body = _body(envelope=b"\x01" + b"\x00" * 10)
    r = client.post("/b/submit", content=raw if raw is not None else json.dumps(body))
    assert (r.status_code, r.content) == (400, b'{"status":"not_accepted"}')
    assert not batcher._items


def test_g2_b3_spent_ballot_is_already_stored_with_or_without_same_signature(make):
    # rule: G2, B3
    nonce = b"\x07" * 32
    first = _body(nonce=nonce)
    store = FakeStore()
    client, batcher = make(store)
    assert _post(client, first).json() == {"status": "stored"}
    assert _post(client, first).json() == {"status": "already_stored"}  # browser retry, in the waiting batch
    # same message, a fresh (blinded again) signature: still the same token
    second = _body(nonce=nonce)
    second["message"], second["signature"] = first["message"], first["signature"]
    assert _post(client, second).json() == {"status": "already_stored"}
    assert len(batcher._items) == 1


def test_g3_flush_at_size_in_one_write(make, written):
    # rule: G3
    client, batcher = make(size=3)
    for who in ("a@x", "b@x"):
        _post(client, _body(who))
    assert written == []
    _post(client, _body("c@x"))
    assert len(written) == 1 and len(written[0]) == 3 and not batcher._items


def _wait_for(cond, seconds=3.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end and not cond():
        time.sleep(0.01)
    return cond()


def test_g3_no_flush_below_ten_however_long_they_wait(written):
    # rule: G3 (no timer flush; the tick runs while the cycle is still launched)
    b = Batcher(lambda items: written.append(items))
    assert b._size == 10
    store = FakeStore()
    with TestClient(relay.create_app(store, b, tick=0.01)) as client:
        for i in range(9):
            assert _post(client, _body(f"r{i}@x")).json() == {"status": "stored"}
        time.sleep(0.3)  # ~30 ticks
    # the with-block exit is the normal shutdown; before it nothing was written
    assert len(written) == 1 and len(written[0]) == 9


def test_g3_flush_at_ten(written):
    # rule: G3
    b = Batcher(lambda items: written.append(items))
    with TestClient(relay.create_app(FakeStore(), b, tick=60)) as client:
        for i in range(9):
            _post(client, _body(f"r{i}@x"))
        assert written == []
        _post(client, _body("r9@x"))
        assert len(written) == 1 and len(written[0]) == 10 and not b._items


def test_g3_flush_at_close_via_the_tick_only_for_the_closed_cycle(written):
    # rule: G3
    closed = str(uuid.uuid4())  # FakeStore launches only CYCLE
    b = Batcher(lambda items, close_cycle=None: written.append(items))
    b.add(relay.Accepted(b"o", closed, b"t", b"c"))
    store = FakeStore()
    with TestClient(relay.create_app(store, b, tick=0.01)) as client:
        _post(client, _body("a@x"))
        _post(client, _body("b@x"))
        assert _wait_for(lambda: len(written) == 1)
        assert [w.cycle_id for w in written[0]] == [closed]  # a batch of one: the stated residual
        assert len(b._items) == 2  # the launched cycle keeps waiting
        store.launched = False
        assert _wait_for(lambda: len(written) == 2)
        assert {w.cycle_id for w in written[1]} == {CYCLE} and len(written[1]) == 2 and not b._items


def test_g7_close_write_carries_the_cycle_and_happens_even_with_nothing_waiting():
    # rule: G7 (the marker is set by the cycle's last write, also an empty one for a closed cycle)
    calls, closed = [], str(uuid.uuid4())
    b = Batcher(lambda items, close_cycle=None: calls.append((len(items), close_cycle)))
    b.flush_cycle(closed)
    b.add(relay.Accepted(b"1", closed, b"t", b"c"))
    b.flush_cycle(closed)
    assert calls == [(0, closed), (1, closed)]
    store = FakeStore(launched=False)
    store.unflushed = [closed]
    with TestClient(relay.create_app(store, b, tick=0.01)):
        assert _wait_for(lambda: len(calls) >= 3)  # the tick marks a closed cycle it holds nothing for
    assert calls[2] == (0, closed)


def test_g8_clean_shutdown_recorded_only_when_nothing_is_left_waiting():
    # rule: G8
    for fails, expected_clean in ((False, 1), (True, 0)):
        def writer(items, close_cycle=None, fails=fails):
            if fails:
                raise RuntimeError("db down")
        b = Batcher(writer)
        b.add(relay.Accepted(b"1", CYCLE, b"t", b"c"))
        store = FakeStore()
        with TestClient(relay.create_app(store, b, tick=60)):
            assert store.starts == 1
        assert store.clean == expected_clean


def test_g3_shutdown_flushes_what_is_waiting(written):
    # rule: G3
    b = Batcher(lambda items: written.append(items))
    b.add(relay.Accepted(b"", CYCLE, b"t", b"c"))
    with TestClient(relay.create_app(FakeStore(), b, tick=60)):
        pass  # leaving the app = normal shutdown
    assert len(written) == 1 and written[0][0].token == b""


def test_g3_order_is_shuffled_with_secrets(monkeypatch):
    # rule: G3
    seen = []
    monkeypatch.setattr("veilback.web.relay_batch.secrets.randbelow", lambda n: seen.append(n) or 0)
    assert shuffled([1, 2, 3, 4]) == [2, 3, 4, 1] and seen == [4, 3, 2]


def test_g3_failed_write_keeps_the_answers(written):
    # rule: G3
    calls = []
    def writer(items):
        calls.append(len(items))
        if len(calls) == 1:
            raise RuntimeError("db down")
    b = Batcher(writer, size=2)
    b.add(relay.Accepted(b"1", CYCLE, b"t", b"c"))
    b.add(relay.Accepted(b"2", CYCLE, b"t", b"c"))
    assert b._items  # kept
    b.flush()
    assert calls == [2, 2] and not b._items


def test_g4_duplicate_in_waiting_batch_never_enters_it():
    # rule: G4
    b = Batcher(lambda items: len(items), size=5)
    it = relay.Accepted(b"t", CYCLE, b"t", b"c")
    assert b.add(it) is True and b.add(it) is False
    assert len(b._items) == 1


def test_g4_replay_after_flush_is_already_stored_in_memory_and_no_store_query_per_submit(make, written):
    # rule: G4 (N3: the per-cycle token set is in memory; FakeStore has no token or slot query at all)
    client, batcher = make(size=2)
    one = _body("a@x", nonce=b"	" * 32)
    _post(client, one)
    _post(client, _body("b@x"))
    assert len(written) == 1 and not batcher._items
    assert _post(client, one).json() == {"status": "already_stored"}
    assert len(written) == 1 and not batcher._items


def test_n6_batch_size_is_counted_per_cycle(written):
    # rule: G3 (N6: 10 answers across cycles must not make a flush)
    b = Batcher(lambda items: written.append(items), size=3)
    other = str(uuid.uuid4())
    for i, cycle in enumerate((CYCLE, other, CYCLE, other)):
        b.add(relay.Accepted(bytes([i]), cycle, b"t", b"c"))
    assert written == []
    b.add(relay.Accepted(b"	", CYCLE, b"t", b"c"))
    assert len(written) == 1 and {w.cycle_id for w in written[0]} == {CYCLE} and len(written[0]) == 3
    assert [w.cycle_id for w in b._items] == [other, other]


def test_g7_production_writer_passes_close_cycle_to_write_batch(monkeypatch):
    # click-fix 2: the real Batcher + the real production wiring; the stand-in has write_batch's exact signature
    calls, closed = [], str(uuid.uuid4())

    def fake_write_batch(src, items, close_cycle=None):
        calls.append((src, len(items), close_cycle))
        return len(items)

    monkeypatch.setattr(relay, "write_batch", fake_write_batch)
    b = relay._pg_batcher("POOL")
    b.add(relay.Accepted(b"1", closed, b"t", b"c"))
    b.flush_cycle(closed)  # the close path: used to raise TypeError (writer got close_cycle=)
    assert calls == [("POOL", 1, closed)]
