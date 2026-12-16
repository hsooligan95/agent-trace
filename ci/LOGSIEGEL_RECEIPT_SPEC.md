# Logsiegel single-entry receipt verification — spec

Status: implemented (`agenttrace/logsiegel.py`,
`agenttrace verify-logsiegel-receipt`). Gate classification:
DIFFERENTIATED (multi-producer verification) — AgentTrace verifies a
receipt produced by a third system, Logsiegel, under a verifier-pinned
key, the same trust shape as its own anchor verification.

## Why this format, and why it is implementable at all

The receipt format is not specified in prose anywhere. It IS specified
precisely — to the byte — by primary sources published by the project:

- `logsiegel/core.py` in the project's own repository (linked from its
  PyPI page), functions `canonical()`, `Logsiegel.checkpoint()`,
  `Logsiegel.receipt()`, and the reference verifier `verify_receipt()`.
  The code at the PyPI 0.2.0 release commit (`ef92e3c`) and at `main`
  (`4bd0ad9`) is identical for every receipt-relevant function.
- `logsiegel/merkle.py` in the same repo: leaf/node hashing and the
  inclusion-proof verification algorithm, stated as RFC 6962 §2.1 /
  RFC 9162 §2.1.3.2.
- Published conformance fixtures, generated from the Python reference:
  `verifier/fixtures/receipts.json` (valid and tampered receipts, the
  log's public key in PEM / SPKI-base64 / raw-hex form, and the
  reference's own verdict for every case) and
  `verifier/fixtures/canonical_vectors.json` (canonical bytes, SHA-256
  and leaf hash for representative values, including unicode).
- An independent second implementation (the project's browser
  verifier, plain JS + WebCrypto) that must agree with the Python
  reference on every fixture — the project states the goal explicitly:
  "the receipt format is specified by the format, not by one codebase."

No hash construction in this spec is guessed: each one is copied from
the sources above and cross-checked against the published fixtures
(AgentTrace's verifier reproduces every fixture verdict; see
`tests/test_logsiegel_receipt.py`).

Sources:
- https://pypi.org/project/logsiegel/ (v0.2.0, read in full)
- https://github.com/logsiegel/logsiegel (repo linked from PyPI)
- https://raw.githubusercontent.com/logsiegel/logsiegel/main/logsiegel/core.py
- https://raw.githubusercontent.com/logsiegel/logsiegel/main/logsiegel/merkle.py
- https://raw.githubusercontent.com/logsiegel/logsiegel/main/verifier/fixtures/receipts.json
- https://raw.githubusercontent.com/logsiegel/logsiegel/main/verifier/fixtures/canonical_vectors.json

## The format (v0)

A receipt is one JSON object:

```json
{
  "v": 0,
  "origin": "<log origin string>",
  "seq": 7,
  "entry": { "...": "the log entry object, including its own seq" },
  "inclusion_proof": ["<64 hex chars>", "..."],
  "checkpoint": {
    "origin": "<same origin>",
    "size": 13,
    "root": "<64 hex chars>",
    "ts": "<ISO-8601 timestamp string>",
    "sig": "<128 hex chars>"
  }
}
```

- `seq` is the entry's 0-based index in the log; `entry.seq` must equal
  it. `checkpoint.size` is the number of entries the checkpoint commits
  to; a covering checkpoint has `size > seq`.
- The entry is an object with (at least) `v`, `seq`, `ts`, `event`,
  `attrs`, `prev`, and optionally `input_hash`, `output_hash`,
  `payload_ref`, `pii`. The verifier does not interpret entry fields
  beyond `seq`; the whole object is what is hashed.

## Canonical form

Every hashed or signed byte string uses Logsiegel's canonical JSON:

```python
json.dumps(obj, sort_keys=True, separators=(",", ":"),
           ensure_ascii=False).encode("utf-8")
```

i.e. keys sorted, no whitespace, non-ASCII emitted as raw UTF-8 (never
`\uXXXX`-escaped). This is NOT RFC 8785 (JCS): it is Python's `json`
serialisation with those exact arguments, and the published canonical
vectors pin its output byte-for-byte. Known limit: a JSON number that
Python parses as a float would be re-serialised in Python's float
format, which other languages may render differently; the reference
implementation has the same property (it is Python), entries in the
fixtures carry integers/strings only, and a receipt whose entry cannot
be reproduced byte-exactly under this rule fails inclusion — it never
verifies by accident.

## Verification steps (in order; first failure names the verdict)

1. **structure** — the file parses as a JSON object; `origin` is a
   string, `seq` a non-negative integer, `entry` an object,
   `inclusion_proof` a list of 64-char hex strings, `checkpoint` an
   object whose `origin` is a string, `size` a positive integer,
   `root` 64 hex chars, `ts` a string, `sig` 128 hex chars. Any
   violation: verdict **MALFORMED** (no cryptographic check is run).
   Note: the Python reference folds some of these into later verdicts;
   AgentTrace follows the project's browser verifier, which rejects
   them at the structure stage — the fixture file itself records this
   deliberate difference (`expect_stage` vs `python_report`).
2. **trust** — a checkpoint key must be pinned by the verifier (see
   Trust model). No pinned key: verdict **UNVERIFIED**. A key is never
   taken from the receipt (receipts carry none) and never from a file
   merely sitting next to the receipt.
3. **checkpoint_signature** — Ed25519 verification of
   `bytes.fromhex(checkpoint.sig)` over
   `canonical({origin, size, root, ts})` (exactly those four checkpoint
   fields) under the pinned key. Failure: **FAILED
   (checkpoint_signature)**.
4. **origin_consistency** — `checkpoint.origin` must equal the
   receipt's top-level `origin`; if the trust file pins an expected
   origin, the receipt's origin must equal that too. Failure:
   **FAILED (origin_consistency)**.
5. **entry_seq_consistency** — `entry.seq` must equal the receipt's
   `seq`. Failure: **FAILED (entry_seq_consistency)**.
6. **inclusion_proof** — the RFC 6962 / RFC 9162 §2.1.3.2 audit-path
   check: leaf = `SHA-256(0x00 || canonical(entry))`; node hashing
   `SHA-256(0x01 || left || right)`; fold the proof at index `seq`
   for a tree of `checkpoint.size` leaves and compare against
   `bytes.fromhex(checkpoint.root)`. `seq >= size` fails here.
   Failure: **FAILED (inclusion_proof)**.

All checks pass: verdict **VERIFIED**.

This construction differs from AgentTrace's own Merkle tree
(`agenttrace/merkle.py`: unprefixed pairwise hashing, odd node
duplicated), so the RFC 6962 machinery is implemented inside
`agenttrace/logsiegel.py` rather than reused — reusing the wrong tree
would silently fail every real receipt.

## Trust model

- The checkpoint public key is an Ed25519 key obtained OUT OF BAND —
  Logsiegel's own documentation says the same ("obtain the key
  out-of-band, not from whoever produced the receipt"; verify against
  an out-of-band copy, "not the copy stored next to the log").
