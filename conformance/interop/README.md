# AgentTrace interop conformance kit

Test vectors for AgentTrace's two **interop verifiers** — the ones
that judge artifacts AgentTrace did not produce:

- `agenttrace verify-bundle` (`agenttrace/tkb.py`, spec
  `ci/TKB_VERIFY_SPEC.md`) — Tracekit `.tkb` bundles.
- `agenttrace verify-receipt` (`agenttrace/receipts.py`, spec
  `ci/RECEIPT_VERIFY_SPEC.md`) — agent-governance / Nobulex / Acta
  receipts.

A third party implementing either verification can run these
vectors against their own implementation: every vector names the
artifact, the pinned trust file, and the exact verdict (plus, for
negatives, the failure detail / failed check / tampered seq) the
verifier must produce.

## Running the checker

```sh
agenttrace conformance --interop --kit conformance
# or, from a source checkout:
PYTHONPATH=. python -m agenttrace.cli conformance --interop --kit conformance
```

It prints one `PASS`/`FAIL` line per vector and exits 0 only when
all 26 vectors behave as pinned. Plain `agenttrace conformance`
(the format kit) mentions this kit and how to run it.

## Layout

- `vectors.json` — the vector manifest: each vector names its
  verifier, input files, the expected verdict and failure detail,
  and the code/producer that produced the expectation. Its
  `source.artifact_sha256` map pins the SHA-256 of every golden
  and published-negative artifact.
- `bundles/` — Tracekit artifacts: the golden bundles, the
  published negative bundles, and both published trust files.
- `receipts/` — the governance-suite artifacts: three published
  `decision_receipt` receipts, the published two-receipt Acta
  chain, the published canonical-bytes file for vec2, and the
  published-keys trust file.
- `negatives/` — DERIVED negatives only (see below), plus the two
  derived trust variants.
- `generate_negatives.py` — regenerates everything under
  `negatives/` from the golden copies in this kit:
  `python conformance/interop/generate_negatives.py`.

## Vector counts

| verifier | golden | negative | total |
|---|---|---|---|
| verify-bundle | 2 | 13 | 15 |
| verify-receipt | 4 | 7 | 11 |
| **total** | **6** | **20** | **26** |

Bundle negatives: edited record, bad signature, deleted record
(broken run-chain linkage), edited checkpoint body, altered
inclusion proof, wrong manifest hash, unpinned-witness-only,
key used after retire, pinned-log-key mismatch, truncated bundle,
and three UNSUPPORTED format features (v1 format, newer-verifier
requirement, run-set/registry bundle).

Receipt negatives: tampered signature, tampered payload, broken
chain linkage, unpinned key, wrong pinned key, truncated receipt,
unrecognized shape.

## Provenance of the golden artifacts

Every golden artifact is a **byte-identical copy** of a
producer-published artifact — the same copies
`tests/test_tkb.py` and `tests/test_receipts.py` run against,
vendored in `tests/fixtures/`. Nothing here was fabricated as a
"golden". SHA-256 digests (also pinned in `vectors.json`):

### Tracekit (verify-bundle)

Producer: **Cygnux-Labs/Tracekit** —
https://github.com/Cygnux-Labs/Tracekit (MIT), format v2 as
published at **Tracekit 1.8.2, commit
`6aee805b50ac01ecbfbf7ee959ad44cde5c55856`** (per
`ci/TKB_VERIFY_SPEC.md` and the cycle-4 audit,
`~/workspace/proactivity/agenttrace-cycle4/audit-tracekit.md`).
Golden bundles from the repo's `tests/golden/v2/`; their digests
match the hashes pinned in Tracekit's own
`tests/golden/v2/expected.json`. Published negatives from
`tests/golden/negative/` (digests match that directory's
`expected.json`); the v1 bundle from `tests/golden/v1/`.

