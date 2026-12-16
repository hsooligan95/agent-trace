# Spec — in-toto attestation export (DSSE envelope)

Status: approved build (2026-12-15, Cycle 3).
Problem: AgentTrace evidence is readable by assessors who run
AgentTrace. Procurement and supply-chain tooling increasingly speaks
a different dialect: the in-toto Statement format, carried in a DSSE
envelope. This pass exports the record's verification verdict in
that dialect without changing any existing format.
`agenttrace/attest.py` is unrelated — those are statements recorded
IN the record; this module (`agenttrace/intoto.py`) is the EXPORT.

## The Statement

in-toto Statement v1 (`https://in-toto.io/Statement/v1`):

- `subject`: one entry — `name` = the store file's basename,
  `digest.sha256` = the store's current head hash (the last event's
  `hash`; the genesis value for an empty store). The digest names
  the record exactly as it stands, verified or not.
- `predicateType`:
  `https://agenttrace.dev/attestation/verification/v1`
- `predicate`:
  - `chain_ok` — the boolean `store.verify()` returns for the store
    at export time. Nothing else feeds it.
  - `event_count` — events counted by that same verification run.
  - `head` — the head hash (same value as the subject digest).
  - `latest_anchor` — `{event_count, head, key_id, sig_alg}` of the
    newest `kind == "anchor"` entry in the anchor log given to the
    export, or `null` when no anchor log / no anchor entries.
    `sig_alg` defaults to `"hmac"` for v1/v2 entries (they carry no
    `sig_alg` field).
  - `merkle_root` — the latest anchor's `merkle_root` when it
    carries one, else `null`.
  - `verified_at` — UTC ISO timestamp of the export.
  - `verifier` — `"agenttrace"`.

## DSSE wrapping

`wrap_dsse(statement, *, key_path=None, key=None)` produces:

```json
{"payloadType": "application/vnd.in-toto+json",
 "payload": "<base64 of the canonical JSON of the statement>",
 "signatures": [{"keyid": "<ed25519_key_id>", "sig": "<base64>",
                 "public_key": "<base64 raw public key>"}]}
```

- The payload bytes are `store.canonical(statement)` — the same
  canonical JSON the rest of AgentTrace hashes and signs — so the
  envelope payload is byte-reproducible from the statement alone.
- The signature is Ed25519 over the DSSE pre-auth-encoding (PAE):
  `"DSSEv1" SP len(payloadType) SP payloadType SP len(payload) SP
  payload`, lengths as decimal ASCII byte counts, per the DSSE spec.
- `keyid` is `anchor.ed25519_key_id` — first 16 hex of sha256(raw
  public key bytes), the same fingerprint anchor v3 entries use.
- Key resolution: an explicit `key` object, else `key_path`, else
  the default Ed25519 key file (`config.ed25519_key_path()`).
- The signature entry carries `public_key` (mirroring anchor v3
  entries) so `verify_dsse` needs no secret and no key store: it
  checks `keyid` equals the fingerprint of the embedded key — a
  substituted key fails — then verifies the signature over the
  recomputed PAE. An explicit `public_key` argument (key object or
  base64) overrides the embedded one.

## Honesty rules

- `chain_ok` is whatever live verification returns. A broken record
  produces a statement saying `chain_ok: false` — the export never
  repairs, rounds up, or refuses its way to a `true`.
- Ed25519 only. When no Ed25519 key is available, `wrap_dsse`
  raises a `ValueError` stating the statement must be exported
  unsigned. It never falls back to the HMAC signing key — an HMAC
  "DSSE" signature would be unverifiable by the assessor and would
  silently change the trust model. Passing a string (HMAC) key is
  the same error.
- Unsigned output is labelled unsigned: `export_attestation`
  returns `signed: false` in its summary, and an unsigned export is
  the bare Statement JSON — never dressed in an envelope shape.
- The statement asserts the state at `verified_at` only. It is a
  snapshot, not a standing claim about the record's future.

## Tests
Subject digest equals the store head; tampered store yields
`chain_ok: false`; DSSE round-trip with a freshly generated
Ed25519 key verifies; a flipped payload byte fails verification;
the no-key path raises the clean unsigned error; an HMAC string key
is rejected the same way.

## Non-goals
No CLI wiring in this pass (library + tests only); no change to
`attest.py`, the store, anchors, or the evidence pack; no other
predicate types; no key generation (keys come from the existing
anchor machinery).