- `agenttrace verify-logsiegel-receipt RECEIPT --trust TRUSTFILE`
  accepts a trust file in any of these forms:
  - a PEM file holding the SubjectPublicKeyInfo public key (the form
    Logsiegel writes as `keys/signing_key.pub`);
  - a bare 64-char hex file: the raw 32-byte Ed25519 public key;
  - a JSON file `{"origin": "<expected origin>", "public_key": "<PEM
    text or 64-char raw hex>"}` — the only form that also pins the
    expected origin.
- Without `--trust`, the command prints UNVERIFIED and exits non-zero:
  the cryptographic checks are not run against any key the receipt's
  presenter supplied, because there is nothing trustworthy to run them
  against. There is no mode in which a receipt verifies against a key
  that arrived with it.

## Verdict semantics

- **VERIFIED** — the entry is included, at position `seq`, in the
  Merkle tree whose root the pinned key signed in this checkpoint.
- **FAILED (<check>)** — the named check failed; the receipt does not
  prove inclusion under the pinned key.
- **MALFORMED** — the file is not shaped like a v0 receipt at all.
- **UNVERIFIED** — no pinned key (or an unusable trust file): nothing
  was checked.

Exit codes: 0 = VERIFIED, 1 = FAILED or UNVERIFIED, 2 = MALFORMED or
usage error (missing file, unparsable trust file).

## Limits — what a VERIFIED receipt does and does not prove

- It proves inclusion of ONE entry in a signed tree: that this exact
  entry object sits at position `seq` in a log whose first
  `checkpoint.size` entries hash to the root the key holder signed.
- It says nothing about the entry's TRUTH: not that the event happened
  as described, not that the entry's timestamp is accurate (timestamps
  are the operator's claims until a checkpoint is co-signed by an
  external witness — Logsiegel documents witness co-signing as
  roadmap, not shipped), and not that the log is COMPLETE (events
  never appended leave no trace; completeness is not a cryptographic
  property, per the project's own threat model).
- It does not protect against the operator: whoever holds the signing
  key can rewrite and re-sign a whole log. A receipt only detects that
  when the verifier pins a key — and ideally a checkpoint — obtained
  before, or independently of, the rewrite. Pinning the key is what
  this command does; distributing checkpoints early is the operator's
  and holder's job.
- Only format v0 (`"v": 0`, the only version the published code emits)
  is defined; a receipt with any other `v` is MALFORMED here rather
  than half-verified.
