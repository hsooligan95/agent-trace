# FAQ

Honest answers, from the code. Where the answer is "it doesn't do
that", it says so.

## 1. What does it cost?

The software is MIT-licensed and runs on your own machines: no hosted
service, no account, no per-event pricing in the code. Your costs are
the disk the store uses and the CPU to hash events. The one optional
dependency is the `cryptography` package, needed only for Ed25519
(public-key) anchors — `pip install cryptography`. The HMAC
path is standard-library only.

## 2. How fast does the store grow, and is there rotation?

One JSON line per event, forever: the store is append-only by design,
and there is **no built-in rotation, compaction, or archival** in this
build. Two growth drivers to plan for:

- Wrapped commands with `--capture-output` / `--capture-stderr`
  record every line of output as its own event, in full, uncapped —
  a chatty command makes a big record. That is deliberate (output is
  evidence), but it is your disk.
- Ledger spans and per-step events add up on long runs. The flagship
  drill's 117 events are small; a busy fleet store in the thousands
  to tens of thousands of events is still just a text file of a few
  megabytes.

If you need to retire old history, the workable pattern today is:
anchor the head, witness it, then start a new store — the signed
anchor remains as proof of the retired history's final state. There
is no tooling that does this for you yet.

## 3. What happens if I lose the signing key?

Different answers for the two signature kinds:

- **Ed25519 (v3):** existing anchors keep verifying forever — the
  public key travels inside each anchor entry, and verification needs
  no secret. (It does need you to know the right key id: see
  [SIGNER.md](SIGNER.md).) What you lose is the ability to sign *new* anchors under
  that fingerprint. Setup creates a keypair only when none exists, so
  recovering means removing the dead key file and re-running setup:
  you get a new keypair and a new fingerprint to publish, and the
  change of fingerprint is itself visible to anyone who pinned the
  old one.
