# Spec — Tracekit .tkb bundle verification (assessor-boundary interop)

Status: approved build (2026-12-15, Cycle 4).
Problem: AgentTrace records what its own producers did. Assessors
also meet records AgentTrace did not produce — in particular
Tracekit (github.com/Cygnux-Labs/Tracekit), the closest peer on the
audit axis, whose `.tkb` bundles are offline-verifiable under a
pinned trust config. This pass teaches AgentTrace to VERIFY a
Tracekit bundle and emit a verdict in AgentTrace's own semantics.
It is verification only: no Tracekit event is imported, merged, or
re-chained into an AgentTrace store. Tracekit records are salted
commitments, not content, so there is nothing honest to import —
the only thing that can enter an AgentTrace record is an
attestation ABOUT the verification (see "Verdict attestation").

Format baseline: Tracekit format v2 as published at Tracekit
1.8.2 (commit 6aee805b50ac01ecbfbf7ee959ad44cde5c55856), the
Format-v2 wiki spec, and the normative golden / conformance
artifacts in Tracekit's `tests/golden/` and `tests/vectors/`.
Acceptance artifacts are Tracekit's own published bundles, byte-
identical to the hashes in its `tests/golden/v2/expected.json`.

## What is verified (the subset)

Container:
- A `.tkb` is a ZIP. Entry names must be relative, non-traversing,
  non-duplicated. `manifest.json` must parse as strict JSON
  (duplicate keys rejected) with `format == "tracekit.bundle.v2"`.
- The manifest is an index, never trusted: every listed file must
  be present with a matching SHA-256, and no unlisted file may be
  present (other than `manifest.json` itself).
- `verifier_min_version` greater than this verifier's baseline
  (1.8.2) is UNSUPPORTED, never FAILED — formats only grow.

Records (`runs/<id>.jsonl`, `keys/records.jsonl`):
- Each record is `{v: 2, event, hash, alg, kid, sig}` with exactly
  those keys. `hash` must recompute as
  `sha256:` + SHA-256 of the RFC 8785 (JCS) canonicalisation of
  `event`. A mismatch is TAMPERED at that record's `seq`.
- `sig` is Ed25519 over the JCS signature message
  `{alg, kid, log_id, seq, prev_hash, tenant, run_id, run_seq,
  run_prev_hash, hash, t: "tracekit.record.v2"}` under the record's
  declared key. A signature that does not verify is TAMPERED at
  that record's `seq`.
- Run chain: within each run file, `run_seq` is contiguous from 0
  and `run_prev_hash` links each record to the previous record's
  hash (zero hash at `run_seq` 0); tenant/run_id are constant; the
  first record is `run.registered` (except the `tracekit/signer`
  run); no record follows `run.final`; global `seq` strictly
  increases. A break is TAMPERED at the record where it breaks.
- Global `prev_hash` is checked wherever the predecessor record
  is itself in the bundle (e.g. the seq-0 key record precedes the
  first run record). A single-run bundle does not carry the other
  runs' records, so a `prev_hash` pointing outside the bundle is
  not, by itself, a failure — the same scoping Tracekit's own
  verifier applies.

Keys (the pinned-trust chain for record keys):
- Record keys are declared by `signer.epoch` records in
  `keys/records.jsonl` (`kid` = `sha256:` + SHA-256 of the SPKI
  DER; the SPKI must hash to the declared kid and be Ed25519) and
  retired by `key.retire` records (`last_seq`). A record signed
  under a key outside its declared validity window, or under a
  kid no included epoch declares, FAILS — the bundle's say-so is
  not enough on its own (see below for what anchors the epoch).
- Key records are themselves records: hash, signature, chain, and
  Merkle inclusion are all checked like any other record.

Checkpoint (`checkpoints/<size>.note`, C2SP signed note):
- The note text is `origin \n tree_size \n base64(root) \n`,
  followed by signature lines. The log's line is Ed25519
  (key type 0x01) over the note text, keyed by
  `SHA-256(name \n type_byte || public_key)[:4]`.
- The note must be signed by a log key PINNED in the trust file
  whose name equals the origin; `tree_size` must equal
  `proofs/records.json`'s `tree_size`.
- Witness cosignatures are C2SP tlog-cosignatures (type 0x04):
  8-byte big-endian timestamp + Ed25519 over
  `"cosignature/v1\ntime <ts>\n" + note_text`. A pinned witness
  whose cosignature does not verify FAILS the bundle; unpinned
  witness lines are ignored. The number of verified pinned
  cosignatures must meet the trust file's `witnesses_required`.
  `witnesses_required` must be a non-negative integer: a negative
  value is a trust-config input error (the verifier refuses the
  config), never a trivially satisfied quorum (decided 2026-12-23,
  backlog O01).

Merkle inclusion (`proofs/records.json`):
- RFC 6962 / RFC 9162 tree over the log: leaf hash =
  SHA-256(0x00 || record_hash_bytes), interior =
  SHA-256(0x01 || left || right) — NOT AgentTrace's own Merkle
  construction (Bitcoin-style odd-node duplication in
  `agenttrace/merkle.py`), so `tkb.py` carries its own RFC 9162
  inclusion verifier; the two are never mixed.
- Inclusion is verified for every key record and for the first
  and last record of each run — exactly the proofs a bundle
  carries. A proof that does not reach the checkpoint root
  FAILS, naming the record's `seq`.

## Pinned trust model

`--trust TRUSTFILE` is REQUIRED; there is no trust-free mode.
The trust file is Tracekit's own shape:

