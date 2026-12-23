"""Pending calendar proofs must never be confused with validated chain evidence."""

import hashlib
from pathlib import Path

import httpx
import pytest

pytest.importorskip("opentimestamps")
from bitcoin.core import CBlockHeader, b2lx
from opentimestamps.core.notary import BitcoinBlockHeaderAttestation, PendingAttestation
from opentimestamps.core.op import OpSHA256
from opentimestamps.core.serialize import BytesSerializationContext
from opentimestamps.core.timestamp import DetachedTimestampFile, Timestamp

from clients.bitcoin_timestamp import (
    CALENDARS, MAX_REPLY, calendar_request, encode_proof, inspect, prepare,
    submit, upgrade, verify_with_node,
)

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def folder(tmp_path):
    result = tmp_path / "evidence"
    prepare(FIXTURES / "timestamp-demo-receipt.json", result)
    return result


def response_bytes(message, attestation):
    timestamp = Timestamp(message)
    timestamp.attestations.add(attestation)
    context = BytesSerializationContext()
    timestamp.serialize(context)
    return context.getbytes()


def pending_server(request):
    base = f"{request.url.scheme}://{request.url.host}"
    return httpx.Response(200, content=response_bytes(request.content, PendingAttestation(base)))


def test_prepare_is_local_and_does_not_overwrite(folder):
    assert inspect(folder)["status"] == "prepared_not_submitted"
    original = (folder / "nonce.bin").read_bytes()
    with pytest.raises(FileExistsError):
        prepare(FIXTURES / "timestamp-demo-receipt.json", folder)
    assert (folder / "nonce.bin").read_bytes() == original


def test_submission_persists_nonce_blinded_proof_and_is_not_resubmitted(folder):
    requests = []
    def server(request):
        requests.append(request)
        return pending_server(request)
    with httpx.Client(transport=httpx.MockTransport(server)) as client:
        result = submit(folder, client)
        before = len(requests)
        assert submit(folder, client) == result
        assert len(requests) == before == 2
    commitment = (folder / "commitment.json").read_bytes()
    expected = hashlib.sha256(hashlib.sha256(commitment).digest() + (folder / "nonce.bin").read_bytes()).digest()
    assert all(request.content == expected and len(request.content) == 32 for request in requests)
    assert result["status"] == "pending_bitcoin_anchor"
    assert result["bitcoin_verified"] is False
    assert len(list(folder.glob("proof-*.ots"))) == 2


def test_partial_calendar_failure_preserves_success(folder):
    def server(request):
        if request.url.host.startswith("bob"):
            raise httpx.ConnectError("unavailable")
        return pending_server(request)
    with httpx.Client(transport=httpx.MockTransport(server)) as client:
        assert submit(folder, client)["status"] == "pending_bitcoin_anchor"
    assert (folder / "commitment.json.ots").exists()


def test_all_failed_submissions_leave_retryable_preparation_and_cooldown(folder):
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(503))) as client:
        with pytest.raises(ValueError, match="No calendar"):
            submit(folder, client)
        assert inspect(folder)["status"] == "prepared_not_submitted"
        with pytest.raises(ValueError, match="60 seconds"):
            submit(folder, client)


def test_upgrade_attestation_is_not_claimed_verified(folder, monkeypatch):
    with httpx.Client(transport=httpx.MockTransport(pending_server)) as client:
        submit(folder, client)
    monkeypatch.setattr("clients.bitcoin_timestamp.MIN_RETRY_SECONDS", 0)
    def server(request):
        message = bytes.fromhex(request.url.path.split("/")[-1])
        return httpx.Response(200, content=response_bytes(message, BitcoinBlockHeaderAttestation(900000)))
    with httpx.Client(transport=httpx.MockTransport(server)) as client:
        result = upgrade(folder, client)
    assert result["status"] == "bitcoin_attestation_present_unverified"
    assert result["bitcoin_heights"] == [900000]
    assert result["bitcoin_verified"] is False
    assert len(list(folder.glob("proof-*.ots"))) >= 3


def test_unknown_pending_url_is_never_contacted(folder):
    def malicious_calendar(request):
        return httpx.Response(200, content=response_bytes(request.content, PendingAttestation("http://127.0.0.1:9999")))
    with httpx.Client(transport=httpx.MockTransport(malicious_calendar)) as client:
        submit(folder, client)
    def forbidden(request):
        raise AssertionError("Untrusted URL was contacted")
    with httpx.Client(transport=httpx.MockTransport(forbidden)) as client:
        assert upgrade(folder, client)["bitcoin_verified"] is False


@pytest.mark.parametrize("case", ["oversize", "redirect", "trailing"])
def test_bad_calendar_responses_are_rejected(case):
    message = b"x" * 32
    valid = response_bytes(message, PendingAttestation(CALENDARS[0]))
    response = httpx.Response(200, content=b"x" * (MAX_REPLY + 1) if case == "oversize" else valid + b"extra")
    if case == "redirect":
        response = httpx.Response(302, headers={"Location": "http://127.0.0.1:9999"})
    with httpx.Client(transport=httpx.MockTransport(lambda _: response), follow_redirects=False) as client:
        with pytest.raises(Exception):
            calendar_request(client, CALENDARS[0], message, submit=True)


def test_commitment_replacement_prevents_submission(folder):
    (folder / "commitment.json").write_bytes(b"changed")
    with httpx.Client(transport=httpx.MockTransport(lambda _: pytest.fail("Network accessed"))) as client:
        with pytest.raises(ValueError, match="does not match"):
            submit(folder, client)


def proof_and_node(*, chain="main", syncing=False, confirmations=6, wrong_header=False, reorg=False):
    commitment = b"batch commitment"
    message = hashlib.sha256(commitment).digest()
    timestamp = Timestamp(message)
    timestamp.attestations.add(BitcoinBlockHeaderAttestation(100))
    proof = encode_proof(DetachedTimestampFile(OpSHA256(), timestamp))
    header = CBlockHeader(nVersion=1, hashMerkleRoot=b"z" * 32 if wrong_header else message, nTime=1700000000)
    block_hash = b2lx(header.GetHash())
    lookups = 0
    def rpc(method, params=None):
        nonlocal lookups
        if method == "getblockchaininfo":
            return {"chain": chain, "initialblockdownload": syncing}
        if method == "getblockhash":
            lookups += 1
            return "0" * 64 if reorg and lookups > 1 else block_hash
        if method == "getblockheader":
            return header.serialize().hex()
        if method == "getblockcount":
            return 100 + confirmations - 1
        raise AssertionError(method)
    return commitment, proof, rpc


def test_node_verifier_reports_its_explicit_trust_basis():
    result = verify_with_node(*proof_and_node())
    assert result["bitcoin_verified"] is True
    assert result["confirmations"] == 6
    assert "configured_node" in result["status"]


@pytest.mark.parametrize("kwargs", [{"chain": "regtest"}, {"syncing": True}, {"confirmations": 5}, {"wrong_header": True}, {"reorg": True}])
def test_node_verification_rejects_wrong_chain_pending_or_conflicting_evidence(kwargs):
    with pytest.raises(ValueError):
        verify_with_node(*proof_and_node(**kwargs))
