# Spec — Asymmetric anchor signatures + public witness log

Status: approved build (2026-12-15, startup-readiness pass).
Problem: anchor signatures are HMAC-SHA256. Verification needs the
shared secret, so an external assessor cannot verify an anchor
without being handed the key that could also forge one. This is the
top technical objection in the pitch kit (OBJECTIONS.md #4).

## Design

### Version 3 anchor entries (Ed25519)
- Same fields as v1/v2, plus: `version: 3`, `sig_alg: "ed25519"`,
  `public_key` (base64 of the raw 32-byte public key), `key_id` =
  first 16 hex of sha256(raw public key bytes) — a fingerprint an
  assessor pins out-of-band.
- `signature` = base64 Ed25519 signature over
  `canonical(_signature_payload(entry))` — the exact payload
  construction the HMAC path already uses.
- v1/v2 entries carry no `sig_alg` and remain HMAC, byte-identical.
  One log may mix v1/v2/v3; `prev_anchor_signature` chaining is
  algorithm-agnostic (it chains on the signature string).

### Verification
- `verify_anchor_log(path, key=None)`: per-entry dispatch.
  Ed25519 entries verify with the embedded public key (and the
  entry's key_id must equal the fingerprint of that key — a swapped
  key fails). HMAC entries require `key`; if absent, verification
  fails with a "needs the signing key" detail (the dashboard maps
  that to its "recorded, not checked" state). No secret is needed
  for an all-Ed25519 log. That proves consistency, not authorship:
  `require_key` authenticates the signer (docs/FORMAT.md §7.4,
  added 2026-12-25).
- `verify_against_anchors(store, anchors, key=None)` — same
  optionality; pass 1 / pass 2 semantics unchanged.
- `anchor_store(..., alg="hmac"|"ed25519", ed25519_key=None)`:
  HMAC default keeps every existing caller byte-identical. Before
  appending, the existing log must verify (with whatever keys the
  log's entries need).

### Keys
- Ed25519 private key: `~/.agenttrace/signing-key-ed25519.pem`
  (PKCS8 PEM, mode 600), via the `cryptography` package — an
  OPTIONAL dependency (`agenttrace[signing]`); the HMAC path stays
  stdlib-only. Import is lazy; a missing package produces one clear
  error line, not a traceback.
- `agenttrace setup` generates the pair alongside the HMAC key and
  prints the public fingerprint (never the private key).
- CLI `anchor --alg auto|hmac|ed25519`: auto = Ed25519 when its key
  file exists, else HMAC.

### Witness log (`agenttrace/witness.py`, `agenttrace witness`)
A second, independent, hash-chained log meant to be PUBLISHED
(public git repo / web page). Each record: the digest
(sha256 of canonical JSON) of one anchor entry, its head,
event_count, key_id, sig_alg, timestamp, and the witness chain's
own prev-hash linkage. If the operator rewrites the private anchor
log, the published witness digests no longer match it.
`verify_witness(anchors_path, witness_path, key=None)` recomputes
both chains and cross-checks every witnessed digest.

## Tests
v3 roundtrip; tampered v3 entry fails; swapped public key fails;
mixed v2+v3 log verifies (with and without the HMAC key — without,
it fails ONLY at the HMAC entry with the needs-key detail);
all-Ed25519 log verifies with no key anywhere; witness chain
roundtrip + tamper; CLI --alg ed25519 end-to-end; setup creates
the Ed25519 key (0600) and prints only the fingerprint.

## Non-goals
No RFC 3161 / OpenTimestamps in this pass (witness log is the
transparency mechanism); no change to v1/v2 bytes, the swarm cron,
or the store format.
