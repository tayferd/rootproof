"""Experimental public OTS lifecycle. Calendar acceptance is never confirmation."""

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import time
from urllib.parse import urlparse

from bitcoin.core import CBlockHeader, b2lx
import httpx
from opentimestamps.core.notary import BitcoinBlockHeaderAttestation, PendingAttestation, VerificationError
from opentimestamps.core.op import OpAppend, OpSHA256
from opentimestamps.core.serialize import BytesDeserializationContext, BytesSerializationContext, DeserializationError
from opentimestamps.core.timestamp import DetachedTimestampFile, Timestamp

from clients.timestamp import batch_commitment, read_bounded
from integrity.hashing import hash_file
from integrity.verification import MAX_RECEIPT_BYTES, verify_receipt

CALENDARS = ("https://alice.btc.calendar.opentimestamps.org", "https://bob.btc.calendar.opentimestamps.org")
ALLOWED_CALENDARS = frozenset((*CALENDARS, "https://finney.calendar.eternitywall.com", "https://ots.btc.catallaxy.com"))
MAX_PROOF = 262144
MAX_REPLY = 10000
MIN_RETRY_SECONDS = 60


def atomic_write(path: Path, content: bytes):
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("wb") as target:
        target.write(content)
        target.flush()
        os.fsync(target.fileno())
    os.replace(temporary, path)


@contextmanager
def folder_lock(folder: Path):
    lock = folder / ".operation-lock"
    try:
        lock.mkdir()
    except FileExistsError:
        raise ValueError("Evidence folder is busy. A stopped process may require operator lock recovery.") from None
    try:
        yield
    finally:
        lock.rmdir()


def prepare(receipt_path: Path, folder: Path):
    receipt = read_bounded(receipt_path, MAX_RECEIPT_BYTES)
    commitment = batch_commitment(receipt)
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "receipt.json").write_bytes(receipt)
    (folder / "commitment.json").write_bytes(commitment)
    (folder / "nonce.bin").write_bytes(os.urandom(16))


def load_commitment(folder: Path) -> bytes:
    receipt = read_bounded(folder / "receipt.json", MAX_RECEIPT_BYTES)
    commitment = batch_commitment(receipt)
    if read_bounded(folder / "commitment.json", 4096) != commitment:
        raise ValueError("Saved commitment does not match receipt")
    return commitment


def encode_proof(proof: DetachedTimestampFile) -> bytes:
    context = BytesSerializationContext()
    proof.serialize(context)
    content = context.getbytes()
    if len(content) > MAX_PROOF:
        raise ValueError("Proof exceeds supported size")
    return content


def decode_proof(content: bytes, commitment: bytes) -> DetachedTimestampFile:
    if not 0 < len(content) <= MAX_PROOF:
        raise ValueError("Invalid proof size")
    proof = DetachedTimestampFile.deserialize(BytesDeserializationContext(content))
    if proof.file_hash_op != OpSHA256() or proof.timestamp.msg != hashlib.sha256(commitment).digest():
        raise ValueError("Proof does not match batch commitment")
    return proof


def save_proof(folder: Path, proof: DetachedTimestampFile):
    content = encode_proof(proof)
    # Preserve immutable revisions before replacing the current pointer file.
    revision = folder / ("proof-" + hashlib.sha256(content).hexdigest() + ".ots")
    if not revision.exists():
        with revision.open("xb") as target:
            target.write(content)
    atomic_write(folder / "commitment.json.ots", content)


def retry_gate(folder: Path):
    path = folder / "last-attempt.json"
    if path.exists():
        previous = json.loads(read_bounded(path, 1024))["local_attempt_time"]
        if time.time() - previous < MIN_RETRY_SECONDS:
            raise ValueError("Wait at least 60 seconds between calendar operations")
    # Write before network access so restarts do not immediately repeat requests.
    atomic_write(path, json.dumps({"local_attempt_time": time.time()}).encode())


