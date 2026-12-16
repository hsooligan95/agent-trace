# Capture completeness — spec

## Problem

The hash chain proves *integrity*: no recorded event was altered,
deleted, or reordered after the fact. It says nothing about
*completeness*: whether events that happened were ever captured.
A producer that crashed mid-run, a tailer that lost a window, or a
hook that was removed all produce a perfectly intact chain over a
partial record — and `Chain OK` alone cannot tell an assessor that.

Tracekit (see the cycle-4 audit) addresses this with signer-written
`capture.gap` records plus a separate tenant run-set registry.
AgentTrace's equivalent is deliberately different in shape:
completeness is attested **in the record itself**, by ordinary
chained events, with no separate registry, and verification reports
completeness as a **separate dimension from integrity** — a record
can be intact but incomplete, and verify must say so in those words.

## Design

`agenttrace/completeness.py`. Three event types, all ordinary
schema-v1 events (`kind: "event"`) riding the existing chain — they
inherit hashing, anchoring, and witnessing with no new machinery:

| type | when | meaning |
| --- | --- | --- |
| `capture_run_started` | a run / ingest session opens | the producer declares capture is starting |
| `capture_run_finished` | the run / session closes | the producer declares capture ended, and states how many events it emitted |
| `capture_gap` | capture was interrupted (restart, resume, known loss) | the producer declares a hole it knows about |

### Event shapes

All three carry the run's own `trace_id` (not the `attest` trace:
completeness is a property of the run, grouped with it) and the
producer's `source` / `agent` / optional `instance`.

`capture_run_started` payload:

```json
{
  "run_id": "<producer run/session id; defaults to the trace_id>",
  "producer": "<producer identity; defaults to the event source>",
  "scope": "run | session",
  "expected_event_count": 123
}
```

`expected_event_count` on the start event is optional — present
only when the producer knows the total up front (a batch ingest
does; a live agent usually does not).

`capture_run_finished` payload: same fields; here
`expected_event_count` is the producer's declared count of the
events it emitted for this run, when it knows it (a `null` /
absent value means "closed, count not declared" — closure is still
checked, the count check is skipped for that segment).

`capture_gap` payload:

```json
{
  "run_id": "...", "producer": "...",
  "last_seq_before": 41, "first_seq_after": 57,
  "reason": "producer restarted"
}
```

`last_seq_before` / `first_seq_after` are the producer's own
sequence positions within the run (the last event it emitted before
the interruption, the first it emitted after) — what the producer
knows, in its own numbering, because store `seq`s are assigned by
the store and a drop-file producer never sees them. Either may be
`null` when unknown, and `reason` is `"unknown"` when the producer
does not know why capture stopped. `"unknown"` is an honest value,
not a placeholder to be filled in later.

### Scope

- `scope: "run"` (default): the counted events are the
  non-completeness events **in the same trace** whose store seq
  falls strictly between the start and finish markers.
- `scope: "session"`: the counted events are **all**
  non-completeness events (any trace) between the markers. This is
  the ingest-session model: one drop file can carry several traces,
  and the session attests the batch as a whole.

Completeness events themselves are never counted — markers are not
capture.

### Producer contract

- A producer attests by emitting `capture_run_started` when capture
  opens and `capture_run_finished` when it closes, under the run's
  trace, with a stable `run_id` on both (and on any gap).
- A producer that restarts or resumes emits `capture_gap` (then,
  normally, a fresh `capture_run_started` segment under the same
  `run_id` — segments are paired in order).
- `agenttrace.emit` provides `emit_run_started` /
  `emit_run_finished` / `emit_gap` helpers over the existing
  drop/store plumbing; no producer is required to change — a
  producer that emits none of these simply leaves its runs
  unattested (see NOT ATTESTED below).
- The generic ingest path adopts this with no producer change:
  `ingest_drop_into_store(..., attest_completeness=True)` (CLI:
  `agenttrace ingest --drop F --attest-completeness`) wraps the
  newly added batch in a session-scope start/finish pair whose
  declared count is the number of events actually ingested from
  that file in that session. Re-ingesting the same file adds no
  events and no second attestation.

