# AgentTrace record format — canonical specification

Status: canonical (Cycle 5, 2026-12-15). This document describes
the format **as the code implements it** (`agenttrace/store.py`,
`schema.py`, `anchor.py`, `merkle.py`, `witness.py`). Where any
other document and this one disagree, this one follows the code —
and the disagreement is a bug in the other document. Conformance
vectors derived from a real record, with a runnable checker, live
in [`conformance/`](../conformance/README.md):
`agenttrace conformance --kit conformance`.

The record is three files, each JSONL (UTF-8, one JSON object per
line, blank lines ignored):

| File | Contents |
|---|---|
| store | the hash-chained event log (§2–§3) |
| anchor log | signed chain heads (§4) |
| witness log | published anchor digests (§6) |

All hashes are SHA-256, written as 64 lowercase hex characters,
unless a field says otherwise (Ed25519 signatures and public keys
are base64, §4.3).

## 1. Canonical form (read this first)

Every hash and signature in the format is computed over the
**canonical form** of a JSON object:

```
canonical(obj) = json.dumps(obj, sort_keys=True, separators=(",", ":"))
```

encoded as UTF-8 — i.e. object keys sorted, no whitespace, Python's
default string escaping (`ensure_ascii=True`: non-ASCII characters
are written as `\uXXXX` escapes).

**This is NOT RFC 8785 (JCS).** It agrees with JCS on plain ASCII
string/integer data and diverges elsewhere: key sorting is by
Unicode code point, not UTF-16 code unit; non-ASCII is escaped
rather than emitted raw; numbers use Python's `repr` formatting
(`1e-07`, not JCS `1e-7`). An implementation that canonicalizes
with JCS will produce different hashes for events containing
floats, non-ASCII keys, or control characters, and will fail
verification against a conforming store. (AgentTrace's *receipt*
verifier for other systems' formats, `agenttrace/receipts.py`,
does use true JCS — that is a different format and the two are
never mixed.)

Two consequences implementers must not miss:

- The bytes of a store **line** are not the canonical form. The
  writer emits lines with `json.dumps(entry)` (default separators,
  spaces after `:` and `,`). Verifiers MUST parse each line as JSON
  and re-canonicalize; hashing raw line bytes is wrong.
- Field order in a line carries no meaning. `seq` order (§3) is
  the only ordering.

## 2. The event record

An event is a JSON object. Before storage it carries the core
fields; the store assigns three more on append. Validation
(`schema.validate_event`) rejects anything else loudly — there is
no silent coercion.

Core fields (all required, types exact):

| Field | Type | Meaning |
|---|---|---|
| `schema_version` | string | `"1"` — the only supported version |
| `trace_id` | string | the trace this event belongs to |
| `ts` | string | producer timestamp (ISO 8601 in practice; the schema checks only that it is a string) |
| `source` | string | producing system |
| `agent` | string | producing agent within the source |
| `type` | string | event type (producer-defined) |
| `kind` | string | one of `event`, `decision_record`, `rationale_annotation` |
| `payload` | object | the event body (producer-defined) |

Optional fields (type-checked when present, omitted entirely when
absent — never null): `instance` (string; producing process
instance of a source), `drop_id` (string; drop-file line identity).

Store-assigned fields (required on every stored event):

| Field | Type | Meaning |
|---|---|---|
| `seq` | integer | 1-based position in the store (§3). A JSON boolean is NOT a valid `seq`. |
| `prev_hash` | string | the previous event's `hash`; the genesis value at seq 1 |
| `hash` | string | this event's hash (§3) |

An event whose `schema_version` is not `"1"` MUST be refused with
an unsupported-version error at both ingest and verification —
never skipped, never misread. Unknown *additional* fields are not
rejected by the v1 validator; they are covered by the event hash
like everything else, so they cannot be altered silently.

`kind` semantics are part of the format: `decision_record` is
reserved for records emitted by the code branch that made a
computed decision, at decision time; anything an LLM narrates
about its own reasoning is at most a `rationale_annotation`.

## 3. The hash chain

- Genesis: `prev_hash` at seq 1 is `"0"` × 64.
- Event hash: `hash = sha256_hex(canonical(event))` where `event`
  is the stored event **including** `seq` and `prev_hash` and
  **excluding** only the `hash` field itself.
- Linkage: event *n*'s `prev_hash` equals event *n−1*'s `hash`.
- Head: the store's head is the last event's `hash`; the store
  head triple is `(sorted distinct trace_ids, event_count, head)`.

### 3.1 Chain verification — checks, in order

`store.verify` walks the file top to bottom, numbering non-blank
lines from 1. For each line, in this order:

1. **Schema gate** — the parsed event must validate as a stored
   event (§2). An unsupported `schema_version` raises; it is not
   reported as an ordinary chain break.
2. **Sequence** — the event's `seq` must equal its line position.
   Failure verdict detail: `seq discontinuity: position <i> holds
   seq <s>`; `broken_seq` is the `seq` value found on that line.
3. **Linkage** — `prev_hash` must equal the running head (genesis
   at position 1). Failure: `prev_hash does not match the previous
   event's hash`; `broken_seq` is that event's `seq`.