def calendar_request(client: httpx.Client, base: str, message: bytes, *, submit: bool) -> Timestamp | None:
    if base not in ALLOWED_CALENDARS:
        raise ValueError("Calendar is not explicitly allowed")
    route = "/digest" if submit else "/timestamp/" + message.hex()
    headers = {"Accept": "application/vnd.opentimestamps.v1", "User-Agent": "Rootproof-OTS-experiment/1"}
    with client.stream("POST" if submit else "GET", base + route,
                       content=message if submit else None, headers=headers) as response:
        if not submit and response.status_code == 404:
            return None
        if response.status_code != 200:
            raise ValueError("Calendar request did not succeed")
        body = bytearray()
        for chunk in response.iter_bytes():
            if len(body) + len(chunk) > MAX_REPLY:
                raise ValueError("Calendar response exceeds size limit")
            body.extend(chunk)
    context = BytesDeserializationContext(bytes(body))
    timestamp = Timestamp.deserialize(context, message)
    context.assert_eof()
    return timestamp


def submit(folder: Path, client: httpx.Client) -> dict:
    with folder_lock(folder):
        commitment = load_commitment(folder)
        if (folder / "commitment.json.ots").exists():
            return inspect(folder)  # Repeating submit never sends an existing proof again.
        nonce = read_bounded(folder / "nonce.bin", 16)
        if len(nonce) != 16:
            raise ValueError("Invalid saved nonce")
        proof = DetachedTimestampFile(OpSHA256(), Timestamp(hashlib.sha256(commitment).digest()))
        tip = proof.timestamp.ops.add(OpAppend(nonce)).ops.add(OpSHA256())
        retry_gate(folder)
        accepted = 0
        for calendar in CALENDARS:
            try:
                response = calendar_request(client, calendar, tip.msg, submit=True)
                if response is None or not list(response.all_attestations()):
                    raise ValueError("Calendar returned no attestation")
                tip.merge(response)
                save_proof(folder, proof)  # Retain each successful response immediately.
                accepted += 1
            except (httpx.HTTPError, ValueError, DeserializationError, RecursionError):
                continue
        if not accepted:
            raise ValueError("No calendar accepted the commitment; saved preparation can be retried")
        return inspect(folder)


def pending_nodes(timestamp: Timestamp):
    stack = [timestamp]
    visited = set()
    while stack:
        node = stack.pop()
        if id(node) in visited:
            continue
        visited.add(id(node))
        if len(visited) > 4096:
            raise ValueError("Proof tree exceeds supported complexity")
        for attestation in list(node.attestations):
            if isinstance(attestation, PendingAttestation) and attestation.uri in ALLOWED_CALENDARS:
                yield node, attestation.uri
        stack.extend(node.ops.values())


def upgrade(folder: Path, client: httpx.Client) -> dict:
    with folder_lock(folder):
        commitment = load_commitment(folder)
        proof = decode_proof(read_bounded(folder / "commitment.json.ots", MAX_PROOF), commitment)
        requests = list(pending_nodes(proof.timestamp))[:4]
        if requests:
            retry_gate(folder)
        for node, calendar in requests:
            try:
                response = calendar_request(client, calendar, node.msg, submit=False)
                if response is not None:
                    node.merge(response)
                    save_proof(folder, proof)
            except (httpx.HTTPError, ValueError, DeserializationError, RecursionError):
                continue
        return inspect(folder)


def inspect(folder: Path) -> dict:
    commitment = load_commitment(folder)
    path = folder / "commitment.json.ots"
    heights = []
    if path.exists():
        proof = decode_proof(read_bounded(path, MAX_PROOF), commitment)
        heights = sorted({att.height for _, att in proof.timestamp.all_attestations()
                          if isinstance(att, BitcoinBlockHeaderAttestation)})
    return {"status": "bitcoin_attestation_present_unverified" if heights else
            "pending_bitcoin_anchor" if path.exists() else "prepared_not_submitted",
            "commitment_sha256": hashlib.sha256(commitment).hexdigest(),
            "bitcoin_heights": heights, "bitcoin_verified": False}


