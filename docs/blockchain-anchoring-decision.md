# First blockchain anchor: OpenTimestamps over Bitcoin

## Decision

Use OpenTimestamps (OTS) as Rootproof's first public-blockchain anchoring path.
Keep RFC 3161 evidence as a separate option. Do not create or fund a Polygon
wallet for this milestone. This is a research implementation decision, not a
claim that production Bitcoin anchoring is complete.

| Question | Polygon PoS | Bitcoin via OpenTimestamps |
| --- | --- | --- |
| Submission | Rootproof signs and funds EVM transactions containing commitments, directly or through a contract | Public calendars aggregate submissions and publish Bitcoin commitments |
| Wallet needed by Rootproof | Yes for directly submitting transactions | Not when using public calendars |
| Cost | Variable gas paid in POL; estimate using current network conditions | Public calendars currently advertise free submissions; running our own publisher would incur Bitcoin fees |
| Delay | Polygon documents milestone finality in seconds; Ethereum checkpoints are a separate mechanism | Calendar batching plus Bitcoin confirmation delay; client documentation describes hours, not instant completion |
| Portable proof | We must define transaction inclusion, chain identity, finality, and receipt packaging | Established `.ots` format and independently maintained verification tools |
| Verification trust | A single RPC response or explorer page alone is not independent chain validation | Official Python client uses a local Bitcoin Core node, including pruned nodes; calendar acceptance alone is not a completed proof |
| No-money testing | Public Amoy testnet, chain ID 80002, requires test POL and a wallet | Local Bitcoin regtest; no faucet, public transaction, or valuable coins |
| Main integration burden | Key custody, gas/nonce management, submission and finality handling, custom proof design | Pending proof persistence, upgrades, chain-backed verification, evidence export and retention |

This favors OTS for our first version because Rootproof needs timestamp evidence,
not general smart-contract execution. It reduces wallet and custom-format work.
It does not remove the need for operational monitoring, security review, proof
retention, and dependable access to validated Bitcoin chain information. Free
calendars are not a capacity or availability guarantee.

## Evidence semantics

Anchor SHA-256 of the existing canonical batch commitment, which includes batch
ID, Merkle root, entry count, and construction version. The OTS file begins with
that same file digest and supplies operations leading to a Bitcoin block Merkle
root. Rootproof's existing receipt connects an individual registration to the
batch root. The original document never needs to leave its owner.

One anchor can cover many documents. OTS calendars themselves aggregate many
commitments, so a second Rootproof aggregation tree is optional for the first
demonstration. A history log with consistency checks is separate work; an anchor
does not prove that an operator never published conflicting histories.

Neither chain proves authorship, factual truth, legal admissibility, measurement
accuracy, or the accuracy of earlier database timestamps. Block timestamps are
protocol-constrained chain times, not precise trusted wall-clock readings. A daily
schedule leaves an unanchored interval plus the provider/chain completion delay.
Pending, anchored, and verification-failed states must remain distinct.

## Reproducible local demonstration

Install optional dependencies separately from the application runtime:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-bitcoin-demo.txt
.\.venv\Scripts\python.exe -m clients.bitcoin_regtest --bitcoind .local/bitcoin-tools/bitcoind.exe --output .local/bitcoin-regtest-new
```

Obtain the portable Bitcoin Core Windows binary from the official download site;
the command does not download it automatically. The output directory must be new.
The implementation hard-codes regtest, disables peer connections and listening,
binds authenticated RPC to loopback, uses a fresh isolated data directory, mines
valueless coins, anchors only the public synthetic fixture, and stops its own node
when finished. It never accesses the user's mainnet wallet or existing node data.

Outputs include `document.txt`, `receipt.json`, `commitment.json`,
`commitment.json.ots`, and `result.json`. The local node directory includes a test
wallet and should stay in ignored `.local`, not Git. No evidence package or chain
file can establish independent trust merely by declaring its own root or network.

Executed result: standard OTS proof verified against Bitcoin Core 32.1 regtest at
height 102 with six locally mined confirmations. The unchanged file passed its
Rootproof proof; modified document and modified commitment checks were rejected.
Output: `.local/bitcoin-regtest-demo-2/result.json`.

**This is a real local test-chain transaction, not a public testnet or mainnet
anchor.** Its result explicitly sets `independent_public_anchor` to false. We
control regtest mining, so its confirmations demonstrate mechanics only.

The Windows binary matched the SHA-256 checksum downloaded from Bitcoin Core's
official HTTPS host. Release-signature verification was not performed. No mainnet
key handling was involved. The official OTS CLI currently fails in this Windows
runtime because python-bitcoinlib cannot locate its OpenSSL library. The demo
uses the installed OTS proof library with Bitcoin Core RPC and does not replace
the production verifier or claim that the standard CLI has been fixed.

## Remaining public-anchor milestone

1. Isolate optional OTS dependencies and review maintenance/licensing before
   distributing them in the desktop executable.
2. Add bounded calendar submissions for the batch commitment, persistent pending
   proofs, scheduled upgrades and retry/rate limiting. A submission acknowledgement
   must never be labeled Bitcoin-confirmed.
3. Verify completed proofs against a separately configured Bitcoin Core node and
   define confirmation/reorganization and timing policies. Do not silently replace
   this with trust in Rootproof's API or an explorer.
4. Version the combined Rootproof receipt/commitment/OTS package and expose clear
   status, export, and verification in the UI.
5. Run one synthetic public-calendar submission and retain its completed proof.
   The follow-up lifecycle tool has now saved a real pending submission; completed
   proof and mainnet node verification remain open. See [operator workflow](opentimestamps-workflow.md).
6. Specify retention, availability, backups, independent reproduction, and the
   behavior when a calendar fails before a pending proof can be completed.

## Primary sources

- [OpenTimestamps protocol and free calendars](https://opentimestamps.org/).
- [Official client: node verification, pending proofs, and confirmation delay](https://github.com/opentimestamps/opentimestamps-client).
- [Official server: local regtest support](https://github.com/opentimestamps/opentimestamps-server).
- [OTS library: Bitcoin proof construction](https://github.com/opentimestamps/python-opentimestamps/blob/master/opentimestamps/bitcoin.py).
- [Polygon milestone finality and Ethereum checkpoints](https://docs.polygon.technology/pos/concepts/finality/finality/).
- [Polygon Amoy network](https://polygon.technology/blog/introducing-the-amoy-testnet-for-polygon-pos).
- [Polygon test POL request process](https://support.polygon.technology/support/solutions/articles/82000906072-how-can-i-get-test-tokens-).
- [Bitcoin Core portable downloads and verification](https://bitcoincore.org/en/download/).
