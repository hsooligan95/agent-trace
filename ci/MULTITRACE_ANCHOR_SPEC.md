# Multi-trace anchor phase — spec (2026-12-12)

## Problem
`agenttrace/anchor.py`'s `head_of()` refuses any store holding more
than one trace ID. The nightly drill store is single-trace, so signed
anchors work there — but a real operational store is multi-trace by
design (the swarm pilot store holds one trace per Codex 5-hour
window, 31 traces / 894 events, and cannot be anchored at all).
Anchoring — the F1 provenance fix — therefore does not cover the
exact stores AgentTrace is dogfooded on.

## Change
Extend anchoring to multi-trace stores, fully backward compatible:

1. New `store_head(path)` in `agenttrace/anchor.py`: verifies the
   chain first (same refusal as `head_of` on a broken chain), then
   returns `(trace_ids, event_count, head_hash)` where `trace_ids`
   is the sorted list of distinct trace IDs in the store.
   `head_of()` keeps its exact current contract (single-trace only)
   for existing callers.
2. `anchor_store()`: uses `store_head()`. A single-trace store writes
   a version 1 anchor entry, byte-compatible with today's log
   (`trace_id` field, same signed payload shape). A multi-trace
   store writes a version 2 entry carrying `trace_ids` (sorted list)
   instead of `trace_id`. `verify_anchor_log()` needs no change: it
   signs/verifies the whole entry minus `signature`, so v1 and v2
   entries chain together in one log.
3. `verify_against_anchors()`: uses `store_head()`. An anchor matches
   the store's scope when it is a v1 entry and the store's only trace
   is its `trace_id`, or a v2 entry whose `trace_ids` equals the
   store's sorted trace list. Exact head+count match verifies as
   today. Extension check: if the store grew past an anchor, the
   anchored prefix is checked at the anchor's recorded count — the
   hash at that position must equal the anchor's head AND the trace
   set of the prefix events must equal the anchor's scope — and the
   result is the existing "extends the anchored head, not anchored
   yet" failure, never a pass.
4. No CLI, workflow, or `ci/make_status.py` changes: the drill store
   stays single-trace and produces v1 entries exactly as before.

## Acceptance
- New tests in `tests/test_anchor.py`: multi-trace roundtrip
  verifies; multi-trace full rewrite (rechained) fails anchored
  verification; multi-trace extension past an anchor is reported
  not-yet-anchored; a log mixing a v1 anchor (single-trace store)
  and a v2 anchor (multi-trace store) verifies its chaining; a new
  trace appended after anchoring does not silently verify.
- Existing suite unchanged and green (single-trace behavior is
  byte-identical).
- The real swarm pilot store
  (`~/workspace/command-center/agenttrace-pilot/swarm-store.jsonl`)
  anchors with the existing signing key and
  `verify --anchors` passes against the new anchor log.