def verify_with_node(commitment: bytes, proof_bytes: bytes, rpc) -> dict:
    proof = decode_proof(proof_bytes, commitment)
    info = rpc("getblockchaininfo")
    if info["chain"] != "main" or info["initialblockdownload"]:
        raise ValueError("Verification requires a synchronized Bitcoin mainnet node")
    candidates = [(msg, att) for msg, att in proof.timestamp.all_attestations()
                  if isinstance(att, BitcoinBlockHeaderAttestation)]
    for message, attestation in candidates[:8]:
        try:
            block_hash = rpc("getblockhash", [attestation.height])
            header_bytes = bytes.fromhex(rpc("getblockheader", [block_hash, False]))
            if len(header_bytes) != 80:
                continue
            header = CBlockHeader.deserialize(header_bytes)
            if b2lx(header.GetHash()) != block_hash:
                continue
            block_time = attestation.verify_against_blockheader(message, header)
            confirmations = rpc("getblockcount") - attestation.height + 1
            if confirmations < 6 or rpc("getblockhash", [attestation.height]) != block_hash:
                continue
            return {"status": "bitcoin_confirmed_under_configured_node", "bitcoin_verified": True,
                    "height": attestation.height, "block_hash": block_hash,
                    "block_time": block_time, "confirmations": confirmations,
                    "trust_basis": "operator-configured validating Bitcoin Core node; six confirmations"}
        except (ValueError, VerificationError):
            continue
    raise ValueError("No Bitcoin attestation verified with six confirmations")


def node_verification(document: Path, folder: Path, cookie: Path, url: str) -> dict:
    parsed = urlparse(url)
    if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or parsed.username or parsed.password or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError("Use a loopback Bitcoin RPC URL without embedded credentials")
    commitment = load_commitment(folder)
    receipt = read_bounded(folder / "receipt.json", MAX_RECEIPT_BYTES)
    checked = verify_receipt(hash_file(document), receipt)
    if not checked.file_matches or not checked.inclusion_valid:
        raise ValueError("Document or Merkle inclusion does not match saved receipt")
    username, password = read_bounded(cookie, 4096).decode().strip().split(":", 1)
    with httpx.Client(timeout=10, trust_env=False, follow_redirects=False, auth=(username, password)) as client:
        def rpc(method, params=None):
            response = client.post(url, json={"jsonrpc": "1.0", "id": "rootproof", "method": method, "params": params or []})
            response.raise_for_status()
            data = response.json()
            if data.get("error"):
                raise ValueError("Bitcoin node rejected verification request")
            return data["result"]
        return verify_with_node(commitment, read_bounded(folder / "commitment.json.ots", MAX_PROOF), rpc)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    preparation = commands.add_parser("prepare", help="Local only; create new evidence folder")
    preparation.add_argument("receipt", type=Path)
    preparation.add_argument("folder", type=Path)
    for name in ("submit", "upgrade", "status"):
        commands.add_parser(name).add_argument("folder", type=Path)
    verification = commands.add_parser("verify", help="Read a separately configured local mainnet node; never contacts calendars")
    verification.add_argument("document", type=Path)
    verification.add_argument("folder", type=Path)
    verification.add_argument("--cookie", required=True, type=Path)
    verification.add_argument("--rpc-url", default="http://127.0.0.1:8332")
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            prepare(args.receipt, args.folder)
            result = inspect(args.folder)
        elif args.command in ("submit", "upgrade"):
            with httpx.Client(timeout=10, trust_env=False, follow_redirects=False) as client:
                result = (submit if args.command == "submit" else upgrade)(args.folder, client)
        elif args.command == "verify":
            result = node_verification(args.document, args.folder, args.cookie, args.rpc_url)
        else:
            result = inspect(args.folder)
        print(json.dumps(result))
        return 0
    except (OSError, ValueError, KeyError, TypeError, AttributeError, DeserializationError, RecursionError, httpx.HTTPError):
        print("Bitcoin evidence operation did not finish. No Bitcoin confirmation is established by this failed operation. Check local evidence, cooldown, calendar availability, and node configuration.")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
