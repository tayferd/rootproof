"""Isolated Bitcoin regtest demonstration. Never produces public-chain evidence."""

import argparse
import hashlib
import json
from pathlib import Path
import socket
import subprocess
import time

from bitcoin.core import CBlock
import httpx
from opentimestamps.bitcoin import make_timestamp_from_block
from opentimestamps.core.notary import BitcoinBlockHeaderAttestation
from opentimestamps.core.op import OpSHA256
from opentimestamps.core.serialize import BytesDeserializationContext, BytesSerializationContext
from opentimestamps.core.timestamp import DetachedTimestampFile

from clients.timestamp import batch_commitment, read_bounded
from integrity.hashing import hash_file
from integrity.verification import MAX_RECEIPT_BYTES, verify_receipt


def verify_proof(commitment: bytes, proof: bytes, rpc) -> dict:
    """Check a standard OTS proof against an explicitly regtest-only local node."""
    if rpc("getblockchaininfo")["chain"] != "regtest":
        raise ValueError("Demo refuses any chain other than regtest")
    detached = DetachedTimestampFile.deserialize(BytesDeserializationContext(proof))
    if detached.file_hash_op != OpSHA256() or detached.timestamp.msg != hashlib.sha256(commitment).digest():
        raise ValueError("Commitment does not match OTS proof")
    for message, attestation in detached.timestamp.all_attestations():
        if isinstance(attestation, BitcoinBlockHeaderAttestation):
            block_hash = rpc("getblockhash", [attestation.height])
            block = CBlock.deserialize(bytes.fromhex(rpc("getblock", [block_hash, 0])))
            block_time = attestation.verify_against_blockheader(message, block)
            confirmations = rpc("getblockcount") - attestation.height + 1
            if confirmations < 6:
                raise ValueError("Demo requires six local confirmations")
            return {"status": "regtest_proof_valid_NOT_PUBLIC_EVIDENCE", "network": "regtest",
                    "block_hash": block_hash, "height": attestation.height,
                    "block_time": block_time, "confirmations": confirmations,
                    "independent_public_anchor": False}
    raise ValueError("No Bitcoin attestation in proof")


def run_demo(binary: Path, output: Path) -> dict:
    binary = binary.resolve(strict=True)
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    data = output / "node"
    data.mkdir()
    with socket.socket() as port_probe:
        port_probe.bind(("127.0.0.1", 0))
        port = port_probe.getsockname()[1]
    startup_log = (output / "node-startup.log").open("wb")
    process = subprocess.Popen([
        str(binary), "-regtest", f"-datadir={data}", "-server=1", "-listen=0",
        "-connect=0", "-dnsseed=0", "-discover=0", "-nosettings",
        f"-rpcport={port}", "-rpcbind=127.0.0.1", "-rpcallowip=127.0.0.1",
        "-printtoconsole=0",
    ], stdout=startup_log, stderr=startup_log,
       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    client = None
    rpc = None
    try:
        deadline = time.monotonic() + 40
        cookie = data / "regtest" / ".cookie"
        while not cookie.exists():
            if process.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("Local test node failed to start; inspect its debug.log")
            time.sleep(0.2)
        username, password = cookie.read_text().strip().split(":", 1)
        client = httpx.Client(base_url=f"http://127.0.0.1:{port}", auth=(username, password),
                              timeout=30, trust_env=False)

        def call(method, params=None, *, wallet=False):
            response = client.post("/wallet/rootproof-demo" if wallet else "/", json={
                "jsonrpc": "1.0", "id": "rootproof-demo", "method": method, "params": params or []})
            result = response.json()
            if result.get("error"):
                raise RuntimeError(f"Local regtest RPC failed: {method}")
            response.raise_for_status()
            return result["result"]

        rpc = call
        while True:
            try:
                info = rpc("getblockchaininfo")
                break
            except (httpx.HTTPError, RuntimeError):
                if time.monotonic() > deadline:
                    raise RuntimeError("Local test node did not become ready") from None
                time.sleep(0.2)
        if info["chain"] != "regtest":
            raise ValueError("Refusing non-regtest chain")
        rpc("createwallet", ["rootproof-demo"])
        address = rpc("getnewaddress", wallet=True)
        rpc("generatetoaddress", [101, address])

        fixtures = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
        receipt = read_bounded(fixtures / "timestamp-demo-receipt.json", MAX_RECEIPT_BYTES)
        document = read_bounded(fixtures / "timestamp-demo.txt", 4096)
        commitment = batch_commitment(receipt)
        digest = hashlib.sha256(commitment).digest()
        raw = rpc("createrawtransaction", [[], [{"data": digest.hex()}]])
        funded = rpc("fundrawtransaction", [raw, {"fee_rate": 2}], wallet=True)
        signed = rpc("signrawtransactionwithwallet", [funded["hex"]], wallet=True)
        if not signed["complete"]:
            raise RuntimeError("Local transaction signing incomplete")
        transaction = rpc("sendrawtransaction", [signed["hex"]])
        block_hash = rpc("generatetoaddress", [1, address])[0]
        height = rpc("getblockcount")
        rpc("generatetoaddress", [5, address])
        block = CBlock.deserialize(bytes.fromhex(rpc("getblock", [block_hash, 0])))
        timestamp = make_timestamp_from_block(digest, block, height)
        if timestamp is None:
            raise ValueError("Commitment was not found in mined block")
        context = BytesSerializationContext()
        DetachedTimestampFile(OpSHA256(), timestamp).serialize(context)
        proof = context.getbytes()
        result = verify_proof(commitment, proof, rpc)
        (output / "document.txt").write_bytes(document)
        (output / "receipt.json").write_bytes(receipt)
        (output / "commitment.json").write_bytes(commitment)
        (output / "commitment.json.ots").write_bytes(proof)
        result["file_and_merkle_match"] = verify_receipt(hash_file(output / "document.txt"), receipt).status == "valid_unwitnessed"
        changed = hashlib.sha256(document + b" altered").hexdigest()
        result["changed_document_rejected"] = not verify_receipt(changed, receipt).file_matches
        try:
            verify_proof(commitment + b"altered", proof, rpc)
        except ValueError:
            result["changed_commitment_rejected"] = True
        else:
            raise ValueError("Changed commitment unexpectedly passed")
        if not result["file_and_merkle_match"] or not result["changed_document_rejected"]:
            raise ValueError("Document checks did not produce expected results")
        result["transaction"] = transaction
        (output / "result.json").write_text(json.dumps(result, indent=2) + "\n")
        return result
    finally:
        if rpc is not None:
            try:
                rpc("stop")
            except Exception:
                pass
        if client is not None:
            client.close()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait(timeout=10)
        startup_log.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bitcoind", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="New directory; existing data is never overwritten")
    args = parser.parse_args()
    print(json.dumps(run_demo(args.bitcoind, args.output)))


if __name__ == "__main__":
    main()
