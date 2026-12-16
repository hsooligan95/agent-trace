# Crypto-shredded erasure — spec and adversarial review

Status: spec + adversarial review written BEFORE code, per the
roadmap's rule for this item ("it touches the record format, so it
gets a full spec and adversarial review before code"). Implementation:
`agenttrace/erasure.py`. This document is the contract the code is
tested against.

## Problem

GDPR Art. 17 gives a data subject the right to erasure. An
append-only, hash-chained audit record cannot delete an event
without breaking the chain — and breaking the chain destroys the
record's value for everyone else in it. The standard resolution is
crypto-shredding: encrypt a subject's data under a per-subject key
at capture time; erasure destroys the key. The ciphertext stays, the
chain still verifies, and the content is computationally
unrecoverable.

## Design

### Capture (opt-in, per event)

`append_subject_event(store, event, subject_id, keyring_path)`:

1. The event's payload is replaced by an envelope BEFORE the event
   enters the store:
   `{"__enc": "v1", "subject_ref": <hex>, "nonce": <b64>,
   "ct": <b64>}` where the plaintext is the canonical JSON of the
   original payload, encrypted with AES-256-GCM under the subject's
   key (the `cryptography` package — same optional dependency as
   Ed25519 signing).
2. `subject_ref` is `sha256("agenttrace-subject:" + subject_id)` —
   the store never holds the subject identifier itself, only a
   one-way reference. (This also keeps the capture-time redactor
   from mangling the envelope: base64 ciphertext contains none of
   the separator characters its patterns need.)
3. The keyring is a JSON file OUTSIDE the store (operator-held,
   mode 600): `{subject_id: base64 key}`. Keys are 32 random bytes
   from `generate_subject_key()`. Losing the keyring is losing the
   data — by design; the spec says so wherever the keyring is
   mentioned.

### Read

`decrypt_event(event, keyring) -> event` returns a copy with the
payload restored (in memory only; nothing is written back).
`decrypt_events` maps it over a list. An envelope whose subject has
no key raises `KeyUnavailable` — after erasure, that is the
expected, permanent state.

### Erasure

`erase_subject(store, keyring_path, subject_id) -> receipt event`:

1. Verify the chain first; refuse to touch a broken record.
2. Count the subject's encrypted events (envelopes whose
   `subject_ref` matches). If zero, refuse — a receipt claiming an
   erasure that shredded nothing would be a false statement in the
   record. (Plaintext events are out of scope; see Limits.)
3. Compute `key_fingerprint = sha256(key)[:16]` — recorded so the
   receipt proves WHICH key died without revealing anything about
   it — then remove the subject from the keyring file (rewritten
   atomically, still mode 600).
4. Append an `erasure_receipt` event (trace_id "attest", an
   ordinary chained event, signed at the next anchor) carrying:
   subject_ref, events_shredded, key_fingerprint, method
   ("crypto-shredding: per-subject AES-256-GCM key destroyed"),
   erased_at. The receipt deliberately carries NO subject
   identifier and NO payload content.

### CLI

- `agenttrace erase keygen --keyring K --subject S` — create the
  keyring if needed and add a fresh subject key (refuses to
  overwrite an existing subject key: replacing a key would orphan
  that subject's earlier events).
- `agenttrace erase shred --store S --keyring K --subject S
  --confirm` — perform the erasure. `--confirm` is required:
  destruction is irreversible and must never happen on a bare
  command name.

## Adversarial review

Attacker models: (a) someone with the store file only; (b) someone
with store + receipt; (c) the operator's future self under legal
compulsion; (d) a bug in this module.

1. **Chain forgery via envelope.** The envelope is ordinary payload
   data; hashes cover it like any payload. Editing ciphertext
   breaks the chain at that seq exactly like editing plaintext.
   ✔ no new surface.
2. **Key recovery from the receipt.** The receipt holds
   sha256(key)[:16] — 64 bits of a hash of a 256-bit random key.
   No feasible preimage or brute-force path. ✔
3. **Subject re-identification.** The store holds only
   sha256(subject_id) with a domain separator. A guessable subject
   id (an email) can be *tested* against subject_ref by anyone who
   can compute the hash — subject_ref is a pseudonym, not an
   anonymiser, and the docs must say so. Mitigation accepted, not
   solved: the alternative (a keyed HMAC) would need a second
   operator secret whose loss breaks matching entirely.
4. **Keyring backups defeat erasure.** True of every
   crypto-shredding system: a backed-up key resurrects the data.
   The receipt therefore states the method and the operator duty:
   keyring backups must be rotated/destroyed with the key. The
   tool cannot reach into the operator's backup system; declared
   limit, printed by the CLI at keygen time.
5. **Partial erasure.** Events captured WITHOUT encryption (the
   default path, and every historical event) are untouched and
   unshreddable. The receipt counts only encrypted events, and the
   CLI prints that scope. A subject whose data lives in plaintext
   events gets an honest "nothing shreddable" refusal, not a
   receipt.
6. **Metadata survives.** Timestamps, source, agent, trace_id, and
   the fact that N encrypted events exist all remain — erasure here
   destroys payload CONTENT. For many subjects the metadata is
   itself personal data; declared limit, in the docs, not buried.
7. **Nonce reuse.** AES-GCM with a reused (key, nonce) pair is
   catastrophic. Nonces are 12 random bytes from the OS CSPRNG per
   event; the key is per-subject, so collision risk across one
   subject's events is the standard GCM birthday bound — accepted,
   and the envelope version field (`v1`) leaves room to rotate the
   construction.
8. **Decrypt-oracle / tamper.** GCM is authenticated: a tampered
   ciphertext fails decryption loudly rather than returning altered
   plaintext. ✔
9. **Erasure of the receipt itself.** The receipt is an ordinary
   event; deleting it breaks the chain / anchor. The erasure is
   itself auditable — that is the point of recording it in-band.
10. **Wrong-subject shred.** `erase_subject` matches on
    subject_ref derived from the exact subject_id string; a typo
    yields zero matches and the zero-match refusal (point 5), not a
    silent shred of the wrong key — the keyring removal happens
    only after the count check passes, and the count is printed
    before destruction in the CLI flow.

## Honest limits (also in docs/CONCEPTS.md)

Crypto-shredding makes payload content unrecoverable; it does not
delete events, metadata, plaintext-captured data, keyring backups,
or copies of the store made before erasure (their ciphertext is
equally dead without the key — that part does hold). Whether
crypto-shredding satisfies a given regulator's reading of Art. 17
is a legal judgement for the operator; the tool provides the
mechanism and the signed receipt, not the legal conclusion.
