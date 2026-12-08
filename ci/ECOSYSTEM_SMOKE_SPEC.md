# Ecosystem smoke phase — spec (2026-12-07)

## Problem
The nightly drill proves agent-trace plus its six producers end to end.
The other nine ecosystem repos (cred-broker, context-vault,
mission-control, mcp-cloud-explorer, rag-evaluation-harness,
agent-flightsim, ato-in-a-box, agentcore-port, pulumi-serverless-stack)
are built and tested at build time only — nothing re-proves them, so
"the ecosystem works" decays silently.

## Change
Add a smoke phase to the nightly drill, with NO workflow-file change
(the workflow already just calls ci/run_drill_ci.sh):

1. New `ci/ecosystem_smoke.py`:
   - Clones each of the nine repos fresh (depth 1, main) into the
     portfolio dir if absent (CI) or reuses local checkouts.
   - Ensures two SUPPORT checkouts exist in the portfolio dir (not
     smoke subjects): agent-trace (several ecosystem repos import
     `agenttrace`; pytest runs with it on PYTHONPATH, the same way
     the drill wires siblings) and factory-floor-agent (agentcore-port
     resolves it as a sibling). In CI both are already checked out by
     the workflow.
   - Runs ONE honest check per repo, bounded by a 300s timeout each:
     - Python repos (7): fresh venv; install requirements.txt if
       present, then editable install (--no-deps); install pytest;
       run the repo's own pytest suite.
     - mcp-cloud-explorer: `npm ci`, `npm run build`, `npm run smoke`
       (the repo ships its own smoke script).
     - pulumi-serverless-stack: `npm ci`, `npm run typecheck`
       (tsc --noEmit; a real deploy needs AWS credentials and is out
       of scope for a smoke check — typecheck is the honest offline
       check, and the status file says so).
   - Writes a results JSON (per-repo status, check, duration, output
     tail) to the drill output dir. Never raises: every failure is
     recorded as data.
2. `ci/run_drill_ci.sh`: run the smoke phase after the drill run and
   before make_status, placing results at
   `<OUT_DIR>/ecosystem-smoke.json`. A smoke failure must NOT abort
   the script before make_status records it.
3. `ci/make_status.py`: if the results file exists, embed it as the
   `ecosystem_smoke` section of ci/last-drill.json (per-repo lines +
   passed/failed counts). If any repo failed, still write the status
   (the failure is witnessed in the repo) and then exit non-zero so
   the nightly run is red — same philosophy as the anchor-failure
   path. If the file is absent (local runs without the phase), the
   section is omitted and behavior is unchanged.

## Acceptance
- Local run of the smoke phase: all nine repos checked, results JSON
  written, real outcomes reported (a genuinely failing suite is a
  finding, not a script bug to hide).
- One manual CI dispatch with the new code: run completes,
  ci/last-drill.json contains `ecosystem_smoke` with nine entries,
  and the anchor chain still verifies.
- No workflow-file edit (the maintenance PAT cannot push one; the
  phase rides the existing run_drill_ci.sh entry point).
