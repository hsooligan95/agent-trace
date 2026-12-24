# AU-2 coverage — production swarm store

Store: `swarm-store.jsonl` — 4,470 events. Run: 2026-12-23.
Check: `checks/au2_coverage.py` (machine results: `au2-swarm.json`).

| # | AU-2 event type | Matches | Verdict | Rationale |
|---|---|---|---|---|
| a | Prompts and tasks | 1801 | PASS | 1801 run_started events carry payload.command (the dispatched task, verbatim argv); no separate free-text prompt field exists in this store |
| b | Model calls with version | 10 | PASS | 10 of 79 dispatch_started events name a model with a dotted version in payload.model; the rest name a model family with no dotted version |
| c | Tool calls with arguments and results | 1795 | PASS | 1795 run_finished events carry payload.command (call + arguments) AND payload.exit_code (the result) |
| d | Policy decisions | 0 | FAIL | 0 events have kind/type decision_record or policy_decision; this store records execution, not policy decisions |
| e | Identity use | 0 | FAIL | 0 payloads record an identity/credential being used; every event carries source/agent attribution, which is not identity use |
| f | Configuration changes | 0 | FAIL | 0 events record a configuration change (no config type or change keys in any payload) |
