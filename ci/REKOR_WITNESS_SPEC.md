# Public transparency-log witness (Rekor) — spec

## Problem

The local witness log only helps if the operator publishes it and
someone keeps the copy. A public transparency log — Sigstore's
Rekor, watched by independent monitors — is a witness the operator
does not control at all: once an anchor is in it, rewriting history
means contradicting a public, append-only log.

## Design

`agenttrace/rekor.py` speaks the Rekor v1 REST API
(`https://rekor.sigstore.dev` by default; `--url` for another
instance):

- **Submit** — the anchor entry already carries everything a
  `rekord` v0.0.1 entry needs: the artifact is the canonical bytes
  of the anchor's signed payload, and the signature is the anchor's
  own Ed25519 signature over exactly those bytes. Submission needs
  NO private key and works for any existing v3 anchor. HMAC anchors
  cannot be submitted (Rekor needs a public-key signature) and are
  refused with that reason.
- **Record** — the response (entry UUID, log index, log ID,
  integrated time, inclusion proof, checkpoint) is appended to the
  witness log as a `rekor` record in the same hash chain as local
  witness records, carrying the anchor digest it publishes.
- **Verify** — anyone can fetch the entry by UUID and check,
  offline of any trust in us: the fetched body binds to the same
  anchor payload, and the RFC 6962 inclusion proof folds the leaf
  hash `sha256(0x00 || body)` up to the returned root hash.
  `verify_inclusion_proof()` implements RFC 6962 §2.1.1 in stdlib
  and is tested against locally built RFC 6962 trees.
  **Observed on the live public log (2026-12-15):** Rekor stores
  the integrated entry in canonical hashed form — the body's
  `spec.data` carries `hash: {algorithm: sha256, value:
  sha256(artifact)}` INSTEAD of the submitted `content`. The
  verifier accepts either form (content verbatim, or its digest)
  and rejects a digest for different data. First live round trip:
  the production swarm anchor (1,956 events) sits at log index
  4430772253 and its inclusion proof verifies against the live
  tree.

All HTTP goes through an injectable transport so tests run against
a fake implementing the documented API shapes; no test touches the
network.

## Surface

- `publish_anchor(anchors_path, witness_path, key=None, *,
  base_url=..., transport=None) -> dict` — witness the latest
  anchor on Rekor and append the record.
- `fetch_entry(uuid, *, base_url=..., transport=None) -> dict`.
- `verify_rekor_record(record, *, base_url=..., transport=None)
  -> (bool, str)` — fetch + body-digest + inclusion-proof check.
- CLI: `agenttrace witness --rekor` publishes;
  `agenttrace witness --check-rekor` verifies every rekor record
  in the witness log against the live log.

## Honest limits

- Publishing is a network call to a third-party public log; the
  entry (the anchor payload: head hash, counts, public key) becomes
  public permanently. That publicity is the point, and the CLI
  says so before submitting.
- Checkpoint (signed tree head) signature verification against
  Rekor's published log key is NOT implemented; verification here
  covers the inclusion proof against the root hash Rekor returns
  for that entry. The gap is declared, not hidden.
- Live-log acceptance depends on the operator's Rekor instance
  policy for `rekord` entries; the client targets the documented
  v1 API and reports server rejections verbatim.