- **HMAC (v1/v2):** the key is required to verify those anchors and
  to create new ones. Lose it, and HMAC anchors become uncheckable
  (their `key_id` still tells you *which* key signed them — it just
  can't be yours anymore). This asymmetry is the practical reason to
  prefer Ed25519.

Keys are never overwritten by setup or the wizards — key creation
refuses to clobber an existing file.

## 4. Can several machines write to one record?

Each machine can run `agenttrace setup` (with its own environment
name, which is recorded on its anchors) and keep its own store and
anchor log. One store can also hold many traces — multi-trace stores
are normal, and version 2/3 anchors sign the whole sorted trace-ID
list at once.

What does **not** exist in this build: replication, merging, or
multi-writer coordination. Appending verifies the existing chain
first, but there is no file locking — two processes appending to the
same store file at the same moment are not a supported shape. The
supported patterns are: one writer per store; many stores, one per
machine or project, each anchored and witnessed the same way; or a
shared drop file ingested in batches (drop ingest sorts each batch
into timestamp order and is idempotent, so re-ingesting is safe).

## 5. Does it work with my framework — LangGraph, a hand-rolled agent, a shell script, Node?

Yes, by construction, because AgentTrace never sits in your execution
path. Three integration shapes, in increasing effort
(see [../INTEGRATION.md](../INTEGRATION.md)):

1. **Wrap the command** — `agenttrace-run … -- <any command>`. Zero
   code, any language.
2. **Drop file** — append one JSON object per line to a file; ingest
   chains it. Any language that can append a line — a Node/TS project
   needs no AgentTrace code at all. A shell-driven dispatcher works
   this way too (see `integrations/hermes/`).
3. **Emitter** — copy one Python file (`agenttrace/emit.py`) into a
   Python project and call `emit(...)`.

Built-in ingestors exist for six specific producers (agent-canary,
agent-gate, blast-radius, agent-ledger OTLP exports,
factory-floor-agent, agent-chaos) because those systems already emit
machine-readable output. Everything else uses the generic paths above.

## 6. How does redaction work, and does it make the record GDPR-safe?

Payloads are scrubbed **before** they are hashed or written, on every
path into the store. The pattern set (ported from agent-gate's
screening layer) covers SSNs, card numbers, AWS access keys,
private-key headers, emails, phone numbers, and injection/exfiltration
shapes like exfil URLs. A scrubbed event carries a `redaction` record
naming the pattern classes and the match count — never the values,
not even excerpts. Raw producer artifacts are never modified; the
scrub runs on the in-memory events at ingest, and again (idempotently)
inside the store's append path, so no caller bypasses it.

Two honest limits:

- Pattern-based scrubbing catches classic shapes and misses novel
  ones — spaced-out digits, encoded secrets, values split across
  fields. It makes leaks visible and rare, not impossible.
- Erasure after the fact exists, and it is crypto-shredding, not
  editing. Events captured for a subject are sealed under a
  per-subject key; `agenttrace erase shred` destroys that key, so
  the payloads become permanently unreadable while the
  chain — hashes, order, anchors — still verifies end to end. The
  erasure itself is a chained event, and the erasure report
  re-proves it independently; an erasure certificate enumerates
  every copy class of the record and its disposition (see
  docs/FORMAT.md §13). What erasure cannot do is rewrite a payload
  that was captured in plaintext: decide what may enter payloads
  *before* capture, and lean on redaction as the second line, not
  the first. This software does not by itself make a record
  GDPR-compliant.

## 7. What is the performance overhead?

Per event: one SHA-256 over its canonical JSON, plus the append.
Verification is linear — it recomputes every hash, so checking a
store costs one pass over the file. Two costs to know about:

- Appending first verifies the existing chain (a broken store is
  refused, not extended), so each append batch costs one verification
  pass over what is already there. Batched appends — ingest, the
  wrapper's grouped writes — amortize this; emitting events one at a
  time into a very large store pays it repeatedly.
- Capturing output line-by-line makes many small events; see
  question 2.

There are no benchmark numbers in this repo, and none are claimed.
The shape is: trivial for drill- and fleet-scale stores (thousands of
events), increasingly worth measuring before you point it at millions
of events. The Rust verifier exists partly for that case — the same
chain check as a fast standalone binary.

## 8. How do I migrate when the schema changes?

Today, you don't — and that's a deliberate posture, not an oversight
to discover later. Every event carries `schema_version` (currently
`"1"`), and ingestion and verification **fail loudly** on an unknown
version rather than dropping or misreading events. There is no
migration tool and no multi-version reader in this build. What
protects you meanwhile: the schema is small and stable (eight core
fields), optional fields have been added without a version bump
(`instance`, `drop_id` — old stores stay valid), and a contract test
suite checks each built-in producer's real sample output against the
schema, so a producer changing shape fails in tests, not in your
record.

## 9. Why not just use a database?

You can — and for live debugging you probably should (see the next
question). The difference is what a row can prove. A database row is
editable by anyone with write access, and the edited row looks like
any other row: nothing in the record itself shows it changed. An
AgentTrace event is bound to its neighbours by hashes, its head is
signed under a key the store's writers don't hold, and the anchors
are witnessed outside the store — so an assessor can check the record
without trusting your database, your admin, or you.

The trade is real: the store is a file, not a query engine. The CLI's
`query` is a linear filter over the file (trace, agent, source, type,
kind); there is no SQL, no indexing, no concurrent-writer story
(question 4). AgentTrace is the evidence locker, not the database.

## 10. How is this different from Langfuse (or LangSmith, or Phoenix)?

They answer a different question. Langfuse and its peers are for
**debugging**: live traces, sampling, retention limits, evals, prompt
management — a view for the team building the agent, stored in an
editable database. AgentTrace is for **proof**: every event kept, in
one hash-chained record, with decision records from computed decision
points, a signed head, and verification an outsider can run.

Concretely, what AgentTrace has that they don't: tamper-evidence with
failure at the exact event; signed, externally witnessed chain heads;
decision records fenced to computed decision points (model narration
is a separate, weaker class in the schema, and no producer emits it);
redaction at capture with the scrub itself on the record.

What they have that AgentTrace doesn't: a real observability
platform. AgentTrace's only visual surface is a read-only dashboard
over the store — no accounts, no alerting, no evals, no analytics.
The intended shape is both: debug in your tracing platform, prove
from AgentTrace. They coexist because they read the same runs for
different audiences.

One honesty note: AgentTrace is not the only tamper-evident agent
record — signed-receipt and verifiable-audit products exist. The
claim is the combination, working in one runnable system: hash chain
+ signed externally-anchored heads + fenced decision records +
redaction at capture + a cross-producer drill that re-proves it
nightly.