| file | sha256 |
|---|---|
| `bundles/closed.tkb` | `fb9c9169bc24a82e81a5e7526b3ffd7ec5453454f0330100fd123971bea6b790` |
| `bundles/open.tkb` | `9f428387c61b0a5ea5dfdb991a6b7c4ede6cb722fb781a451a6c136dc1013218` |
| `bundles/trust-v2.json` | `dd13dfc84f8d3f13b70efa4ccd9e479c43e0e5078464cbd252c2c282e6bff699` |
| `bundles/trust-negative.json` | `090951d638b56562abb560215bbf164f4d6cc7630227b97d7cf036050c012883` |
| `bundles/record-edited.tkb` | `8c3626014dd8c409510d585ea30a25aa80d886bf3ade7bd565ece024b5a9f9da` |
| `bundles/record-bad-signature.tkb` | `222c2834252ac4f1c84cf8341906019179333270829238b79c75acb126badc65` |
| `bundles/record-deleted.tkb` | `368d799cc6b86d5a7cabad37cff7a54ff50dd2a16b92916b3e4988122e10eaf2` |
| `bundles/checkpoint-body-edited.tkb` | `5b69e6ef7955d869f2d70fd42021fa68240da372e1a41e825a4e21c0378d98dd` |
| `bundles/proofs-inclusion-altered.tkb` | `64b59e793db08c710d7767379c63920cd53fc8a31b8e7b10a0e33ac7c49fa367` |
| `bundles/manifest-wrong-hash.tkb` | `6db588dde1fab652b0490a19eb05806c6487144e3f629a68c9100286cc9c026f` |
| `bundles/witness-unpinned-only.tkb` | `0efd3ea1b5e73b45b054ad74ff3b96c474b38a8947217706dc49523bed5d0117` |
| `bundles/key-used-after-retire.tkb` | `8e35fa28db97555aae2fe76c3b2ddcdbe45b25b2608383b4bd9d71737db8c0e7` |
| `bundles/v1-demo-run.tkb` | `309d3faeff0cbd8d13c9b6d9a249d7dce94b5697fdbfb85f11bfe7c1214aeb4d` |
| `bundles/manifest-newer-verifier.tkb` | `18dd9b9a0647d386f10d5d01003a05f754a00a249e7ae54f83659f5e128b89c4` |
| `bundles/run-set.tkb` | `cc426b4c9beaa7aab13284b3dc07ed9b99eda24e2b9eb52f2c931b7a595ea6ed` |

### Governance suite (verify-receipt)

Producer: **ScopeBlind/agent-governance-testvectors** —
https://github.com/ScopeBlind/agent-governance-testvectors (the
shared conformance suite for draft-farley-acta-signed-receipts;
nobulex is one of its conformant implementations, and its driver
emits the `decision_receipt` shape), fetched 2026-12-15. Full
per-file mapping is in `tests/fixtures/receipts/SOURCE.md`:
`aps-vec2/3/4.json` are
`aps-gateway-enforcement/2-external-verification|3-state-drift|4-portability/receipt.json`,
and `acta-chain-linked.jsonl` is
`verifier-vectors/chain-link/sequence-linked.jsonl`. The trust
file carries the two published public keys (APS kid
`3iR-H6Xx_3rpt7eNMUVNazSZkUclb_cekBJZZL4mlUs` from
`aps-gateway-enforcement/README.md`; Acta kid
`test:chain-link:ed25519` from
`verifier-vectors/chain-link/index.json`). These are published
TEST keys; they pin the vectors, nothing real.

| file | sha256 |
|---|---|
| `receipts/aps-vec2.json` | `cae2656bbc4f905abfe1322985dccb5013c9080c7c04c8d43d4cc97cca050f4d` |
| `receipts/aps-vec3.json` | `087f49bd03655b58cc8872f62e371052b8ed838fbc08eaee163faf2073142657` |
| `receipts/aps-vec4.json` | `4f5167dd0ebeb3038d02cd1f00debaf49756f62925a7481e598607d8ee7c8007` |
| `receipts/acta-chain-linked.jsonl` | `1af763974c9147b17bc030ac16b078a5ffce1366f00e65e6452eec8fd34b0fea` |
| `receipts/aps-vec2-canonical.txt` | `b7d84a8a164c8aea6d09d27c41ecbf4119dbada80cab4d9b83bfcb51fae119bc` |
| `receipts/trust.json` | `9263c91e58377383bee306656d284428e495217a9c03a4aa015ed1b41e4dc71e` |

## Derived negatives — what they are and are not

Files under `negatives/` are NOT producer artifacts. Each is one
named, mechanical tampering of a golden copy in this kit, made by
`generate_negatives.py` (truncated bundle, truncated receipt,
flipped signature character, changed signed decision, replaced
chain-link digest, two trust variants, one unrecognized-shape
object). They pin the verdict AgentTrace must produce; they make
no interop claim about any producer. The published Tracekit
negatives in `bundles/` are the opposite: Tracekit's own
artifacts, copied byte-for-byte, and are labeled as such in
`vectors.json`.

One honest note on the broken-chain-link receipt vector: the Acta
link sits inside the signed payload, so replacing it is caught by
the **signature** check at receipt 1 — that is the pinned
expectation, stated in the vector's `produced_by`, not hidden
behind a `chain_link` label.

## Coverage gap — stated, not papered over

The **bilateral profile** (receipt shape 1 in
`ci/RECEIPT_VERIFY_SPEC.md`: the Microsoft
agent-governance-toolkit proposal #1249 field list) has **NO
golden vector in this kit**, because no published example receipt
for that shape exists: the AGT proposal is prose, and the Nobulex
SDK's own receipt format differs from the proposal's field list
(see the spec's "Test vectors" section). Shape 1 is implemented
strictly from the proposal text and is round-trip tested with a
fresh key in `tests/test_receipts.py`; this kit makes no
cross-implementation claim for it, exactly as the cycle-5 kit
handled shapes with no published example. The two shapes that DO
have published artifacts — `decision_receipt` and Acta — carry
the golden vectors above.

No private keys are in this kit. The trust files carry only the
producers' published public keys / verifier keys, which travel
out-of-band by design in both trust models.
