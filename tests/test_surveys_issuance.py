"""Unit tests (TestClient, fake repo, real crypto) of ballot issuance: RULES B2, B4, B6, B7, B8, D1, W5."""
import base64
import json
import contextlib
import hashlib
import re
import uuid
from unittest import mock

import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from fastapi.testclient import TestClient
from psycopg import errors

from veilback.web.web import create_app
from veilback.core import blind_ballot, role_keys
from test_surveys_ballot import SAFE_P, SAFE_Q
from test_surveys_web_shell import CYCLE, SETTINGS, FakeMsal, FakeRepo, csrf_of, sign_in

MASTER = Fernet.generate_key().decode()
# one fixed safe-prime key: real safe-prime generation is the slow part (core test covers it)
with mock.patch.object(blind_ballot, "generate_keypair", lambda bits: blind_ballot.private_from_primes(SAFE_P, SAFE_Q)):
    KEY = role_keys.generate_role_key(MASTER, bits=2048)
PK = serialization.load_der_public_key(KEY["sign_public_key"])


class FakeConn:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    @contextlib.contextmanager
    def transaction(self):
        yield


class IssuanceRepo(FakeRepo):
    def __init__(self):
        super().__init__()
        self.issued = {}

    def get_signing_key(self, conn, cycle_id, role):
        return {"sign_private_key_enc": KEY["sign_private_key_enc"]}

    def find_issuance(self, conn, cycle_id, reviewer, reviewee, role):
        h = self.issued.get((reviewer, reviewee, role), False)
        return None if h is False else {"reviewee": reviewee, "blinded_hash": h}

    def claim_issuance(self, conn, cycle_id, reviewer, reviewee, role, blinded_hash):
        if (reviewer, reviewee, role) not in self.tasks:
            return None
        if (reviewer, reviewee, role) in self.issued:
            raise errors.UniqueViolation()
        self.issued[(reviewer, reviewee, role)] = blinded_hash
        return reviewee

    def list_cycle_keys(self, conn, cycle_id, email):
        return [{"role": "peer", "sign_public_key": KEY["sign_public_key"], "sign_fingerprint": KEY["sign_fingerprint"]}
                ] if any(k[0] == email for k in self.tasks) else []


@pytest.fixture
def repo():
    return IssuanceRepo()


@pytest.fixture
def msal():
    return FakeMsal()


class Cycles:
    """The cycle row the issuance gate reads; SETTINGS is real mode, so only a cycle launched as real gets ballots."""
    cycle = {"name": "Q3 360", "status": "launched", "kind": "360", "real_run": True}

    def get_cycle(self, conn, cycle_id):
        return self.cycle


@pytest.fixture
def cycles():
    return Cycles()


@pytest.fixture
def client(repo, msal, cycles):
    app = create_app(SETTINGS, connect=FakeConn, repo=repo, msal_app=msal, master_key=MASTER, cycles_repo=cycles)
    return TestClient(app, base_url="https://surveys.test", follow_redirects=False)


INFO = blind_ballot.ballot_info(CYCLE, "bob@x.test", "peer")


def _blinded(info=INFO):
    msg = blind_ballot.prepare(blind_ballot.ballot_message(CYCLE, "bob@x.test", "peer"))
    return blind_ballot.blind(PK, msg, info)


URL = f"/app/cycles/{CYCLE}/ballots"  # N4: no reviewee or role in the path


def _post(client, body, target=("bob@x.test", "peer"), token=None):
    payload = json.dumps({"reviewee": target[0], "role": target[1], "blinded": body.decode("ascii", errors="replace")})
    return client.post(URL, content=payload, headers={"x-csrf-token": token or csrf_of(client)})


def test_b4_private_key_is_ciphertext_and_fingerprint_matches_public_key():  # rule: B4
    assert KEY["sign_fingerprint"] == blind_ballot.fingerprint(PK)
    priv_der = serialization.load_der_private_key(
        base64.b64decode(Fernet(MASTER).decrypt(KEY["sign_private_key_enc"])), password=None)
    assert priv_der.public_key().public_numbers() == PK.public_numbers()
    with pytest.raises(Exception):
        Fernet(Fernet.generate_key()).decrypt(KEY["sign_private_key_enc"])  # not under any other key


def test_d1_b6_issue_signs_blinded_message_and_second_request_is_refused(client, msal, repo):  # rule: D1, B6
    sign_in(client, msal)
    ballot = _blinded()
    r = _post(client, base64.b64encode(ballot.blinded_msg))
    assert r.status_code == 200
    sig = blind_ballot.finalize(PK, ballot, base64.b64decode(r.text))  # unblinds to a valid signature (B1/B4)
    assert blind_ballot.verify(PK, ballot.message, sig, INFO)
    assert _post(client, base64.b64encode(_blinded().blinded_msg)).status_code == 409  # double click / retry


