# Concepts — the AgentTrace mental model

Six ideas explain the whole system: **events**, **the chain**,
**anchors**, **witnesses**, **verification**, and **decision records**.
Each one is simple. The strength is in how they stack.

If you only read one section, read [What each layer proves — and does
not prove](#what-each-layer-proves--and-does-not-prove).

## Events: the atoms

An *event* is one JSON object: something that happened, written down
once.

Every event carries the same core fields (`agenttrace/schema.py`):

| Field | Meaning |
|---|---|
| `schema_version` | Format version. Currently `"1"`. Unknown versions are refused, loudly. |
| `trace_id` | Which run or job this event belongs to. One ID follows work across agents. |
| `ts` | Timestamp, as emitted by the producer. |
| `source` | Which system produced it (e.g. `agent-gate`, `roth-converter`). |
| `agent` | Which actor inside that system. |
| `type` | What happened (e.g. `tool_call`, `run_finished`, `span`). |
| `kind` | `event`, `decision_record`, or `rationale_annotation` — see below. |
| `payload` | The details. Any JSON object. |

Two optional fields may appear: `instance` (which process of a source
emitted it, when the producer declares one) and `drop_id` (the stable
identity of a drop-file line, which makes re-ingesting a file safe).

Events are **redacted before they are stored**: known secret and PII
patterns (SSNs, card numbers, AWS keys, private-key headers, emails,
phone numbers, and several injection/exfiltration shapes) are replaced
with tokens like `[REDACTED:EMAIL]`. A scrubbed event carries a
`redaction` note naming the pattern classes and the match count —
never the values. Redaction is pattern-based: it catches classic
shapes, not novel ones. See [FAQ.md](FAQ.md).

## The store and the chain: tamper-evidence

All events live in one file: the *store*, a JSONL file with one event
per line. The store adds three fields to each event:

| Field | Meaning |
|---|---|
| `seq` | Position in the store: 1, 2, 3, … |
| `prev_hash` | The previous event's hash (64 zeros for the first event). |
| `hash` | SHA-256 of this event, computed over everything except `hash` itself. |

This is a *hash chain*. Change any byte of an old event and its hash
no longer matches. Delete or reorder events and the `seq` / `prev_hash`
links break. Verification recomputes every hash and names the exact
`seq` where the chain breaks.

The store refuses to grow on a broken base: appending first verifies
the existing chain, and a broken store is rejected rather than
laundered into a longer one.

**What the chain proves:** the record was not altered *relative to
itself*. **What it does not prove:** that this chain is the original.
Someone who can write the file can rewrite every event and recompute
every hash, producing a different chain that also verifies. That gap
is what anchors close.

## Anchors: signed snapshots of the head

An *anchor* is a signed statement, kept in a separate file (the
*anchor log*):

> "At this time, the store held N events, its head hash was H, and it
> covered these trace IDs."

Anchors chain too: each one signs the previous anchor's signature, so
editing or deleting a past anchor breaks every later one.

Two signature kinds exist, and a log can mix them:

| Version | Algorithm | Who can verify it |
|---|---|---|
| v1 / v2 | HMAC-SHA256 (shared secret) | Only someone holding the signing key. v1 covers one trace, v2 covers many. |
| v3 | Ed25519 (public key) | Anyone. The public key travels in the entry; its SHA-256 fingerprint (the `key_id`) is what you pin and compare out-of-band. |

"Anyone can verify" cuts both ways: a forger can sign with their own
key, and that also verifies. The check only says who signed when you tell
it which key to require (`--require-key`; see [SIGNER.md](SIGNER.md)).

Anchoring refuses to extend a log that does not itself verify, and
refuses to sign the head of a broken chain.

With anchors, verification becomes strict: the chain must be intact
**and** its current head must match an anchor exactly. A store that
has simply grown past its last anchor is reported as "extends the
anchored head by N events; the extension is not anchored yet" — not
as verified, and not as forged. Those are different facts, and the
tool keeps them separate.

## Witnesses: anchors, mirrored in public

The anchor log still lives with the operator. A determined operator
with the signing key could rewrite both store and anchor log
consistently. The *witness log* is the counter:

- Each witness record holds the SHA-256 digest of one anchor entry,
  plus the head and event count it saw.
- Witness records form their own hash chain.
- The file is meant to be **published** — a public repo, a web page —
  somewhere the operator cannot quietly rewrite.

If the anchor log is later altered, its entries no longer hash to the
witnessed digests, and `agenttrace witness --verify` says so.

There is also a witness the operator does not control at all:
`agenttrace witness --rekor` publishes an Ed25519 anchor to
Sigstore's public Rekor transparency log, where independent
monitors watch the log itself. The anchor's own signature is the
submission (no private key is involved), the entry is public
permanently, and `witness --check-rekor` verifies it back —
payload binding plus the RFC 6962 inclusion proof — against the
live log.

## Verification: three independent ways in

Verification is recomputation, not trust. Three implementations check
the same contract:

1. **The CLI** — `agenttrace verify` (chain) and
   `agenttrace verify --anchors <log>` (chain + signed head).
2. **The Rust verifier** — a standalone binary with no Python runtime,
   byte-compatible with the Python verifier, tested to agree with it
   on intact and tampered stores, including naming the same broken
   `seq`.
3. **The dashboard** — a read-only web view whose header shows the
   chain verdict and the anchor status next to it. It can display;
   it cannot approve, edit, or configure anything.

## Decision records: fenced, on purpose

A *decision record* is an event with `kind: "decision_record"`. It is
only trustworthy if the code branch that made the decision emits it,
at decision time, from the values that decided it. So AgentTrace
reserves the kind for **computed decision points**: a promotion gate's
PROMOTE/BLOCK verdict with the success rates that computed it, a
policy gateway's allow/deny with the patterns its screeners matched,
a groundedness checker's answered/abstained with its per-claim scores.

Anything a language model narrates about its own reasoning is a
different, weaker class: `rationale_annotation`. The schema keeps the
two visibly distinct, and no built-in producer emits rationale
annotations.

## A worked mini-example

`agenttrace setup` writes a starter trace of four events:

| seq | type | What it says |
|---|---|---|
| 1 | `run_started` | A run began. |
| 2 | `tool_call` | It called `get_status`. |
| 3 | `decision_record` | A gate chose `allow`, from a stated reason. |
| 4 | `run_finished` | It ended, exit code 0. |

Event 2's `prev_hash` is event 1's `hash`; event 3's `prev_hash` is
event 2's `hash`; and so on. Setup then signs the head — an anchor
saying "4 events, head = hash of event 4".

Now someone edits event 2, changing `get_status` to `delete_all`
(this is exactly what `agenttrace demo` does):

- Plain verification recomputes event 2's hash, finds a mismatch, and
  reports: broken at exactly seq 2.
- Suppose the editor also recomputes every hash so the chain is
  internally consistent again. The head hash is now different from
  the anchored head, so anchored verification fails: no anchor
  matches this store's head.
- Suppose the editor also rewrites the anchor log. Its entries no
  longer match the digests in the published witness log.

Each layer catches the forgery the previous layer cannot.

## What each layer proves — and does not prove

| Layer | Proves | Does not prove |
|---|---|---|
| Hash chain | No event was altered, deleted, or reordered relative to the rest of the record. | That this chain is the original one. |
| Signed anchor | This exact head, at this event count, was signed by the holder of this key at the recorded time. | That events are true — only that they are the ones that were signed. |
| Witness log | The anchor existed in this form at witness time, in a place the operator does not solely control. | Anything about events that were never anchored. |
| Verification | The record in front of you is internally intact and matches its anchors. | That the record is *complete*. A run that emitted nothing leaves nothing to verify. Completeness is a capture question. |
| Redaction | Known secret/PII patterns were scrubbed before storage, and each scrub is itself recorded. | That no secret of any shape survives. Patterns miss novel shapes. |
| Merkle root (in each anchor) | One specific event is in the signed record — checkable from the event, ~log₂(N) hashes, and the anchor alone. | Anything about any other event. That is the point: selective disclosure. |
| RFC 3161 timestamp (on an anchor) | The anchor's signature existed at the stamped time, attested by an independent authority. | That the events happened at that time — only that the signature did. |
| Attestations (coverage / policy / approval events) | The statement was made, by the record, at its position in the chain — including statements about what is *missing*. | That the statement is complete or wise. A coverage statement is only as good as the expectation it checks against. |
| Rekor record (in the witness log) | The anchor was accepted into a public, independently monitored transparency log at the recorded index; its inclusion is re-checkable by anyone against the live log, and the log's signed tree head (checkpoint) verifies against the log's published key. | That the events are true — only that this anchor existed publicly then. |
| Provenance graph | Which recorded events a decision is linked to, and on what basis — payload-named links are distinguished from ordering inference, and the policy in force is linked with its digest. | Causation the producer never recorded. Window edges are inference from ordering in one trace, labelled as such. |
| Cost seal | The per-customer totals are exactly the sum of the cost events in the sealed prefix (Decimal-exact, committed by a Merkle root over those events). | That producers reported costs honestly or completely — the record's usual completeness bound. |
| Replay verdict | Every re-derivable decision in the trace is the decision its recorded inputs produce, under the producer conventions in the record; divergences are named field by field. | That the producer's code is correct, or that its recorded inputs were true. Decisions with no recorded basis report UNVERIFIABLE, not VERIFIED. |
| Erasure receipt | The named subject's per-subject key was destroyed at that point in the chain, so that subject's encrypted payloads are unrecoverable while the chain still verifies. | Erasure of plaintext-captured events, event metadata, keyring backups, or copies made before the erasure. The receipt counts only encrypted events. |
| Questionnaire answer | The record's live state supports this control claim, derived at generation time with the evidence pointer named. An unsupported claim is printed NOT EVIDENCED, not smoothed over. | Anything the record does not contain — completeness is still a capture question. |
| Retention policy event | The operator declared this retention period at this position in the chain (signed at the next anchor), and the effective value folds every later policy change. | That the operator actually deletes on schedule — retention enforcement is an operator duty; the record proves the declaration, not the deletion. |
| OTel / SIEM export | The exported spans/events faithfully carry the record's hashes and the verification verdict computed at export time; an anchor that fails verification exports as FAILED. | That the receiving stack preserves them — once exported, the spans are ordinary telemetry again; the record remains the evidence. |
| in-toto attestation | The signer attested, at the stated time, that this record head produced this verification verdict — checkable with standard DSSE/in-toto tooling. | Anything beyond the verdict: the predicate reports the check, it does not re-make the record true. |
| Access receipt | This actor generated this artifact (named, with its SHA-256) from this store head at this time, in a chain whose edits are detectable. | That the artifact was delivered, read, or acted on — the log covers generation, not distribution. |
| Third-party receipt verdict | The receipts' signatures verify under keys pinned out-of-band, their hashes bind the stated inputs/results/covenant, and the chain linkage re-derives. | That the underlying action happened, or that the covenant was wise — verification covers signatures and linkage, not the world. |
| .tkb bundle verdict | The bundle's records, key timeline, cosigned checkpoint and inclusion proofs verify under the assessor's pinned trust config; tampering is named at the record. | The truth of the recorded payloads, or anything the bundle format carries as commitments rather than content. Features outside the verified subset report UNSUPPORTED, never a guessed pass. |
| Logsiegel receipt verdict | This entry is included in the tree the pinned log key signed, at the stated size and root. | The entry's truth, its timestamp, or the log's completeness — one inclusion proof covers one entry. |
| Signer-isolation grade | The signing environment as MEASURED at anchor time — key class, key-file permissions, key owner vs the anchoring process, whether the key sits where the producing environment can reach it — graded by a published rubric and covered by the anchor's signature. A same-user setup grades `co-located`. | That the measurement could not have been forged by whoever controlled the anchoring process — the grade attests the environment as the anchoring code measured it, nothing more. |
| Capture completeness | Each attested run's declared event count re-derived from the events actually present between its markers, and producer-declared gaps carried in the record. The verdict — COMPLETE, INCOMPLETE (named runs), or NOT ATTESTED — is reported separately from chain integrity. | That a producer attested honestly, or that anything at all happened in a run that never attested: no attestation is NOT ATTESTED, never COMPLETE. |
| Format conformance | The implementation reproduces the published vectors in `conformance/`: golden hashes and verdicts derived from a real record, and the pinned failure (check, seq, detail) for each tampered variant. | That a passing implementation is honest — only that it computes the same format. Conformance is about interoperability, not trust. |

## Words used precisely

- **Trace** — all events sharing one `trace_id`. A store can hold
  many traces.
- **Head** — the last event's hash; a fingerprint of the whole history
  up to that point.
- **Producer** — any system whose output becomes events: the six
  built-in ingestors' systems, a wrapped command, a drop file, the
  one-file emitter.
- **Assessor** — anyone checking the record from outside: an auditor,
  a customer's security reviewer, a regulator. Verification is built
  so they need no account and, with Ed25519 anchors, no secret: only
  the operator's key id, obtained separately from the record.