### Verification derivation

`assess_completeness(events)` re-derives everything from the
record itself; no claimed count is trusted:

1. Scan the stored events in seq order; collect the completeness
   events, grouped by `run_id` (payload value, falling back to the
   marker's `trace_id`).
2. Pair each `capture_run_started` with the next
   `capture_run_finished` for the same run into a segment.
3. For each closed segment, **recount**: the events actually
   present between the markers (per the segment's scope, markers
   excluded). If the finish event declares
   `expected_event_count`, it must equal the recount, else the run
   is INCOMPLETE naming the run, the marker seqs, and both counts.
   (Editing the declared count on a copy is therefore caught twice:
   the edit breaks the chain hash, and the recount disagrees with
   the edited claim.)
4. A start with no finish (run never closed), a finish with no
   start (unbounded — its count cannot be re-derived), and every
   `capture_gap` each make their run INCOMPLETE, naming the run
   and, for a gap, the declared seq window and reason.

### The three states

Reported for the store as a whole, and per run:

- **COMPLETE** — at least one attested run exists, every attested
  run is closed, every declared count matches its recount, and no
  gap was declared.
- **INCOMPLETE** — at least one attested run is unclosed, has a
  count mismatch, or carries a declared gap. The report names each
  offending run and the seqs / counts involved.
- **NOT ATTESTED** — the record contains no completeness events at
  all. This is a distinct state, **not a failure and never
  COMPLETE**: absence of attestation says nothing about whether
  capture was whole.

Traces with no completeness events inside a store that has some
are listed as unattested in the per-run detail; the store state is
driven by the attested runs (a store is not downgraded for legacy
traces it never claimed to attest, and never upgraded by them).

### Verify reporting and exit codes

`agenttrace verify` prints integrity and completeness as separate
lines, always:

```
Chain OK — 120 events, every hash verified.
Completeness: COMPLETE — 1 attested run(s), all closed, counts re-derived and matching, no gaps.
```

or

```
Chain OK — 120 events, every hash verified.
Completeness: INCOMPLETE — run 'r1': declared capture gap (producer seqs 41 -> 57, reason: producer restarted)
```

Exit codes (extending the CLI's documented 0/1/2):

- `0` — chain intact, completeness COMPLETE or NOT ATTESTED.
  Legacy stores (no completeness events) verify **exactly as
  before**: same line, same exit code.
- `1` — integrity failure (chain broken, or anchor check failed).
  Takes precedence; the completeness line is still printed when
  the record can be loaded, so a broken-and-incomplete record
  shows both facts.
- `3` — chain intact but completeness INCOMPLETE. Distinct from
  `1` so automation can tell "tampered" from "known holes", and
  non-zero so a declared gap never silently passes in a pipeline
  that only checks the exit code. (Mirrors the precedent in
  `verify-bundle`, which already returns 3 for its UNSUPPORTED
  state.)

## Honest limits

- Completeness attests what a producer **declared** and what the
  record **contains**. The recount proves the record matches the
  declaration; it cannot prove the declaration matched reality.
  A producer that under-counts its own emissions and declares the
  smaller number produces a COMPLETE verdict over a partial
  capture. That is a producer-honesty limit, shared with every
  self-attested completeness scheme that has no independent
  capture channel.
- A producer that never emits `capture_run_started` leaves no
  trace of its run at all: its absence is invisible, and the store
  reports NOT ATTESTED (or attests only its other runs) — never
  COMPLETE on that producer's behalf.
- A wholesale rewrite (recompute every hash, fix the counts)
  defeats the recount just as it defeats the chain; that is what
  signed anchors and the witness log are for, unchanged.
- Gap seq windows are producer-local numbering, declared by the
  producer; verification reports them verbatim and does not
  pretend they are store seqs.
