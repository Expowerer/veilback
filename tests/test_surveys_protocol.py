"""The crypto label namespace is a per-deployment setting (veilback/core/protocol.py): every label is `<namespace>/v<N>/...`.
A host's own namespace (and its byte-identity proof) is tested in the host, not here."""
import hashlib
import types

import pytest

from veilback.core import hpke, protocol, wiring
from veilback.core.answer_schema import target_commit
from veilback.core.blind_ballot import ballot_info, receipt_hash

TOKEN = bytes(range(48))
SALT = bytes([7] * 32)


@pytest.mark.parametrize("ns", ["veilback", "acme-surveys"])
def test_every_label_derives_from_the_one_namespace(ns, monkeypatch):  # rules: H2, K4, U5, T2
    monkeypatch.setattr(protocol, "namespace", lambda: ns)
    assert hpke.info_for("c1") == f"{ns}/v1/c1".encode()
    assert hpke.share_info("c1", 2) == f"{ns}/v1/share/c1/2".encode()
    assert hpke.unlock_info("c1", "w1", 2) == f"{ns}/v1/unlock/c1/w1/2".encode()
    assert receipt_hash(TOKEN) == hashlib.sha256(f"{ns}/v1/receipt/".encode() + TOKEN).digest()
    assert target_commit("c1", "b@x", "peer", SALT) == hashlib.sha256(
        f"{ns}/v2/target\x00".encode() + ballot_info("c1", "b@x", "peer") + SALT).digest()


def test_core_default_is_veilback_when_the_host_sets_none(monkeypatch):
    monkeypatch.setenv("SURVEYS_ADAPTERS_MODULE", "veilback.core.default_adapters")  # defines no protocol_namespace
    assert protocol.namespace() == "veilback" and hpke.info_for("c1") == b"veilback/v1/c1"


@pytest.mark.parametrize("bad", ["", "ab", "Veilback", "has space", "x" * 41, "a/b", "ünï-code", None])
def test_a_bad_namespace_is_refused(bad, monkeypatch):
    monkeypatch.setattr(wiring, "protocol_namespace", lambda: bad)
    with pytest.raises(protocol.ProtocolNamespaceError):
        protocol.namespace()


class _Conn:
    def __init__(self, row):
        self.row = row

    def execute(self, sql):
        return types.SimpleNamespace(fetchone=lambda: self.row)


@pytest.mark.parametrize("row", [("veilback",), {"namespace": "veilback"}])
def test_check_db_refuses_a_database_with_another_namespace(row, monkeypatch):
    monkeypatch.setattr(protocol, "namespace", lambda: "veilback")
    protocol.check_db(_Conn(row))
    monkeypatch.setattr(protocol, "namespace", lambda: "acme-surveys")
    with pytest.raises(protocol.ProtocolNamespaceError):
        protocol.check_db(_Conn(row))
