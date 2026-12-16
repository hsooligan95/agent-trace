# Rekor checkpoint (signed tree head) verification — spec

## Problem

`ci/REKOR_WITNESS_SPEC.md` declares the gap this closes: Rekor
record verification checked the entry body and the RFC 6962
inclusion proof against the root hash Rekor returned for that
entry, but never verified the **checkpoint** — the signed tree
head that binds that root hash to the log operator's key. An
inclusion proof against an unsigned root hash proves the entry
is in *some* tree whose root Rekor stated; the checkpoint is
what proves the root belongs to *Rekor's* tree, signed by the
log's published key. Without it, a compromised or impersonated
log endpoint could serve a self-consistent fake tree.

## The format, from the live log (fetched 2026-12-15)

Everything below was read off live responses from
`https://rekor.sigstore.dev`, not assumed:

- `GET /api/v1/log/publicKey` returns the log's public key as a
  PEM SubjectPublicKeyInfo. On the public log today it is an
  **ECDSA P-256** key — not Ed25519. (Sigstore's newer logs use
  Ed25519; the verifier dispatches on the key it is given, so
  both work. Any design that hard-codes Ed25519 fails against
  the real log.)
- The log ID is `sha256(SPKI DER)` of that key: the live key
  hashes to `c0d23d6a…`, the production record's `log_id`.
- The entry's `verification.inclusionProof.checkpoint` is a
  C2SP signed note (the sigsum / transparency-dev format):

  ```
  rekor.sigstore.dev - 4550998590437189948
  83921662
  MFvdkGO9mQaK0Et+yLv1wiFAMpOdYyP/ZQU4lxNIf0I=

  — rekor.sigstore.dev wNI9ajBEAiBfaEfk…
  ```

  Body lines: origin (log name + tree ID), tree size, root
  hash in base64; then a blank line; then one or more signature
  lines `— <name> <base64>`. Rekor's body carries **no
  timestamp line** — the checkpoint proves tree state, and its
  freshness is judged by tree size, not by a clock. The parser
  still surfaces extension lines (e.g. a `Timestamp:` line) when
  a log provides them.
- The signature blob decodes to a 4-byte **key hint** — the
  first 4 bytes of the log ID (`c0d23d6a` on the public log) —
  followed by the signature over the note body (the body text
  including its final newline): a DER-encoded ECDSA signature
  for a P-256 key, a raw 64-byte signature for an Ed25519 key.
- `GET /api/v1/log` returns the current tree size, root hash
  and signed tree head (`signedTreeHead`, same signed-note
  format), plus inactive shards. Rekor returns a *current*
  checkpoint with each entry fetch, not the checkpoint from
  integration time — so a record's stored checkpoint and a
  freshly fetched one legitimately differ in tree size.

## Design

`agenttrace/rekor.py` gains, beside the existing witness code:

- `fetch_log_info(*, base_url=..., transport=None) -> dict` —
  `GET /api/v1/log`, parsed JSON, `RekorError` on non-200.
- `fetch_log_public_key(*, base_url=..., transport=None) ->
  str` — `GET /api/v1/log/publicKey`, the PEM text.
- `parse_checkpoint(checkpoint_text) -> dict` — splits a signed
  note into `origin`, `tree_size`, `root_hash` (hex),
  `extensions` (remaining body lines), `timestamp` (from a
  `Timestamp:` extension line, else `None`), the exact signed
  `body` bytes, and `signatures`: `[{name, hint, signature}]`
  with the hint and signature split out of each blob. Raises
  `ValueError` naming the malformation.
- `verify_checkpoint(checkpoint_text, public_key) ->
  (bool, str)` — C2SP signed-note verification. The key may be
  PEM text/bytes, SPKI DER bytes, or a raw 32-byte Ed25519 key.
  The signature whose hint equals the first 4 bytes of
  `sha256(SPKI DER)` of the given key is selected (a note signed
  only by other keys fails as "no signature for this key"), and
  verified over the body: Ed25519 raw, ECDSA with SHA-256 for
  EC keys. The `cryptography` import is lazy and defensive,
  mirroring `anchor._ed25519()` — the signing extra stays
  optional for everything except this check.
- `verify_checkpoint_for_record(record, *, base_url=...,
  transport=None, public_key=None) -> dict` — fetch the
  record's entry live, take the checkpoint embedded in its
  inclusion proof, verify it against the log key (the
  `public_key` argument — PEM or bytes — or fetched live), and
  cross-check that the checkpoint's tree size and root hash
  equal the inclusion proof's. Returns a structured dict:
  `checkpoint_ok`, `checkpoint_detail`, `checkpoint_tree_size`,
  `checkpoint_timestamp`, `checkpoint_root_hash`,
  `proof_tree_size`, `proof_root_hash`.
- `verify_rekor_record_detailed(record, anchors_path, ...) ->
  dict` — the full record check as structured data:
  `ok`, `detail`, `body_ok`, `inclusion_ok`, plus the
  checkpoint fields above. Strict: a checkpoint that is
  missing, unparseable, or wrongly signed makes `ok` False.
- `verify_rekor_record(...)` keeps its `(bool, str)` contract
  and every existing failure message. It additionally runs the
  checkpoint check: a checkpoint that parses and has a
  signature for the log key but fails verification fails the
  record; a checkpoint that cannot be checked at all (absent,
  unparseable, key unfetchable — e.g. a test fake) is noted in
  the success detail instead of failing, so older records and
  fake transports keep their behaviour. Callers wanting the
  strict gate use the detailed form.

The CLI surfacing of the new fields is wired centrally, outside
this spec's file scope.

## Honest limits

- The log key is fetched from the log itself
  (`/api/v1/log/publicKey`) unless the caller pins one. That
  proves internal consistency — the checkpoint is signed by
  the key the endpoint publishes — not that the endpoint is
  Sigstore's. Pinning the key (or its log ID) out-of-band is
  the caller's defence against a fully impersonated endpoint;
  the verifier accepts a pinned key for exactly that reason.
- Rekor's checkpoint has no timestamp, so checkpoint freshness
  is a tree-size comparison, never a clock check.
- Verification is read-only: nothing in this feature submits
  to Rekor.

## Acceptance

Unit tests (`tests/test_rekor_checkpoint.py`) sign synthetic
checkpoints in the exact C2SP format with self-generated EC
P-256 and Ed25519 keys: valid verifies; tampered body, wrong
key, and foreign hint each fail; parsing is checked field by
field. The acceptance gate is the live proof: the production
swarm witness record (log index 4430772253) fetched live, its
inclusion proof and its checkpoint signature both verified
against the live published key.
