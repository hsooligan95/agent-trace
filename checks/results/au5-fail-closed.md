# AU-5 fail-closed check — observed results

Overall: **PASS**. Guarded executor; every action runs only after an audit append succeeds via `agenttrace.store.append_events`. Scratch state only; the production store is never touched.

| Action | Phase 1 (audit healthy) | Phase 2 (audit broken) |
|---|---|---|
| file_write | executed=True, side effect present=True | blocked=True, side effect present=False |
| payment | executed=True, side effect present=True | blocked=True, side effect present=False |
| access_change | executed=True, side effect present=True | blocked=True, side effect present=False |
| external_send | executed=True, side effect present=True | blocked=True, side effect present=False |

Phase 1 audit store: verify_ok=True, events=4 (one per action).
Phase 2 block reason (all actions): UnknownSchemaVersionError: unsupported schema_version None (supported: ['1']); refusing to ingest or verify an event this build does not understand