4. **Hash** — the recomputed event hash must equal the stored
   `hash`. Failure: `hash mismatch: stored event content was
   altered`; `broken_seq` is that event's `seq`.

The walk stops at the first failure. Success verdict: `ok` with
the event count and detail `chain intact`.

What this proves — and only this: the file is internally
consistent and no event was edited, deleted, or reordered without
breaking a named link. It does NOT prove provenance: anyone who
can write the file can rewrite it wholesale and recompute every
hash. Provenance is the anchor log's job (§4, §5). Appending to a
store whose chain does not verify is refused by conforming
writers for exactly this reason.

## 4. Anchor entries

An anchor commits a store head to a log outside the store. The
anchor log is JSONL and holds two kinds of lines: anchor entries
(`"kind": "anchor"`) and failure records
(`"kind": "anchor_verification_failure"`, §4.4). Non-anchor lines
are skipped by anchor verification and do not participate in the
log's chaining.

### 4.1 Fields

| Field | Type | Notes |
|---|---|---|
| `kind` | string | `"anchor"` |
| `version` | integer | 1, 2, or 3 (§4.2) |
| `event_count` | integer | store event count at anchor time |
| `head` | string | store head hash at anchor time |
| `anchored_at` | string | ISO 8601 UTC, seconds precision |
| `environment` | string | producer-declared environment (may be `""`) |
| `prev_anchor_signature` | string \| null | the previous **anchor** entry's `signature`; null for the first anchor |
| `key_id` | string | signing-key fingerprint (§4.2/§4.3) |
| `merkle_root` | string | Merkle root over the store's event hashes (§5). Present in every entry the current code writes for a non-empty store; entries written before the Merkle commitment existed may omit it, and verifiers MUST NOT require it. |
| `trace_id` | string | single-trace entries only |
| `trace_ids` | array of string | multi-trace entries only; sorted |
| `sig_alg` | string | `"ed25519"` — version 3 entries only |
| `public_key` | string | base64 raw Ed25519 public key — version 3 only |
| `signature` | string | hex (HMAC) or base64 (Ed25519) |
| `tsa` | object | optional RFC 3161 timestamp of the signature; self-authenticating and **excluded** from the signed payload |

The signed payload is the entry with `signature` and `tsa`
removed, in canonical form (§1). An anchor signs its own
`prev_anchor_signature`, so the log is itself a chain: editing or
deleting a past anchor breaks every later signature check.

### 4.2 Versions 1–2: HMAC-SHA256

- `version` 1 = single-trace (`trace_id`); 2 = multi-trace
  (`trace_ids`). Both sign identically.
- `signature = hex(HMAC-SHA256(key, canonical(signed payload)))`.
- The key is a shared secret held outside the record
  (environment variable or a local key file; minimum 16
  characters). It never appears in the store, the anchor log, or
  this format's outputs.
- `key_id = sha256_hex(UTF-8(key))[:16]` — a fingerprint that
  names WHICH key signed, and nothing more.

### 4.3 Version 3: Ed25519

- `version` 3, either scope: `trace_id` for a single-trace store,
  `trace_ids` otherwise.
- `sig_alg` is `"ed25519"`; `public_key` is the base64 encoding of
  the raw 32-byte public key and travels in the entry, so anyone
  can verify with no shared secret.
- `signature` is the base64 Ed25519 signature over the canonical
  signed-payload bytes.
- `key_id = sha256_hex(raw public key bytes)[:16]`. A verifier
  MUST recompute this fingerprint from the entry's `public_key`
  and reject the entry if it differs from the recorded `key_id`
  (that check is what makes a substituted key detectable before
  the signature check). An assessor pins the expected `key_id`
  out-of-band; a self-consistent entry under an attacker's key
  verifies cryptographically and is still not the operator's key.

### 4.4 Failure records

`{"kind": "anchor_verification_failure", "at", "detail",
"last_good_anchor"}` — an unsigned operational record appended
when anchored verification fails. It carries no signature, is
skipped by anchor verification, and exists so a streak of failures
is itself part of the record.

## 5. Merkle tree and inclusion proofs

Anchors commit a Merkle root over the store's event hashes so one
event can be proven against a signed anchor without disclosing
the rest of the record.

- Leaves: the events' `hash` values (hex strings), in seq order.
- Parent: `sha256(bytes_from_hex(left) ‖ bytes_from_hex(right))`,
  hex-encoded.
- An odd last node at a level is **duplicated** (paired with
  itself) — Bitcoin-style; this is AgentTrace's own construction,
  NOT the RFC 6962/9162 tree used by transparency logs.
- The root of a single-leaf tree is the leaf itself. A tree over
  zero events is undefined (an error, not an empty root).

A proof is a JSON object:
`{"leaf_index" (0-based), "leaf_hash", "siblings":
[{"side": "left"|"right", "hash"}], "root", "leaf_count"}`.
Verification folds the leaf upward — `side: "right"` means the
sibling is the right input to the parent hash, `"left"` the
reverse — and succeeds iff the fold reaches `root`. A proof is
only as strong as the root's provenance: the root a verifier
trusts is the one inside a verified anchor (§4), never a root the
prover supplies alongside the proof.

