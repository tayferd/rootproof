"""Optional OTS demo tests; production runtime does not require these packages."""

import hashlib

import pytest

pytest.importorskip("opentimestamps")
from clients.bitcoin_regtest import verify_proof
from opentimestamps.core.notary import BitcoinBlockHeaderAttestation
from opentimestamps.core.op import OpSHA256
from opentimestamps.core.serialize import BytesSerializationContext
from opentimestamps.core.timestamp import DetachedTimestampFile, Timestamp


def test_demo_refuses_public_chain_before_processing_proof():
    def rpc(method, params=None):
        assert method == "getblockchaininfo"
        return {"chain": "main"}
    with pytest.raises(ValueError, match="regtest"):
        verify_proof(b"data", b"invalid", rpc)


def test_changed_commitment_rejected_before_node_header_lookup():
    timestamp = Timestamp(hashlib.sha256(b"original").digest())
    timestamp.attestations.add(BitcoinBlockHeaderAttestation(102))
    context = BytesSerializationContext()
    DetachedTimestampFile(OpSHA256(), timestamp).serialize(context)
    def rpc(method, params=None):
        assert method == "getblockchaininfo"
        return {"chain": "regtest"}
    with pytest.raises(ValueError, match="does not match"):
        verify_proof(b"changed", context.getbytes(), rpc)
