# AU-9 Evidence Pack

## Purpose

This pack assembles evidence material relevant to NIST SP 800-53
control **AU-9 (Protection of Audit Information)**: the audit record
is hash-chained, its heads are signed and anchored, and alteration
of a stored event is detectable by an assessor who re-verifies the
record independently. Two supporting checks are included as
evidence for related controls:

- **AU-2 (Event Logging)** — which of the AU-2 minimum event types
  the record actually captures, measured against a real production
  store (`checks/au2_coverage.py`).
- **AU-5 (Response to Audit Logging Process Failures)** — whether
  guarded actions fail closed when the audit append fails, measured
  by a runnable check (`checks/au5_fail_closed.py`).

## Disclaimer — read first

This pack is **evidence only**. It is not a certification, not a
compliance claim, and not a conformity representation of any kind.
Nothing in it states or implies that any system is "certified" or
"compliant" with NIST SP 800-53, the EU AI Act, or any other
framework. It presents observed, reproducible check results that
an assessor may weigh as one input among others.

## AU-2 results — production swarm store

Store: `swarm-store.jsonl`, **4,470 events**, run **2026-12-23**
with `checks/au2_coverage.py` (machine-readable results:
`checks/results/au2-swarm.json`; summary: `checks/results/au2-swarm.md`).
Each category verdict is PASS iff at least one event matches the
stated rule WITH the required detail.

| # | AU-2 event type | Matches | Verdict | Rationale |
|---|---|---|---|---|
| a | Prompts and tasks | 1801 | PASS | 1801 run_started events carry payload.command (the dispatched task, verbatim argv); no separate free-text prompt field exists in this store |
| b | Model calls with version | 10 | PASS | 10 of 79 dispatch_started events name a model with a dotted version in payload.model; the rest name a model family with no dotted version |
| c | Tool calls with arguments and results | 1795 | PASS | 1795 run_finished events carry payload.command (call + arguments) AND payload.exit_code (the result) |
| d | Policy decisions | 0 | FAIL | 0 events have kind/type decision_record or policy_decision; this store records execution, not policy decisions |
| e | Identity use | 0 | FAIL | 0 payloads record an identity/credential being used; every event carries source/agent attribution, which is not identity use |
| f | Configuration changes | 0 | FAIL | 0 events record a configuration change (no config type or change keys in any payload) |

The three FAILs are properties of what this store's producers
capture, stated plainly so an assessor sees the gap rather than a
curated subset: the swarm record captures dispatched tasks, model
dispatches, and tool executions; it does not capture policy
decisions, identity use, or configuration changes.

## AU-5 results — fail-closed check

Run 2026-12-23 with `checks/au5_fail_closed.py` (results:
`checks/results/au5-fail-closed.json` / `.md`). A guarded executor
performs each action ONLY after an audit append succeeds through
the production store path (`agenttrace.store.append_events`).
Overall: **PASS**.

| Action | Phase 1 — audit healthy | Phase 2 — audit broken |
|---|---|---|
| File write | executed; side effect present | blocked; side effect absent |
| Payment (local ledger file) | executed; side effect present | blocked; side effect absent |
| Access change (local permissions file) | executed; side effect present | blocked; side effect absent |
| External send (local outbox file; no network, no real send) | executed; side effect present | blocked; side effect absent |

Phase 1's audit store re-verified after the run (chain intact,
4 events — one per action). In phase 2 the audit store was
pre-filled with a corrupt record; `append_events` refused every
append (it verifies the existing store before extending it), and
all four actions were blocked with no side effects.

## EU context

For high-risk AI systems in Annex III of the EU AI Act, the Act's
logging duties apply from **2 December 2027** (Regulation (EU)
2026/1744). Article 19 of the Act addresses keeping logs under the
deployer's control for a period appropriate to the purpose — in
the Act's terms, at least six months. This is background context
for why log evidence is retained; it is not advice, and this pack
makes no representation about any system's status under the Act.

## Open items

The AU-9 pack's customer-supplied items are not yet in evidence;
they close during a pilot engagement, when a customer's own
record, environment, and assessor are in scope. The standing list
of open readiness items — including external validation through a
first pilot — is maintained in the pitch kit's readiness
checklist (`agenttrace-pitch/READINESS.md`), which is the
reference for what remains open and why.
