# PyPI distribution name decision — AgentTrace

Decided 2026-12-26. **Chosen: `agenttrace-evidence`** (normalized form the
same; artifact files use `agenttrace_evidence`). Import `agenttrace` and
commands `agenttrace`, `agenttrace-run` are unchanged. Nothing was uploaded,
registered, committed or pushed.

## Why this name

- Available: 404 on both PyPI endpoints, as were the three near-variants checked.
- Keeps the AgentTrace name.
- "Evidence" is the spec's assessor-facing term (`docs/EVIDENCE.md`, evidence
  pack). It covers records, chain, anchors and witnesses together, where the
  other spec words each name one part.
- Fits NIST AU-9 evidence without claiming AU-9 compliance.
- Not the name of any listed competitor: Tracekit, SealedRun, Logsiegel,
  AgentProof, ZizkaDB.

Known weakness: `agent-evidence` is taken by another project ("Evidence capture
primitives for autonomous agent systems."). It is a neighbour, not the same
name. The closest alternatives have the same problem: `agent-audit`,
`agent-record` and `agent-ledger` are all taken by agent tools.

## Why the others lost

| Runner-up | Why it lost |
|---|---|
| `agenttrace-audit` | Reads as a tool that audits, like `pip-audit`; "audit" is not a core spec term; `agent-audit` is a taken security scanner for AI agents |
| `agenttrace-control` | Suggests controlling agents, not recording them |
| `agenttrace-record` / `-records` | Close to competitor wording ("SealedRun Record") and to the taken `agent-record`, a tamper-evident recorder for agent runs |
| `agenttrace-chain` | Suggests blockchain; names one mechanism |
| `agenttrace-verify` / `-verifier` | Sounds like only the verifier; `rust/agenttrace-verify` already uses the name |
| `agenttrace-anchor`, `-witness` | Each names one component |
| `agenttrace-ledger` | Not a spec term; suggests finance or blockchain; `agent-ledger` is taken |
| `agenttrace-au9` | Too narrow; can read as a compliance claim |
| `agenttrace-assurance`, `-integrity`, `-provenance` | Broader or more technical than "evidence", and not the assessor-facing term |
| `agent-evidence-chain`, `-pack` | Drop the product name and extend the taken `agent-evidence` |
| `agentwitness` | TAKEN on PyPI |
| `agenttrail`, `swarmverify`, `auditwitness`, `chainwitness` | Drop the product name; `agent-trail` is also taken |

## Rename packet

Found: `~/agent-reports/agenttrace-rename-packet-dec22/`, plus later
`agenttrace-rename-*-dec22` folders. How its conventions were applied:

- Followed: change the distribution name only and keep `import agenttrace`;
  record the exact lowercase spelling; keep a dated lookup; build locally;
  install in a clean environment; run the tests; no publishing.
- Its shortlisted names, and those of the later folders, were added to the check.
- Differs: the packets leave the pick to Andrew. This task's instructions asked
  for the pick to be made here, so it was. The packet itself ranked
  `agenttrace-audit` first and `agenttrace-evidence` second.
- Differs: later folders narrowed the choice to `agenttrail`, `agentwitness`
  and `swarmverify`, and want GitHub, trademark and domain checks before
  migration. Those three checks were NOT run: UNKNOWN.
- Not done: updating every install command (packet step 9). See the next section.
- AU-9 status is unchanged by this rename: the packets mark it NOT COMPLETE.

## Old install name still in the code

These still name the old distribution. They were left alone because this task
covered only the pyproject name and PUBLISH.md. PyPI's `agenttrace` 0.1.2 is an
unrelated project that also installs an `agenttrace` package and ships
`agenttrace/__init__.py` and `agenttrace/cli.py`, so installing both would
overwrite files.

- `agenttrace/evidence.py:668` — printed in every generated evidence pack, so
  it tells assessors to install the wrong tool. Most important.
- `agenttrace/anchor.py:187`, `agenttrace/erasure.py:53`,
  `agenttrace/rekor.py:311` — error messages, `pip install "agenttrace[signing]"`
- `docs/FAQ.md:12`, `README.md:301` — same command
- Comments and docstrings: `agenttrace/anchor.py:177,220`,
  `agenttrace/erasure.py:20`, `ci/ASYMMETRIC_ANCHOR_SPEC.md:43`
- `tests/test_no_crypto_fallback.py:158` — asserts the old message

Changing the code means rebuilding the artifacts.

## Limits of the evidence

A 404 means no visible project at that moment. It does not reserve the name, and
PyPI can still refuse a name at upload. Whether it would is UNKNOWN until then.

## Verbatim PyPI evidence

Copy of `pypi-name-checks.txt`:

```text
PyPI name checks - run 2026-12-26T06:00:53+00:00
Method: HTTP GET, no auth. PEP 503 folds case and runs of - _ . to one name, so
hyphen/underscore/dot spellings are ONE name and share one check. The
no-separator spelling is a DIFFERENT PEP 503 name and is checked separately.
/simple/ is checked too: a registered project with no releases can 404 on JSON.
404 means no visible project; PyPI can still refuse a name at upload
(prohibited or too similar to an existing one).

[CANDIDATE] agenttrace-evidence
GET https://pypi.org/pypi/agenttrace-evidence/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttrace-evidence/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-evidence] agenttraceevidence
GET https://pypi.org/pypi/agenttraceevidence/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttraceevidence/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-evidence] agent-trace-evidence
GET https://pypi.org/pypi/agent-trace-evidence/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agent-trace-evidence/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-evidence] agenttrace-evidences
GET https://pypi.org/pypi/agenttrace-evidences/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttrace-evidences/
  HTTP 404
  => AVAILABLE (404 on both)

[CANDIDATE] agenttrace-record
GET https://pypi.org/pypi/agenttrace-record/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttrace-record/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-record] agenttracerecord
GET https://pypi.org/pypi/agenttracerecord/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttracerecord/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-record] agent-trace-record
GET https://pypi.org/pypi/agent-trace-record/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agent-trace-record/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-record] agenttrace-records
GET https://pypi.org/pypi/agenttrace-records/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttrace-records/
  HTTP 404
  => AVAILABLE (404 on both)

[CANDIDATE] agenttrace-chain
GET https://pypi.org/pypi/agenttrace-chain/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttrace-chain/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-chain] agenttracechain
GET https://pypi.org/pypi/agenttracechain/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttracechain/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-chain] agent-trace-chain
GET https://pypi.org/pypi/agent-trace-chain/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agent-trace-chain/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-chain] agenttrace-chains
GET https://pypi.org/pypi/agenttrace-chains/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttrace-chains/
  HTTP 404
  => AVAILABLE (404 on both)

[CANDIDATE] agenttrace-verify
GET https://pypi.org/pypi/agenttrace-verify/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttrace-verify/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-verify] agenttraceverify
GET https://pypi.org/pypi/agenttraceverify/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttraceverify/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-verify] agent-trace-verify
GET https://pypi.org/pypi/agent-trace-verify/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agent-trace-verify/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-verify] agenttrace-verifier
GET https://pypi.org/pypi/agenttrace-verifier/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttrace-verifier/
  HTTP 404
  => AVAILABLE (404 on both)

[CANDIDATE] agenttrace-anchor
GET https://pypi.org/pypi/agenttrace-anchor/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttrace-anchor/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-anchor] agenttraceanchor
GET https://pypi.org/pypi/agenttraceanchor/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttraceanchor/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-anchor] agent-trace-anchor
GET https://pypi.org/pypi/agent-trace-anchor/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agent-trace-anchor/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-anchor] agenttrace-anchors
GET https://pypi.org/pypi/agenttrace-anchors/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttrace-anchors/
  HTTP 404
  => AVAILABLE (404 on both)

[CANDIDATE] agenttrace-witness
GET https://pypi.org/pypi/agenttrace-witness/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttrace-witness/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-witness] agenttracewitness
GET https://pypi.org/pypi/agenttracewitness/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttracewitness/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-witness] agent-trace-witness
GET https://pypi.org/pypi/agent-trace-witness/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agent-trace-witness/
  HTTP 404
  => AVAILABLE (404 on both)

[CANDIDATE] agenttrace-ledger
GET https://pypi.org/pypi/agenttrace-ledger/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttrace-ledger/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-ledger] agenttraceledger
GET https://pypi.org/pypi/agenttraceledger/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttraceledger/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-ledger] agent-trace-ledger
GET https://pypi.org/pypi/agent-trace-ledger/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agent-trace-ledger/
  HTTP 404
  => AVAILABLE (404 on both)

[CANDIDATE] agent-evidence-chain
GET https://pypi.org/pypi/agent-evidence-chain/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agent-evidence-chain/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agent-evidence-chain] agentevidencechain
GET https://pypi.org/pypi/agentevidencechain/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agentevidencechain/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agent-evidence-chain] agent-evidence-chains
GET https://pypi.org/pypi/agent-evidence-chains/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agent-evidence-chains/
  HTTP 404
  => AVAILABLE (404 on both)

[CANDIDATE] agent-evidence-pack
GET https://pypi.org/pypi/agent-evidence-pack/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agent-evidence-pack/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agent-evidence-pack] agentevidencepack
GET https://pypi.org/pypi/agentevidencepack/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agentevidencepack/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agent-evidence-pack] agent-evidence
GET https://pypi.org/pypi/agent-evidence/json
  HTTP 200  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  name: agent-evidence  version: 0.6.0
  summary: Evidence capture primitives for autonomous agent systems.
  project_url: https://pypi.org/project/agent-evidence/  home: None
GET https://pypi.org/simple/agent-evidence/
  HTTP 200
  => TAKEN

[CANDIDATE] agenttrace-au9
GET https://pypi.org/pypi/agenttrace-au9/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttrace-au9/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-au9] agenttraceau9
GET https://pypi.org/pypi/agenttraceau9/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttraceau9/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-au9] agent-trace-au9
GET https://pypi.org/pypi/agent-trace-au9/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agent-trace-au9/
  HTTP 404
  => AVAILABLE (404 on both)

[CANDIDATE] agenttrace-audit
GET https://pypi.org/pypi/agenttrace-audit/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:52 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttrace-audit/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-audit] agenttraceaudit
GET https://pypi.org/pypi/agenttraceaudit/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttraceaudit/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-audit] agent-trace-audit
GET https://pypi.org/pypi/agent-trace-audit/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agent-trace-audit/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-audit] agenttrace-audits
GET https://pypi.org/pypi/agenttrace-audits/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttrace-audits/
  HTTP 404
  => AVAILABLE (404 on both)

[CANDIDATE] agenttrace-control
GET https://pypi.org/pypi/agenttrace-control/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttrace-control/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-control] agenttracecontrol
GET https://pypi.org/pypi/agenttracecontrol/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttracecontrol/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-control] agent-trace-control
GET https://pypi.org/pypi/agent-trace-control/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agent-trace-control/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-control] agenttrace-controls
GET https://pypi.org/pypi/agenttrace-controls/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttrace-controls/
  HTTP 404
  => AVAILABLE (404 on both)

[CANDIDATE] agenttrace-assurance
GET https://pypi.org/pypi/agenttrace-assurance/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttrace-assurance/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-assurance] agenttraceassurance
GET https://pypi.org/pypi/agenttraceassurance/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttraceassurance/
  HTTP 404
  => AVAILABLE (404 on both)

[CANDIDATE] agenttrace-integrity
GET https://pypi.org/pypi/agenttrace-integrity/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttrace-integrity/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-integrity] agenttraceintegrity
GET https://pypi.org/pypi/agenttraceintegrity/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttraceintegrity/
  HTTP 404
  => AVAILABLE (404 on both)

[CANDIDATE] agenttrace-verifier
GET https://pypi.org/pypi/agenttrace-verifier/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttrace-verifier/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-verifier] agenttraceverifier
GET https://pypi.org/pypi/agenttraceverifier/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttraceverifier/
  HTTP 404
  => AVAILABLE (404 on both)

[CANDIDATE] agenttrace-provenance
GET https://pypi.org/pypi/agenttrace-provenance/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttrace-provenance/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-provenance] agenttraceprovenance
GET https://pypi.org/pypi/agenttraceprovenance/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttraceprovenance/
  HTTP 404
  => AVAILABLE (404 on both)

[CANDIDATE] agenttrace-records
GET https://pypi.org/pypi/agenttrace-records/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttrace-records/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrace-records] agenttracerecords
GET https://pypi.org/pypi/agenttracerecords/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttracerecords/
  HTTP 404
  => AVAILABLE (404 on both)

[CANDIDATE] agenttrail
GET https://pypi.org/pypi/agenttrail/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttrail/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of agenttrail] agent-trail
GET https://pypi.org/pypi/agent-trail/json
  HTTP 200  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  name: agent-trail  version: 0.1.0
  summary: Short description
  project_url: https://pypi.org/project/agent-trail/  home: None
GET https://pypi.org/simple/agent-trail/
  HTTP 200
  => TAKEN

[CANDIDATE] agentwitness
GET https://pypi.org/pypi/agentwitness/json
  HTTP 200  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  name: agentwitness  version: 0.1.0
  summary: Verifiable evidence for AI-assisted engineering
  project_url: https://pypi.org/project/agentwitness/  home: {'Homepage': 'https://agentwitness.dev', 'Issues': 'https://github.com/ConceptPending/agentwitness/issues', 'Repository': 'https://github.com/ConceptPending/agentwitness'}
GET https://pypi.org/simple/agentwitness/
  HTTP 200
  => TAKEN

[  near-variant of agentwitness] agent-witness
GET https://pypi.org/pypi/agent-witness/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agent-witness/
  HTTP 404
  => AVAILABLE (404 on both)

[CANDIDATE] swarmverify
GET https://pypi.org/pypi/swarmverify/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/swarmverify/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of swarmverify] swarm-verify
GET https://pypi.org/pypi/swarm-verify/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/swarm-verify/
  HTTP 404
  => AVAILABLE (404 on both)

[CANDIDATE] auditwitness
GET https://pypi.org/pypi/auditwitness/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/auditwitness/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of auditwitness] audit-witness
GET https://pypi.org/pypi/audit-witness/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/audit-witness/
  HTTP 404
  => AVAILABLE (404 on both)

[CANDIDATE] chainwitness
GET https://pypi.org/pypi/chainwitness/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/chainwitness/
  HTTP 404
  => AVAILABLE (404 on both)

[  near-variant of chainwitness] chain-witness
GET https://pypi.org/pypi/chain-witness/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/chain-witness/
  HTTP 404
  => AVAILABLE (404 on both)

[REFERENCE] agenttrace
GET https://pypi.org/pypi/agenttrace/json
  HTTP 200  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  name: agenttrace  version: 0.1.2
  summary: A lightweight and hackable tracing/evaluation framework for AI agents and language models
  project_url: https://pypi.org/project/agenttrace/  home: https://github.com/tensorstax/agenttrace
GET https://pypi.org/simple/agenttrace/
  HTTP 200
  => TAKEN

[REFERENCE] agent-trace
GET https://pypi.org/pypi/agent-trace/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agent-trace/
  HTTP 404
  => AVAILABLE (404 on both)

[REFERENCE] agenttraces
GET https://pypi.org/pypi/agenttraces/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agenttraces/
  HTTP 404
  => AVAILABLE (404 on both)

[REFERENCE] tracekit
GET https://pypi.org/pypi/tracekit/json
  HTTP 200  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  name: tracekit  version: 0.3.1
  summary: Reverse engineer ANY system from captured waveforms—analog or digital. Audio (THD/SNR), power (ripple/efficiency), RF, sensors, IoT protocols (UART/SPI/I2C/CAN), state machines, CRC recovery. IEEE-compliant (181/1241/1459/2414)
  project_url: https://pypi.org/project/tracekit/  home: {'Changelog': 'https://github.com/lair-click-bats/tracekit/blob/main/CHANGELOG.md', 'Discussions': 'https://github.com/lair-click-bats/tracekit/discussions', 'Documentation': 'https://github.com/lair-click-bats/tracekit/tree/main/docs', 'Homepage': 'https://github.com/lair-click-bats/tracekit', 'Issue Tracker': 'https://github.com/lair-click-bats/tracekit/issues', 'Repository': 'https://github.com/lair-click-bats/tracekit'}
GET https://pypi.org/simple/tracekit/
  HTTP 200
  => TAKEN

[REFERENCE] sealedrun
GET https://pypi.org/pypi/sealedrun/json
  HTTP 200  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  name: sealedrun  version: 0.10.1
  summary: SealedRun Record: canonicalization, hash chain, hybrid signatures and evidence bundles
  project_url: https://pypi.org/project/sealedrun/  home: {'Changelog': 'https://github.com/sealedrun/sealedrun/blob/main/CHANGELOG.md', 'Homepage': 'https://sealedrun.com', 'Issues': 'https://github.com/sealedrun/sealedrun/issues', 'Repository': 'https://github.com/sealedrun/sealedrun'}
GET https://pypi.org/simple/sealedrun/
  HTTP 200
  => TAKEN

[REFERENCE] logsiegel
GET https://pypi.org/pypi/logsiegel/json
  HTTP 200  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  name: logsiegel  version: 0.2.0
  summary: Tamper-evident, privacy-preserving event logs for AI systems (transparency-log style, no blockchain)
  project_url: https://pypi.org/project/logsiegel/  home: {'Changelog': 'https://github.com/logsiegel/logsiegel/blob/main/CHANGELOG.md', 'Documentation': 'https://logsiegel.com/en/', 'Homepage': 'https://logsiegel.com', 'Issues': 'https://github.com/logsiegel/logsiegel/issues', 'Repository': 'https://github.com/logsiegel/logsiegel', 'Verifier': 'https://logsiegel.com/verifier/'}
GET https://pypi.org/simple/logsiegel/
  HTTP 200
  => TAKEN

[REFERENCE] agentproof
GET https://pypi.org/pypi/agentproof/json
  HTTP 200  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  name: agentproof  version: 0.1.0
  summary: pytest-based behavioral testing framework for AI agents
  project_url: https://pypi.org/project/agentproof/  home: {'Documentation': 'https://github.com/praxiumlabs/agentproof#readme', 'Homepage': 'https://sarakdahal.com', 'Issues': 'https://github.com/praxiumlabs/agentproof/issues', 'Repository': 'https://github.com/praxiumlabs/agentproof'}
GET https://pypi.org/simple/agentproof/
  HTTP 200
  => TAKEN

[REFERENCE] zizkadb
GET https://pypi.org/pypi/zizkadb/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/zizkadb/
  HTTP 404
  => AVAILABLE (404 on both)

[REFERENCE] agent-audit
GET https://pypi.org/pypi/agent-audit/json
  HTTP 200  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  name: agent-audit  version: 0.20.0
  summary: Static security analyzer for AI agents — prompt injection, tool input validation, MCP config auditing, secret detection. 66 rules mapped to OWASP Agentic Top 10.
  project_url: https://pypi.org/project/agent-audit/  home: {'Bug Tracker': 'https://github.com/HeadyZhang/agent-audit/issues', 'Changelog': 'https://github.com/HeadyZhang/agent-audit/releases', 'Documentation': 'https://headyzhang.github.io/agent-audit/', 'Homepage': 'https://github.com/HeadyZhang/agent-audit', 'Repository': 'https://github.com/HeadyZhang/agent-audit'}
GET https://pypi.org/simple/agent-audit/
  HTTP 200
  => TAKEN

[REFERENCE] agent-ledger
GET https://pypi.org/pypi/agent-ledger/json
  HTTP 200  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  name: agent-ledger  version: 0.2.1
  summary: Idempotency and audit ledger for AI agent tool calls
  project_url: https://pypi.org/project/agent-ledger/  home: {'Documentation': 'https://github.com/rune0-dev/agent-ledger#readme', 'Homepage': 'https://github.com/rune0-dev/agent-ledger', 'Issues': 'https://github.com/rune0-dev/agent-ledger/issues', 'Repository': 'https://github.com/rune0-dev/agent-ledger'}
GET https://pypi.org/simple/agent-ledger/
  HTTP 200
  => TAKEN

[REFERENCE] agent-verify
GET https://pypi.org/pypi/agent-verify/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agent-verify/
  HTTP 404
  => AVAILABLE (404 on both)

[REFERENCE] agent-control
GET https://pypi.org/pypi/agent-control/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agent-control/
  HTTP 404
  => AVAILABLE (404 on both)

[REFERENCE] agent-provenance
GET https://pypi.org/pypi/agent-provenance/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agent-provenance/
  HTTP 404
  => AVAILABLE (404 on both)

[REFERENCE] agent-integrity
GET https://pypi.org/pypi/agent-integrity/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agent-integrity/
  HTTP 404
  => AVAILABLE (404 on both)

[REFERENCE] agent-record
GET https://pypi.org/pypi/agent-record/json
  HTTP 200  (server Date: Sat, 26 Dec 2026 06:00:53 GMT)
  name: agent-record  version: 0.1.0
  summary: Agent Record — tamper-evident flight recorder for AI agent runs
  project_url: https://pypi.org/project/agent-record/  home: {'Homepage': 'https://github.com/grapine-ai/agent-record', 'Issues': 'https://github.com/grapine-ai/agent-record/issues', 'Repository': 'https://github.com/grapine-ai/agent-record'}
GET https://pypi.org/simple/agent-record/
  HTTP 200
  => TAKEN

[REFERENCE] agent-witness
GET https://pypi.org/pypi/agent-witness/json
  HTTP 404  (server Date: Sat, 26 Dec 2026 06:00:54 GMT)
  body: {"message": "Not Found"}
GET https://pypi.org/simple/agent-witness/
  HTTP 404
  => AVAILABLE (404 on both)
```

## Fixed — 2026-12-26

The shipped install strings flagged below ("Old install name still in the
code") were updated the same day to name `agenttrace-evidence`
(`pip install agenttrace-evidence`; extras form
`pip install "agenttrace-evidence[signing]"`), the asserting test was
updated to match, and the distribution was rebuilt and re-verified
(see ~/workspace/proactivity/agenttrace-pypi-ready/VERIFY-2026-12-26.md,
fix addendum). The list in this document is kept as the record of the
original problem. Still NOT uploaded to PyPI.
