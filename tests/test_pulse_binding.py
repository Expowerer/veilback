"""Pulse ballot binding: role `pulse` is a valid ballot role but not a 360 role; the relay keeps the two kinds apart."""
import base64
import json
import uuid

import pytest
from starlette.testclient import TestClient

from veilback.core import blind_ballot as bb
from veilback.core.answer_schema import target_commit
from veilback.core.pulse_schema import PULSE_TARGET, parse_pulse_answer, pulse_target_commit
from veilback.web import relay
from veilback.web.relay_batch import Batcher
from test_surveys_relay import CYCLE, SK, FakeStore, _body, _der, _post


def test_360_roles_unchanged_and_pulse_is_ballot_only():
    assert bb.ROLES == ("self", "manager", "peer", "report")
    assert bb.BALLOT_ROLES == bb.ROLES + ("pulse",)
    with pytest.raises(bb.BallotError):
        bb.ballot_info(CYCLE, "x", "bogus")
    msg = bb.ballot_message(CYCLE, PULSE_TARGET, "pulse")
    assert bb.parse_ballot_message(msg) == (CYCLE, PULSE_TARGET, "pulse")


def test_pulse_target_commit_is_the_360_commitment_for_the_fixed_target():
    salt = bytes(range(32))
    assert pulse_target_commit(CYCLE, salt) == target_commit(CYCLE, "pulse", "pulse", salt)
    assert pulse_target_commit(CYCLE, salt) != pulse_target_commit(str(uuid.uuid4()), salt)


def test_parsed_pulse_carries_the_salt():
    salt = bytes(range(32))
    doc = {"v": 1, "kind": "pulse", "salt": base64.b64encode(salt).decode(), "attempt": 0,
           "answers": [{"q": "enps", "score": 9}], "seg": {}}
    assert parse_pulse_answer(json.dumps(doc).encode(), questions={"enps": "nps11"}).salt == salt


class KindStore(FakeStore):
    """Like the real store: the cycle has signing keys only for its own kind's roles (migration 0053)."""

    def __init__(self, kind):
        super().__init__()
        self.roles = {"pulse"} if kind == "pulse" else set(bb.ROLES)

    def sign_key(self, cycle_id, role):
        return _der(SK) if role in self.roles and cycle_id == CYCLE else None

    def cycle_accepting(self, cycle_id):  # no deadline here: a missing key is never "the deadline has passed"
        return True


def _client(store, written):
    return TestClient(relay.create_app(store, Batcher(lambda items: written.append(items) or len(items), size=1)))


def test_pulse_ballot_accepted_on_pulse_cycle():
    written: list = []
    r = _post(_client(KindStore("pulse"), written), _body(PULSE_TARGET, "pulse"))
    assert r.status_code == 200 and len(written) == 1


def test_pulse_ballot_refused_on_360_cycle():
    written: list = []
    assert _post(_client(KindStore("360"), written), _body(PULSE_TARGET, "pulse")).status_code == 400
    assert written == []


def test_360_ballot_refused_on_pulse_cycle():
    written: list = []
    assert _post(_client(KindStore("pulse"), written), _body("bob@x", "peer")).status_code == 400
    assert written == []
