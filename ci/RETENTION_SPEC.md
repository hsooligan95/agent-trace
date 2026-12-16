# Retention configurator + export honoring — spec

Status: spec written BEFORE code, per the roadmap's rule for items
that touch what an evidence pack declares. Implementation:
`agenttrace/retention.py`; the export side is the retention section
of `agenttrace/evidence.py` (the bundle's `RETENTION.md`).

## Problem

Retention already exists in AgentTrace as data: `attest.set_policy`
records a `policy_change` event carrying `retention_days` /
`legal_hold`, and the evidence bundle's `RETENTION.md` derives its
declaration from the latest such event. What is missing is the
*configurator* layer around that data:

1. There is no single function that answers "what is the effective
   retention for this record?" — every consumer re-derives it (the
   bundle renderer did, inline), so consumers can drift apart.
2. Nothing warns when an operator sets a retention below a legal
   floor, or below a value they previously *signed* (anchored). A
   retention declaration that has been anchored is a public
   commitment; quietly shrinking it afterwards is exactly the move
   an audit record exists to catch.
3. The bundle's `RETENTION.md` stated the configured value but never
   compared it against the floor it cites, so an assessor had to do
   the arithmetic themselves.

Demand / differentiation (checked 2026-12-15 against vendor docs,
see `agenttrace-next/research-web.md` §2.9 and ranked item 9): for
all eight products surveyed (Langfuse, LangSmith, Arize Phoenix,
Braintrust, Helicone, AgentOps, AWS Bedrock AgentCore, halo-record)
retention is a mutable, plan-fixed or operator-side setting — none
documents retention policy as a signed, versioned record in the
chain, and none warns on shrinking a previously declared value.
The demand side is regulatory and explicit: EU AI Act Art. 19 (and
Art. 26(6) for deployers) require high-risk-system logs to be kept
at least six months; NIST SP 800-53 AU-11 requires audit records to
be retained per the organisation's retention policy. Classification:
DIFFERENTIATED (signed policy-as-record + shrink warnings), demand-
backed (Art. 19 floor, AU-11).

## Design

### Single source of truth: `agenttrace/retention.py`

`effective_retention(events, anchors_path=None) -> dict` is the one
derivation. `get_retention(store_path, anchors_path=None)` loads the
store and delegates; the evidence renderer consumes the same
function over the events it already gathered. No second derivation
may be added elsewhere.

The effective state folds every `policy_change` event in chain
order — a later event overrides only the fields it carries
(`attest.set_policy` omits unset fields, so a legal-hold-only change
must not clear a previously set retention):

```json
{
  "configured": true,
  "retention_days": 365,
  "source_seq": 12,
  "effective_from": "2026-12-15T…",
  "legal_hold": false,
  "legal_hold_seq": null,
  "anchored": true
}
```

- `retention_days` / `source_seq`: the value, and the seq of the
  `policy_change` event that set it (the declaration's address in
  the record). Both `None` when no policy event sets retention.
- `legal_hold` / `legal_hold_seq`: same fold for the hold flag.
- `anchored`: whether the retention-setting event is covered by a
  signed anchor — i.e. some anchor entry's `event_count` reaches
  its seq. `None` when no anchors path is given or no retention is
  configured (the question does not arise); `False` when anchors
  were given and do not reach it.

### Setting: `set_retention(store_path, days, anchors_path=None)`

Records through the existing mechanism — `attest.set_policy`, an
ordinary chained `policy_change` event. No new event type, no new
storage. Returns `{"event": <stored event>, "warnings": [...],
"retention": <effective state after recording>}`.

Validation: `days` must be a positive integer; anything else raises
`ValueError` before anything is written.

Warnings (returned, never blocking — the operator owns the policy;
the tool's job is to make the consequence impossible to miss):

1. **EU floor.** `days < 180` warns that the value is below the
   ~6-month floor of EU AI Act Art. 19 (180 days is the working
   constant; the bundle's historical default declaration is 183).
2. **Anchored shrink.** If any *anchor-covered* `policy_change`
   event declared a retention **higher** than the new value, warn
   that the earlier anchored (signed) declaration said more, naming
   its seq and value. An operator must not silently shrink a signed
   declaration: the old declaration stays in the chain and in the
   anchor log regardless — the warning exists so the shrink is a
   conscious, visible act, and the new (lower) value is itself
   recorded as a new event rather than an edit.

Warnings are computed from the state *before* the new event is
appended.

### Export honoring: `RETENTION.md`

`evidence._retention_text` derives its declaration from
`effective_retention` (same function, same fold) instead of its own
inline scan. Output shape is preserved: record period, event count,
retention basis (naming the source seq and legal-hold state),
retain-until date. One addition, present in every bundle:

- An explicit floor comparison line. Configured: "configured 365
  days — above the EU AI Act Art. 19 six-month floor" (or "below
  the … floor" when under 180). Unconfigured: the declaration keeps
  the historical default (183 days, the six-month floor as basis)
  and the line says no retention is configured in the record.

## Adversarial review

Attacker models: (a) an operator who wants a long retention on
paper and a short one in practice; (b) an operator who wants to
quietly shorten retention after an incident; (c) a bug in this
module.

1. **Shrink-after-anchor.** The anchored-shrink warning fires from
   the anchor log, not from the latest value: even if intermediate
   unanchored policy events lowered the value step by step, the
   comparison is against every anchor-covered declaration, so a
   staircase shrink still warns at the first step that crosses
   below a signed value. The anchored declaration itself cannot be
   edited without breaking the chain / anchor verification. ✔
2. **Warning fatigue / silent CLI.** Warnings are data (returned in
   the result dict), so a caller that ignores them is visibly
   ignoring them; the coordinator's CLI prints them. The module
   never blocks: a lawful reason to go below the floor can exist
   (the record may not be an EU high-risk system), and a tool that
   refuses would just be bypassed. Declared trade-off.
3. **Fold confusion.** Because `set_policy` omits unset fields, a
   naive "latest policy event wins wholesale" derivation would let
   a legal-hold toggle silently clear retention. The fold is
   per-field, and a test pins it. ✔
4. **Anchor coverage off-by-one.** Seqs are 1-based positions and an
   anchor's `event_count` is a count of covered events, so coverage
   is `event_count >= seq`. A test anchors a store mid-history and
   checks the flag both ways. ✔
5. **Bundle drift.** If `RETENTION.md` kept its own derivation, the
   CLI and the bundle could disagree about the same record. Both
   now consume `effective_retention`; a bundle test pins the
   configured value + floor line in the zip. ✔

## Honest limits

- AgentTrace *declares* retention and makes the declaration
  tamper-evident; it does not enforce it. Nothing in the tool
  deletes or rotates the store, and WORM / object-lock storage is
  the operator's (already stated in `RETENTION.md` itself).
- 180 days is a working constant for "at least six months"
  (Art. 19), not legal advice; the historical bundle default of
  183 days is unchanged for unconfigured records.
- Legal hold is reported as recorded state. This feature does not
  add hold-aware deletion (there is no deletion path to gate) —
  the hold flag's force comes from it being a signed, chained
  declaration an operator must answer for.
