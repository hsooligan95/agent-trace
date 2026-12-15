# Hermes / shell-agent integration

For agents driven from shell scripts (Hermes dispatch wrappers,
cron glue, CI jobs) where no Python emitter can run in-process.
This is INTEGRATION.md Step 2 with the emitter written for you.

## Emit

```sh
. /path/to/agent-trace/integrations/hermes/emit-drop.sh

export AGENTTRACE_DROP="$HOME/agenttrace-drop/hermes.jsonl"   # append-only
# Optional: set once per dispatch run so its events share a trace.
export AGENTTRACE_TRACE_ID="trace-hermes-$(date -u +%Y%m%d%H%M%S)"
export AGENTTRACE_SOURCE="hermes"

agenttrace_emit dispatch_started '{"model": "nvidia/nemotron-3-ultra", "tier": "standard", "task": "nightly-summary"}'
# ... run the dispatch ...
agenttrace_emit dispatch_finished '{"exit_code": 0, "duration_s": 42.1}'
```

Notes:

- The payload argument is inserted verbatim — pass a JSON object
  literal, single-quoted. Keep secrets out of payloads; the store
  redacts known key/token/secret shapes at ingest, but a dispatch
  log is evidence, not a vault.
- Drop lines are loose records: missing core fields are filled at
  ingest (trace id / source from the environment above, then from
  the ingest command's flags, then documented defaults).
- Several processes may append to the same drop file; ingest sorts
  each batch into timestamp order.

## Ingest

Run wherever the store lives (idempotent — safe on a schedule):

```sh
agenttrace ingest --store <store.jsonl> \
    --drop "$HOME/agenttrace-drop/hermes.jsonl" --source hermes
agenttrace verify --store <store.jsonl>
```

Or wrap the whole dispatch in `agenttrace-run` (INTEGRATION.md
Step 1): the wrapper exports the three variables itself and
ingests the drop file when the command exits.

## Provenance

`tests/test_hermes_emitter.py` sources this exact script, emits
lines the way a dispatch wrapper would, ingests them, and checks
the resulting store verifies — the kit is covered by the suite,
not just documented.
