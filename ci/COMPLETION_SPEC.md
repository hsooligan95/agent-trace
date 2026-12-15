# Completion phase — spec (2026-12-14)

Closes every item INTEGRATION.md lists under "Known friction" plus
the stale README test count. Each item ships with tests; the suite
must pass in BOTH the working copy (with generated drill outputs)
and a fresh clone (fixtures only).

## 1. Wrapper stderr capture (agenttrace/run.py)
Today `--capture-output` records stdout lines as `stdout_line`
events (uncapped — the old 500-line note in INTEGRATION.md is stale
and is corrected), but the child's stderr is inherited and never
recorded, so a failing run's error text is missing from the record.
Add `--capture-stderr`: stderr is piped, recorded as `stderr_line`
events (redaction at append applies, as for every event), and
echoed to the wrapper's own stderr after the run. Exit-code and
chain behavior unchanged. Tests: a command writing to both streams
records both event types and keeps its exit code; without the flag
no `stderr_line` events appear.

## 2. Drop ingest: true-time order within a batch (agenttrace/ingest.py)
Drop lines from concurrent writers land in file order, not time
order. `ingest_drop` now stable-sorts the batch by each event's
`ts` before finishing: out-of-order timestamps are reordered,
equal/missing timestamps keep exact file order, and `drop_id`
(computed from the original line index) is unchanged, so
idempotency is unaffected. Test: a drop file with out-of-order
timestamps ingests in ts order; a file with identical timestamps
ingests in file order; re-ingest still adds zero.

## 3. Fresh-clone green suite (tests/)
`test_dashboard_replay.py` read generated stores under
`drill/output/` (gitignored) and failed on a fresh clone;
`test_replay.py` skipped. Freeze the two other drill stores the
tests use as fixtures (trace-drill-45d404d0 and
trace-drill-217a8fd6; trace-drill-11028023 is already frozen as
`tests/fixtures/drill-store.jsonl`) and point both test modules at
`tests/fixtures/`, keeping every existing assertion. The suite then
runs the drill-store tests everywhere, with no drill run required.

## 4. PyPI readiness (pyproject.toml, PUBLISH.md)
Complete the package metadata (project URLs, keywords, classifiers)
and verify sdist + wheel build and install from the built wheel.
Publishing itself needs Andrew's PyPI account/token — PUBLISH.md
records the exact two commands for when he provides it. README's
quickstart test count is updated to the real suite size.

## 5. Hermes emitter (integrations/hermes/)
The receiving side (drop ingest) is built; the missing piece is a
Hermes-side emitter. Ship `integrations/hermes/emit-drop.sh`: a
POSIX shell function/file that appends one AgentTrace drop line
(type + JSON payload, timestamped) to `$AGENTTRACE_DROP` or a
default drop path — no Python on the emitting side, per
INTEGRATION.md Step 2 — plus a README wiring it into a dispatch
script (source the file, call `agenttrace_emit <type> <json>`
around dispatches) and the ingest command that chains the drop
file into a store. Tested here by emitting real lines and
ingesting them into a store that verifies.

## Acceptance
- Full suite green in the working copy and in a fresh clone with
  no `drill/output/` directory.
- INTEGRATION.md "Known friction" rewritten to match reality.
- All changes pushed to GitHub main and read back.