def test_b7_signature_is_made_for_the_row_the_reviewer_holds_and_no_other(client, msal):  # rule: B7
    sign_in(client, msal)
    # the reviewer blinds a message for ANOTHER target's metadata and asks for a signature on their own row
    aimed = _blinded(blind_ballot.ballot_info(CYCLE, "carol@x.test", "peer"))
    r = _post(client, base64.b64encode(aimed.blinded_msg))
    assert r.status_code == 200  # the signer can't see the blinded value; it signs under ITS row's metadata
    with pytest.raises(blind_ballot.BallotError):  # so the unblinded result is not a valid ballot for carol
        blind_ballot.finalize(PK, aimed, base64.b64decode(r.text))


def test_b8_same_blinded_message_gets_the_same_signature_another_is_refused(client, msal, repo):  # rule: B8
    sign_in(client, msal)
    ballot = _blinded()
    body = base64.b64encode(ballot.blinded_msg)
    first, again = _post(client, body), _post(client, body)  # the response was lost: the browser retries
    assert first.status_code == again.status_code == 200 and first.text == again.text
    assert blind_ballot.verify(PK, ballot.message, blind_ballot.finalize(PK, ballot, base64.b64decode(again.text)), INFO)
    assert _post(client, base64.b64encode(_blinded().blinded_msg)).status_code == 409
    assert list(repo.issued.values()) == [hashlib.sha256(ballot.blinded_msg).digest()]  # a hash, not the message
    repo.issued[("ann@x.test", "bob@x.test", "peer")] = None  # a row from before migration 0009 never matches
    assert _post(client, body).status_code == 409


@pytest.mark.parametrize("cycle", [None, {**Cycles.cycle, "real_run": False}, {**Cycles.cycle, "real_run": False, "name": "TEST x"}])
def test_real_mode_issues_no_ballot_for_a_cycle_not_launched_as_real(client, msal, repo, cycles, cycle):
    sign_in(client, msal)
    cycles.cycle = cycle
    assert _post(client, base64.b64encode(_blinded().blinded_msg)).status_code == 403
    assert not repo.issued


def test_d1_not_the_reviewer_or_wrong_row_is_refused(client, msal, repo):  # rule: D1
    sign_in(client, msal, "bob@x.test")  # reviewee, not reviewer
    b = base64.b64encode(_blinded().blinded_msg)
    assert _post(client, b).status_code == 403
    sign_in(client, msal)
    assert _post(client, b, ("bob@x.test", "manager")).status_code == 403
    assert _post(client, b, ("bob@x.test", "boss")).status_code == 403
    assert not repo.issued


def test_b2_malformed_body_is_refused(client, msal, repo):  # rule: B2
    sign_in(client, msal)
    assert _post(client, b"not base64!!").status_code == 400
    assert _post(client, base64.b64encode(b"short")).status_code == 400  # wrong length for the key
    assert _post(client, b"A" * 5000).status_code == 400


def test_w5_csrf_required_on_issuance(client, msal):  # rule: W5
    sign_in(client, msal)
    b = base64.b64encode(_blinded().blinded_msg)
    assert client.post(URL, content=b).status_code == 403
    assert _post(client, b, token="wrong").status_code == 403


def test_issuance_needs_sign_in_and_a_master_key(repo, msal):  # rule: W3
    app = create_app(SETTINGS, connect=FakeConn, repo=repo, msal_app=msal)  # no master key
    c = TestClient(app, base_url="https://surveys.test", follow_redirects=False)
    assert c.post(URL, content=b"x").status_code == 403  # CSRF first, then sign-in
    sign_in(c, msal)
    assert _post(c, b"x").status_code == 503


def test_b4_keys_endpoint_is_public_data_for_participants_only(client, msal):  # rule: B4
    assert client.get(f"/app/cycles/{CYCLE}/keys").status_code == 401
    sign_in(client, msal)
    keys = client.get(f"/app/cycles/{CYCLE}/keys").json()["keys"]
    assert keys == [{"role": "peer", "public_key": base64.b64encode(KEY["sign_public_key"]).decode(),
                     "fingerprint": KEY["sign_fingerprint"]}]
    assert "private" not in str(keys)
    client.post("/app/logout", data={"csrf": csrf_of(client)})
    sign_in(client, msal, "eve@x.test")
    assert client.get(f"/app/cycles/{uuid.uuid4()}/keys").status_code == 401  # not in the directory
