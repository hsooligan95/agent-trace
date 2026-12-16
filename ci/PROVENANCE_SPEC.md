# Decision-provenance graph — spec

## Problem

AU-3 and NIST AI RMF MANAGE 4.1 ask an assessor to reconstruct *why*
an action happened: which tool output fed which decision, which
decision authorised which action, and which policy was in force at
the time. The record holds all of these as events; what was missing
is the linked, exportable graph.

## Design

`agenttrace/provenance.py` derives the graph from stored events
alone (the standing rule: if it is not a chained event, it is not in
the graph). Nodes are events (seq, trace, source, type, kind). Edges
carry a `basis` so a reader can tell proof from inference:

- `explicit` — the payload itself names the link:
  - shared `call_id` / `callId`: a gate decision record whose
    `evidence.call_id` equals another event's payload `call_id` /
    `callId` links decision → that event (`decided_from`).
  - span parenting: a ledger span whose payload `parent_span_id`
    equals another span's `span_id` links child → parent.
  - payload fields `based_on_seqs` / `input_seqs` (list of seqs),
    when a producer emits them, link to those seqs.
- `window` — temporal derivation inside one trace, labelled as
  inference, never as proof:
  - every event after the previous decision record (or trace start)
    and before a decision record is an `input_window` edge into it;
  - every event after a decision record until the next decision (or
    trace end) is an `acted_on` edge out of it.
- `policy` — the latest `policy_snapshot` / `policy_change` event
  with seq < the decision's seq is linked `policy_in_force`, with
  the snapshot's sha256 carried on the edge when present.

## Surface

- `build_graph(events, trace_id=None) -> {"nodes": [...], "edges":
  [...], "decisions": [...]}` — `decisions` is the per-decision view:
  for each decision record, its input events (explicit first, then
  window), its action events, and its policy link.
- `render_dot(graph) -> str` — Graphviz DOT, decisions boxed,
  explicit edges solid, window edges dashed.
- CLI: `agenttrace provenance --trace-id T [--format json|dot]
  [--out FILE]`.

## Honest limits

Window edges are inference from ordering in one trace, not a
recorded causal claim; the export says so in its header fields.
Events a producer never emitted cannot appear. Cross-trace links
are not inferred.
