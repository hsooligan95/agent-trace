# For assessors — checking an AgentTrace record yourself

You have been handed a record of what someone's agents did, and asked
to trust it. This page is how you check it instead. You need no
account with the operator, and — when the record uses public-key
(Ed25519) anchors — no secret of theirs. You do need one thing from
them by a separate route: their signing key id. Without it you can show
the record is consistent, but not who signed it.

Short version: verification is recomputation. You re-run the math on
the files you were given. If the record was altered after it was
signed, the math says so, and says where.

## What you should receive

Ask for these files. The usual form is a single **bundle** — one zip
the operator produces with `agenttrace bundle` — containing the
evidence set, a generated evidence pack, a retention declaration, and
a verification guide. The files also work individually.

| File | What it is |
|---|---|
| The **store** (`*.jsonl`) | The record itself: one event per line, hash-chained. |
| The **anchor log** (`*.anchors.jsonl`) | Signed snapshots of the record's head over time, chained to each other. |
| The **witness log** (`*.witness.jsonl`), if published | Digests of anchors, kept somewhere public. The operator should point you at the public copy, not just hand you a file. |
| The **evidence pack** (`evidence-pack.md`, from `agenttrace evidence`) | A generated summary: the verification verdict, the record inventory, failed runs, recorded cost, and a control mapping (EU AI Act Art. 12/19, NIST SP 800-53 AU, SOC 2 CC7) with its gaps declared. It is generated *from* a verification run — a tampered record can only produce a pack stamped NOT VERIFIED. Treat it as orientation; the checks below are the evidence. |
| The **self-verifying pack** (`agenttrace evidence --format html`) | The same pack as one HTML file that re-verifies the record **in your browser** — hashes recomputed, Ed25519 signatures checked — with no install and nothing sent to a server. The verdict it shows is computed from the record embedded in the file, in front of you. |
| **RETENTION.md** (in the bundle) | The retention commitment for the record: its period, the basis (the six-month AI Act floor, or the operator's own policy recorded in the record), the comparison against that floor, and the retain-until date. |
| The **PDF pack** (`agenttrace evidence --format pdf`) | The evidence pack as a printable PDF ending in an auditor signature block: the head hash, event count, anchor reference and verdict are printed beside the signature lines so a signing auditor can cross-check what they are signing. A NOT VERIFIED record's PDF is stamped NOT VERIFIED on page 1 — it cannot look signable. |
| The **questionnaire** (`agenttrace questionnaire`) | CAIQ/SIG-style control questions answered from the record's live verified state, each with its evidence pointer — and NOT EVIDENCED wherever the record cannot support a claim. Check a few answers against the store yourself; the pointers are seq numbers. |
| The **erasure verification report** (`agenttrace erase report`) | For records with erasures: each receipt re-verified (chain intact, key absent, envelopes undecryptable, counts matching) as a standalone attestation. Ask for it when the operator claims GDPR erasure. |
| The **in-toto attestation** (`agenttrace attestation [--dsse]`) | The verification itself, as a standard in-toto Statement: subject = the record head, predicate = the live verdict, optionally DSSE-signed with the operator's Ed25519 key — so the verdict can ride the same supply-chain verification tooling as a build attestation. A broken record's statement says so in the predicate. |
| The **access log** (`<store>.access.jsonl`, shown by `agenttrace access`) | Who generated which assessor artifact, when, and from which store head — itself hash-chained, so an edited or deleted receipt fails verification. Ask for it when you need to know whether the evidence set you received is the one that was generated, and whether anything else was generated from the same record. |
| A **third-party verification verdict** (`agenttrace verify-receipt` / `verify-bundle` / `verify-logsiegel-receipt`) | When the record under review was produced by someone else's tooling — agent-governance receipts, a Tracekit bundle, a Logsiegel receipt — the verdict that its signatures, chain and inclusion proofs check out under keys you pinned out-of-band. Ask for the trust file alongside the verdict: a verdict without its pinned keys is an opinion, not a verification. |
| The **public fingerprint** | 16 hex characters: the fingerprint of the operator's Ed25519 public key. Get this **out-of-band** — from their website, a contract, a prior exchange — not from the same message that carried the files. |
| Optionally, a **rendered timeline** (`agenttrace render` output) | A readable Markdown view of the store, for orientation. It is a view, not evidence; everything in it is re-derivable from the store. |

One more instrument worth knowing: `agenttrace prove --seq N` produces
a **single-event proof** — one event, its Merkle inclusion proof, and
the signed anchor — which you can check with `agenttrace prove
--check` without receiving (or the operator disclosing) the rest of
the record.

## The three checks

### 1. The chain — was anything altered, deleted, or reordered?

```bash
agenttrace verify --store <store.jsonl>
```

Expected:

```
Chain OK — N events, every hash verified.
```

Each event carries the hash of the one before it. Editing one byte
of one event breaks its hash; the check names the exact position
(`Chain BROKEN at seq 8: …`). Deleting or reordering events breaks
the position and linkage checks the same way.

This check alone does **not** prove the record is the original: a
fully rewritten record, with every hash recomputed, also passes it.
That is what check 2 is for.

### 2. The signed head — is this the record that was signed?

```bash
agenttrace verify --store <store.jsonl> --anchors <anchors.jsonl> \
    --require-key <key id you obtained separately>
```

Expected:

```
Chain OK — N events, every hash verified.
Anchor OK — chain intact and head anchored (N events, head …, anchored <date>)
Signer OK — every anchor is signed by a required key (…).
```

The anchor log holds signed statements of the form "at this time,
the record held N events and its head hash was H". For the check to
pass:

- every anchor's signature must verify, and the anchors must chain
  to each other (editing or deleting a past anchor fails here);
- the store's current head must match one anchor **exactly**.

Other outcomes you may see, and what they mean:

| Output | Meaning |
|---|---|
| `store extends the anchored head by N event(s)` | The record grew after its last anchor. The anchored part is intact; the new tail is not yet signed for. Ask the operator to anchor, then re-check. This is a freshness gap, not a forgery finding. |
| `no anchor matches this store's head` | The record in front of you is not the record that was signed — it was rewritten, or never anchored. Do not accept it. |
| `store is empty but the anchor log records N anchored event(s)` | Events that were signed for are gone. Treat as deleted history. |

**Do not skip the key.** Each Ed25519 (version 3) anchor carries its own
public key, so a record that was rewritten and re-signed with somebody
else's key passes every other check here. `Signer MISMATCH` means exactly
that: valid signatures, wrong signer. Stop there. `Signer NOT
AUTHENTICATED` means you left `--require-key` out. More in
[SIGNER.md](SIGNER.md).

**About HMAC (version 1/2) anchors.** These are signed with a shared
secret, so verifying them requires the secret itself. If the record
you received uses only HMAC anchors, the operator must share the key
for you to run check 2 — and anyone holding that key could also have
signed a rewritten record. For evidence you must be able to check
independently, ask for Ed25519 anchors.

### 3. The witness log — did the anchors exist then, in public?

```bash
agenttrace witness --anchors <anchors.jsonl> --verify
```

Expected:

```
Witness OK — N witnessed anchor(s) match the log
```

The witness log is a separate hash-chained file holding the digest
of each anchor, meant to be published where the operator cannot
quietly rewrite it. This check confirms the witness chain is intact,
the anchor log verifies, and every witnessed digest still matches a
real anchor entry. If the anchor log was rewritten after witnessing,
this fails. Use the **published** copy of the witness log for this
check — a copy handed to you alongside a rewritten anchor log proves
nothing.

Some witness logs also carry `rekor` records: anchors the operator
published to Sigstore's public Rekor transparency log, which the
operator does not control at all. Those you can check against the
public log itself, trusting nothing the operator gave you except
the entry UUID:

```bash
agenttrace witness --anchors <anchors.jsonl> --check-rekor
```

Expected: `Rekor OK` per record — the fetched entry binds to the
same anchor payload and signature, and its RFC 6962 inclusion
proof and the log's signature on the tree head verify against the
live log.

Two more things worth asking for, both derivable from the record
itself: the **decision-provenance graph** (`agenttrace
provenance`) — which tool outputs fed which decision, which
actions followed, and which policy digest was in force, with
payload-named links kept distinct from ordering inference — and,
when cost matters, the **cost seal** (`agenttrace cost verify`):
per-customer totals re-derived from the record's first-class cost
events, committed by a Merkle root, exact to the decimal. A
**replay verdict** (`agenttrace replay-verdict`) goes one step
further and re-derives each decision from its recorded inputs;
ask whether the verdict itself was recorded in the record
(`--record`), where the next anchor signs it.

## Cross-check with the independent Rust verifier

A second implementation of the chain check exists as a standalone
Rust binary — no Python runtime, nothing shared with the main
codebase's verifier except the contract:

```bash
cargo build --release   # in rust/agenttrace-verify/
./target/release/agenttrace-verify verify <store.jsonl>
# Chain OK — N events, every hash verified.        (exit 0)
# Chain BROKEN at seq 8: hash mismatch: …           (exit 1)
./target/release/agenttrace-verify count <store.jsonl>   # events per producer
```

It verifies the **chain only** (check 1), not anchors. Its value is
independence: two implementations, written against the same contract,
must agree on the same files — and the project's test suite runs
exactly that agreement check, including on a deliberately tampered
store where both must fail at the same position. The Python verifier
remains the reference implementation.

## The dashboard's anchor pill, translated

If you are shown the read-only dashboard, its header carries the
anchor status. The states mean:

| State | Meaning |
|---|---|
| `verified` | Chain intact and head matched an anchor, signatures checked. |
| `recorded` | An anchor exists, but its signature was not checked in this view (an HMAC anchor and no key available to the server). Shown honestly as unchecked — ask for check 2 above instead. |
| `extended` | The store has grown past the last anchor. See "extends the anchored head", above. |
| `failed` | Chain or anchor verification failed. Do not accept the record. |
| `none` / `error` | No anchor log found, no anchors recorded, or the log could not be read. |

## What a passing record proves — and what it does not

A record that passes all three checks proves:

- these events, in this order, are the events that were signed at
  the recorded times;
- no event was altered, inserted, deleted, or reordered afterwards;
- the anchors existed, in this form, where and when the witness log
  was published.

It does **not** prove:

- **Completeness.** Verification covers what is in the record. A run
  that emitted no events leaves nothing to check. `verify` reports
  completeness as its own verdict, separate from integrity: runs
  whose producers attested their expected counts are re-counted from
  the events actually present and report COMPLETE or INCOMPLETE
  (exit 3); a record with no attestations reports NOT ATTESTED,
  which is a statement about the record, not a pass. Whether capture
  covers everything that matters is still a question about how the
  system was instrumented — ask what is wrapped, what emits, and
  what is known not to be captured. Honest deployments declare
  their gaps.
- **Truth of the contents.** The record proves an event was recorded
  as written. A producer that records false events produces a
  verifiably intact record of false events. Decision records carry
  more weight than narration here: they are emitted by the code
  branch that made the decision, from the values that decided it —
  but which decision points are instrumented that way is, again, a
  question to ask.
- **Identity beyond key custody.** A signature proves the holder of
  the private key signed. Who holds the key, and how it is stored,
  is the operator's key-management story — ask for it. Anchors can
  carry a signer-isolation grade measured at anchor time (key
  class, permissions, ownership, producer-reachability); a
  same-user deployment grades `co-located`, and the grade attests
  the environment as measured, not that the measurement was
  unforgeable by the process that took it.
- **That secrets never leaked.** Payloads are scrubbed for known
  secret/PII patterns before storage, and each scrub is recorded on
  the event. Pattern-based scrubbing misses novel shapes; it reduces
  exposure, it does not eliminate it.

## Questions worth asking the operator

1. Which anchors are Ed25519 (v3)? What is the fingerprint, and where
   is it published?
2. Where is the witness log published, and how often is it updated?
3. How often is the head anchored — after every run, nightly, on
   demand? (The gap between the last anchor and now is your unsigned
   window.)
4. What produces events, and what is known not to be captured?
5. Who holds the signing keys, and what happens on key rotation or
   loss?
6. Do the anchors carry signer-isolation grades, and what grade
   does this deployment honestly get?
7. Which producers attest capture completeness, and does `verify`
   report COMPLETE — or NOT ATTESTED?
