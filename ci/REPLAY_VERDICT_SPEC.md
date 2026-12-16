# Deterministic replay verdict — spec

## Problem

TraceReplay reconstructs state; the roadmap upgrade is a *verdict*:
re-derive what the record claims, from the record's own recorded
inputs, and report where the re-derivation diverges. The honest
scope boundary, stated up front: AgentTrace does not hold the
producers' code, so it cannot re-execute an agent. What it CAN do —
and what an assessor actually needs — is verify that every decision
record in a trace is exactly the decision its recorded inputs
produce, under the producer conventions the record itself carries,
and that a re-run trace is behaviorally the same run.

## Design

`agenttrace/verdict.py`:

### Per-decision re-derivation — `verdict_for_trace(events, trace_id)`

For each decision record in the trace, one verdict:

- **VERIFIED** — the decision was re-derived from recorded inputs:
  - *factory-floor groundedness*: the trace's `groundedness` event
    is the recorded input. Recompute: every claim's `grounded` flag
    must equal `overlap >= threshold`; the record's choice must be
    "answered" iff all claims grounded. Any mismatch → DIVERGED,
    naming the claim/field.
  - *canary compare*: the trace's `compare_verdict` event is the
    recorded input. The decision record's evidence (base/candidate
    success rates, forbidden hits, versions) and its choice must
    equal the verdict event's values verbatim. (The PROMOTE/BLOCK
    rule itself is canary's; what is re-derived here is that the
    record faithfully carries the computed verdict — a record that
    softened a BLOCK would diverge.)
  - *gate policy / screening*: the decision's `evidence.call_id`
    must match a recorded gate event in the same trace carrying
    that call id, and the recorded tool must agree.
- **DIVERGED** — recorded inputs exist and contradict the record;
  the verdict names the field and both values.
- **UNVERIFIABLE** — no recorded input in the trace supports
  re-derivation (e.g. a generic decision record with no producer
  convention to re-derive against). Reported as its own state,
  never silently folded into VERIFIED.

The trace verdict is VERIFIED only if every decision is VERIFIED
and at least one decision exists; DIVERGED if any decision
diverged; otherwise UNVERIFIABLE / NO DECISIONS, stated plainly.

### Cross-run equivalence — `compare_runs(events_a, trace_a, events_b, trace_b)`

Wraps `replay.diff_traces` into a verdict: MATCH when the diff is
clean, DIVERGED with the first named divergence otherwise. This is
the "re-executed against its recorded tool outputs" check for
drills that run the same scenario twice: same event classes, same
decisions, same cost.

### Recording

`record_verdict(store, verdict)` appends a `replay_verdict`
attestation event (trace_id "attest") — the verdict itself becomes
part of the signed record. CLI:
`agenttrace replay-verdict --trace-id T [--against TRACE2]
[--record]`. Exit 0 on VERIFIED/MATCH, 1 on DIVERGED, 2 when there
is nothing to judge (no decisions and no comparison).

## Honest limits

Re-derivation checks the record against its own recorded inputs
under documented producer conventions; it does not re-run producer
code and cannot catch a producer that recorded false inputs
faithfully. UNVERIFIABLE is a first-class outcome, not a failure of
the tool.