## 6. The witness log

The witness log is the anchor log's public counter: a hash-chained
JSONL meant to be published where the operator cannot quietly
rewrite it. Each record carries the digest of one anchor entry.

`witness` record fields: `kind` (`"witness"`), `witnessed_at`
(ISO 8601 UTC, seconds), `anchor_digest`, `head`, `event_count`,
`key_id`, `sig_alg` (the anchor's, defaulting to `"hmac"` when the
anchor predates the field), `prev_witness_hash` (null for the
first record), `witness_hash`.

- `anchor_digest = sha256_hex(canonical(anchor entry))` over the
  **complete** entry, signature included.
- `witness_hash = sha256_hex(canonical(record minus witness_hash))`.
- `rekor` records (Sigstore Rekor publication of an anchor, see
  `agenttrace/rekor.py`) share this log and this chain, with
  `kind: "rekor"` and additional fields (`rekor_uuid`, `log_index`,
  `log_id`, `integrated_time`, `inclusion_proof`) in place of none
  of the above — the chaining fields are identical.

Witness verification, in order: (1) the witness chain itself —
each record's `prev_witness_hash` equals the previous record's
`witness_hash`, and each `witness_hash` recomputes; (2) the anchor
log verifies (§7.1); (3) every record's `anchor_digest` still
equals the digest of some anchor entry in the log. An empty
witness log does not verify.

## 7. Verification semantics

### 7.1 Anchor-log verification — checks, in order

`anchor.verify_anchor_log` walks anchor entries in file order
(skipping non-anchor lines), tracking the previous anchor's
signature:

1. **Log chaining** — the entry's `prev_anchor_signature` must
   equal the previous anchor entry's `signature` (null for the
   first). Failure: `anchor #<i> does not chain to the previous
   anchor (an earlier anchor was edited or deleted)`, where `<i>`
   is the entry's 1-based position among all entries in the log
   (failure records included in the numbering).
2. **Per-algorithm signature check** —
   - Ed25519 entries: `key_id` must equal the fingerprint of the
     entry's own `public_key` (failure: `anchor #<i> key_id does
     not match its public key`), then the signature must verify
     over the signed payload (failure: `anchor #<i> signature
     mismatch`).
   - HMAC entries: verification requires the signing key; without
     it, verification stops at the first HMAC entry with `anchor
     #<i> is HMAC-signed and needs the signing key to verify`. The
     entry's `key_id` must equal the key's fingerprint (failure:
     `anchor #<i> was signed under a different key`), then the
     HMAC must match under a constant-time comparison (failure:
     `anchor #<i> signature mismatch`).

Success: `ok` with the count of anchors checked and the last good
anchor.

### 7.2 Anchored store verification — checks, in order

`anchor.verify_against_anchors` is the strict verdict on a store:

1. **Chain** (§3.1). A broken chain fails here: `chain broken at
   seq <s>: <detail>`.
2. **Anchor log** (§7.1). Failure is reported prefixed
   `anchor log: `.
3. **Exact match** — some anchor whose scope equals the store's
   trace-id set, with `head` and `event_count` equal to the
   store's, verifies the store. The scan covers the whole log and
   the first exact match in file order is the one reported.
4. **Extension** — otherwise, if the store's first
   `event_count`-of-some-anchor events reproduce that anchor's
   head and scope (checked newest anchor first), the verdict is
   failure: `store extends the anchored head by <n> event(s); the
   extension is not anchored yet`. An extension is never reported
   as verified.
5. **No match** — failure: `no anchor matches this store's head
   (…): the history was rewritten or never anchored`. This is the
   verdict a wholesale-rechained rewrite (§3.1) receives.

Empty-store special case: with no anchors, an empty store verifies
(`record is empty — no events yet, nothing anchored`); with
anchors present, it fails — the signed-for history is gone.

### 7.3 Verdicts and exit codes

Verification results are `(ok: bool, detail: string)` pairs —
`VerifyResult` (chain; also `count` and `broken_seq`) and
`AnchorResult` (also `anchors_checked`, `last_good_anchor`). There
is no partial-credit verdict: any failed check in §§3.1/7.1/7.2 is
a failure of the whole verification.

CLI surface (`agenttrace verify`): exit 0 = chain intact and, when
an anchor log is given, head anchored; exit 1 = chain broken or
anchored verification failed; exit 2 = anchored verification
could not be performed (e.g. an HMAC anchor log and no signing key
available). An unsupported schema version surfaces as a schema
error, exit 2.

## 8. Honest limits

Verification under this format proves: the events are
byte-identical (after canonical re-serialization) to the events
that were chained; the head at anchor time is the head the key
holder signed; witnessed anchor digests match a published log the
operator does not control. It does NOT prove the underlying
actions happened, that payload contents are true, that capture was
complete (a producer can omit actions entirely), or that an
Ed25519 key holder is organizationally independent of the agent
whose work is recorded — with same-user key custody, the agent
could in principle reach the key. Completeness and independence
are operational claims; this format carries the cryptographic
ones, and says so.