```json
{"logs": ["<name>+<hex8>+<base64(type || public key)>", ...],
 "witnesses": [{"vkey": "<vkey>", "class": "customer|operator|..."}],
 "algs": ["ed25519"],
 "witnesses_required": 1,
 "record_keys": ["<base64 SPKI DER>", ...]        // optional, ours
}
```

- Log and witness keys come ONLY from the trust file, obtained
  out-of-band. A key that appears only inside the bundle is never
  trusted for the checkpoint: if no pinned log key signed the
  note, the verdict is FAILED, however valid the bundle's internal
  signatures are.
- Record keys are anchored indirectly, the way Tracekit's own
  verifier anchors them: an epoch record counts only if it is
  included in the Merkle tree whose root the PINNED log key
  signed. The optional `record_keys` pin narrows this further:
  when present, only those SPKIs may sign records.
- `algs` is an allow-list; a record or key using an algorithm the
  trust file does not allow FAILS.
- A missing, unreadable, or malformed trust file is a usage
  error (exit 2), not a verdict: nothing was checked.

## Verdict semantics

- `VERIFIED` — every check in the subset passed. If the run has
  no `run.final`, the verdict is still VERIFIED and the detail
  says so ("open run, verified to head run_seq N"). Signed
  `capture.gap` records are counted and named in the detail; a
  VERIFIED bundle with gaps says `VERIFIED (with N signed gap
  record(s))` in the detail line.
- `TAMPERED at record <seq>` — a record's hash does not
  recompute, its signature does not verify, or a chain link
  breaks at it. Exit 1.
- `FAILED` — any other check failure: manifest hash mismatch,
  checkpoint signature / tree-size failure, witness quorum not
  met, inclusion proof failure, key-window violation, unknown
  kid. The failing check and record (where applicable) are
  named. Exit 1.
- `UNSUPPORTED` — the bundle (or the trust file) uses a format
  feature outside the verified subset (below). An honest
  UNSUPPORTED beats a guessed pass. Exit 3.
- Not a readable ZIP / no manifest: FAILED with detail
  "not a readable bundle". Exit 1 (2 when the bundle path itself
  cannot be read at all).
- Exit 0 only for VERIFIED; 2 for usage errors (missing trust
  file, missing arguments, unreadable trust).

VERIFIED means only: the records in this bundle are byte-for-byte
the records the signer signed, chained and checkpointed as
claimed, under keys anchored to the pinned trust config. It does
NOT mean every action was captured, that a tool result is true,
or that the signer was out of the agent's reach. The bundle's
recorded signer isolation grade (`signer_isolation` on
`run.registered`, e.g. `same-user`) is reported verbatim in the
verdict detail; with `same-user`, the CLI prints the same honesty
line Tracekit prints: this is not proof against the agent.

## Explicitly NOT verified (→ UNSUPPORTED when load-bearing)

- Bundle formats other than `tracekit.bundle.v2` (v1 bundles:
  UNSUPPORTED).
- Run-set / registry bundles (any `registry/` section): the
  registry tree and its cosigned run-set proof are not verified.
- Multi-part run files (`runs/<id>/part-NNNN.jsonl`).
- Hybrid SLH-DSA-SHA2-128s checkpoint lines, when the trust file
  PINS a hybrid (type 0xff) log key: the note then requires a
  signature this verifier cannot check. (An unpinned hybrid line
  is ignored, like any unpinned line.)
- Key records whose declared keys carry a `cert` (Tracekit key
  certificates): certificate chains are not verified.
- Rekor anchors (`rekor/<size>.json`) and RFC 3161 tokens
  (`tsa/<size>.tsr`) inside the bundle: carried, named in the
  detail as present-but-not-verified, never load-bearing for the
  verdict. AgentTrace's own Rekor verification (rekor.py) speaks
  for AgentTrace anchors, not for Tracekit's anchor construction.
- Policy snapshots (`policies/*.json`), policy semantics,
  approvals semantics, evidence tiers, and record schema
  validation beyond the structural fields the checks above read:
  a record whose signature and chain verify is VERIFIED even if
  this verifier has no opinion about its payload's meaning.

## Verdict attestation (optional)

`agenttrace verify-bundle FILE --trust T --record --store S`
appends the verdict to an AgentTrace store as an ordinary chained
event (`type: "tkb_verdict"`, the attest.py / verdict.py pattern):
bundle SHA-256, verdict, detail, counts, checkpoint origin and
tree size. It is signed at the store's next anchor like any other
event. The Tracekit records themselves never enter the store.

## Tests
Golden positives (closed + open, from Tracekit's published
golden set, hashes pinned in the test); conformance negatives
from the same published set (manifest hash, edited record, bad
signature, edited checkpoint body, altered inclusion proof,
unpinned-witness-only, deleted record, key used after retire)
each yielding the FAILED / TAMPERED verdict naming the check or
record; a wrong-log-key trust file never yields VERIFIED; v1,
newer-verifier, and run-set bundles yield UNSUPPORTED; a locally
mutated copy of the golden bundle (one record byte flipped,
manifest repaired) yields TAMPERED naming the record — that copy
is a tamper fixture only, never an interop claim.

## Non-goals
No import or merge of Tracekit events; no .tkb writing; no v1
support; no Rekor/TSA verification for Tracekit anchors; no
policy/approval/gap semantics beyond counting signed gaps; no
changes to the store, anchors, or any existing verifier.
