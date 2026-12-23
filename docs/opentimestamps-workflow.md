# Experimental public Bitcoin proof lifecycle

Rootproof can now submit a batch commitment to fixed public OpenTimestamps
calendars, retain a pending proof on disk, retrieve later attestations, and verify
a completed proof against an operator-configured local Bitcoin Core node.

This is an operator CLI milestone. It is not yet a scheduled database worker,
desktop Bitcoin package, or change to existing registration API statuses. The
public proof remains experimental. Existing FreeTSA packages are separate.

## Setup and commands

Install `requirements-bitcoin-demo.txt` in the virtual environment. The optional
OTS dependencies are used by both the regtest demo and this public experiment;
they have not been added to the desktop distribution requirements.

```powershell
# Local preparation only. The directory must not exist.
.\.venv\Scripts\python.exe -m clients.bitcoin_timestamp prepare tests/fixtures/timestamp-demo-receipt.json .local/new-ots-evidence

# External submission: nonce-blinded commitment only, to the configured calendars.
.\.venv\Scripts\python.exe -m clients.bitcoin_timestamp submit .local/new-ots-evidence

# External retrieval: run later; do not poll in a tight loop.
.\.venv\Scripts\python.exe -m clients.bitcoin_timestamp upgrade .local/new-ots-evidence

# Local inspection, no network access and no claim of Bitcoin confirmation.
.\.venv\Scripts\python.exe -m clients.bitcoin_timestamp status .local/new-ots-evidence
```

Calendar operations require at least 60 seconds between attempts per folder,
including failed attempts. The cooldown is a client safeguard, not a statement of
provider limits or a global scheduler. Scheduled or concurrent multi-batch use
still needs a shared rate limiter and backoff policy. Each call has bounded
requests and responses, with no redirects or implicit HTTP retries.

Preparation validates the receipt and saves its exact bytes, canonical batch
commitment, and a random nonce. Submission sends SHA-256 of the commitment digest
with that nonce appended, following the standard OTS client construction. It sends
no original file, document name, receipt JSON, or raw metadata. Operators can see
the connecting IP and submitted message. Do not submit confidential real batches
without the appropriate deployment authorization.

The returned standard `commitment.json.ots` can be retained with `commitment.json`
and `receipt.json`. Both documents' exact bytes matter. Completed proofs may be
verified without the original calendar, using validated Bitcoin chain data.
Pending proofs generally still depend on calendar availability for completion.

## Honest states

| Result | Meaning |
| --- | --- |
| prepared_not_submitted | Only local preparation exists |
| pending_bitcoin_anchor | At least one calendar returned a parseable proof; no Bitcoin confirmation established |
| bitcoin_attestation_present_unverified | An OTS proof contains a claimed Bitcoin height; no node verification has passed |
| bitcoin_confirmed_under_configured_node | Proof matched the local configured node's active mainnet chain with at least six confirmations |

The first three states always return `bitcoin_verified: false`. Merely finding an
attestation is not proof that its claimed block exists or is on the accepted chain.
`status` never contacts a node and never promotes stored evidence to verified.

The node verification command also hashes the presented document and checks its
Rootproof receipt before checking the Bitcoin proof:

```powershell
.\.venv\Scripts\python.exe -m clients.bitcoin_timestamp verify PATH_TO_DOCUMENT .local/new-ots-evidence --cookie PATH_TO_BITCOIN_MAINNET_COOKIE
```

RPC defaults to `http://127.0.0.1:8332`; `--rpc-url` permits a different loopback
port. Credentials are read from the explicitly selected cookie file and never
printed. There is no automatic node download, mainnet synchronization, hosted
explorer fallback, or calendar access during this command.

The configured node is a trust prerequisite: it must actually validate Bitcoin
mainnet. Node data cannot be replaced by a header supplied inside the proof.
The verifier rejects regtest/testnet, nodes reporting initial sync, fewer than six
confirmations, inconsistent header hashes, incorrect Merkle roots, and an anchor
that changed active-chain membership during the check. Six confirmations are an
experimental policy, not absolute finality. Later reorgs require re-verification.
The reported Bitcoin block time does not authenticate earlier server receipt
times or give precise wall-clock timing, authorship, or factual truth.

## Persistence and recovery

Each successful response is saved immediately. Immutable `proof-<sha256>.ots`
revisions precede atomic replacement of the current proof. A failed calendar does
not discard successful prior evidence. Repeating `submit` when a current proof
exists returns its status without another submission; `upgrade` retrieves later
attestations. Back up the complete directory. Do not rely on the calendars to
restore a lost receipt or the private nonce.

A directory lock prevents concurrent mutation of one evidence folder. After an
unexpected process termination it may require manual recovery: confirm no process
is using that folder, then remove its empty `.operation-lock` directory. Never
remove an active lock. A leftover `.tmp` file is not a verified proof; retained
revision files and the current proof permit operator recovery.

Calendar URLs are an explicit fixed HTTPS allowlist, independent of evidence
contents. Unknown pending URLs are not contacted. The initial two calendars are
Alice and Bob; two endpoints do not imply two independently owned witnesses or a
quorum. The public service is donation-supported with no SLA assumed here.

## Live synthetic result

The public fixture was submitted successfully and its actual proof retained in
`.local/ots-public-demo`. Initial result: `pending_bitcoin_anchor`,
`bitcoin_verified: false`. This is a public-calendar submission, unlike the earlier
local regtest demonstration. A final mainnet node-verified result is still needed.
No original customer document, private batch, wallet, or payment was used.

## Remaining integration work

Add database-backed jobs and shared rate limits, durable automatic scheduling,
operational monitoring, versioned Bitcoin packages in the UI, and an end-to-end
verification against a synchronized mainnet node. Public-calendar acknowledgement
must never become the customer-visible label "confirmed" by itself.

Protocol sources: [OpenTimestamps](https://opentimestamps.org/),
[official client lifecycle](https://github.com/opentimestamps/opentimestamps-client),
and [official library](https://github.com/opentimestamps/python-opentimestamps).
