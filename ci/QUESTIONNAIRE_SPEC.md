# Security-questionnaire mapper (CAIQ/SIG-style) — spec

## Problem

Security reviews do not ask for an evidence pack; they ask
questionnaires — CAIQ, SIG, and vendor variants of the same control
questions. The buyer then hand-transcribes answers from whatever
evidence they can find, and the answers are assertions. AgentTrace's
record can do better for the questions that are *about the record
itself*: every answer can be derived from live, verified state at
generation time, with a pointer an assessor can re-check. No
observability vendor in the 2026-12-15 competitor research
(research-web.md) documents a CAIQ/SIG auto-answer mapper, and none
ships even the control-mapped evidence pack this builds on.

## Design

`agenttrace/questionnaire.py`:

- `build_questionnaire(store_path, anchors_path=None,
  witness_path=None) -> dict` — verifies first, inventories second,
  answers last. It reuses `evidence.gather` (chain via
  `store.verify`, anchors via `verify_against_anchors`, witness via
  `verify_witness`) so the questionnaire can never disagree with the
  evidence pack about whether the record verifies.
- `render_markdown(q: dict) -> str` — the human artifact: verdict
  banner, answered / not-evidenced counts, then one row per question
  with its status, derived answer, and evidence pointer.

Each question dict carries: `id`, `area`, `framework` (always
labelled "CAIQ/SIG-style" — these are style mappings to the closest
control area, not the official CAIQ or SIG instruments, and the
reference gives the CAIQ v4 domain / SIG area honestly at domain
granularity rather than inventing item numbers), `question`,
`status` (`ANSWERED` or `NOT EVIDENCED`), `answer`, and `evidence`
(seq numbers, anchor ids, or the verification result backing it).

## Areas and derivation rules (hard)

Answers come from live state only — never from configuration the
record does not contain, and never from a claim the record cannot
back right now:

- **(a) Audit logging integrity / tamper-evidence** — chain answer
  only when `store.verify` passes at generation time; signed-anchor
  answer only from the anchor verification result (an anchored
  prefix with an unsigned tail is answered as exactly that).
- **(b) Log retention** — the retention answer is the record's
  actual `retention_days` from its *latest* `policy_change` event,
  or NOT EVIDENCED when no policy event sets one. Legal hold is a
  separate question with the same rule. No default is ever invented.
- **(c) Access control & erasure / data-subject rights** — erasure
  is ANSWERED only when `erasure_receipt` events exist (seqs,
  shredded-event counts, key fingerprints); encrypted-subject
  capture is ANSWERED only when envelope payloads are present.
- **(d) Change control / policy management** — policy snapshots
  (`policy_snapshot` events, with file digest) and approval
  receipts (`approval_receipt` events, approver + decision + the
  action hash they bind) each answer only when present.
- **(e) Incident evidence & investigation support** — failed runs
  are enumerated from `run_finished` events (a verified record with
  zero failures answers "none", which is itself evidence);
  completeness/coverage is ANSWERED only when a
  `coverage_attestation` event exists.
- **(f) Independent witnessing / timestamping** — witness answer
  only when `verify_witness` passes on a supplied witness log;
  RFC 3161 answer only when the latest anchor carries a token whose
  imprint verifies (`tsa.verify_timestamp`); Rekor answer only when
  `rekor` records exist in the witness log. Presence is never
  upgraded to a network re-verification the mapper did not run.
- **(g) Cost / accountability records** — cost answers from
  first-class `cost_record` events summed with
  `costing.customer_totals`; the sealed-total answer only when
  `costing.verify_seal` re-derives the latest seal successfully.

## Degradation rule

A broken or tampered record degrades everything: when the chain
fails, every question is NOT EVIDENCED and the integrity answer
names the failing seq and the verifier's detail. A questionnaire
that answers from an unverified record would be manufacturing
assurance — the one thing this feature exists to avoid. Individual
failed checks (anchor, witness, seal) degrade only their own
questions, with the failure detail quoted in the answer.

## Non-goals

No official CAIQ/SIG workbook export (the Markdown is the artifact;
spreadsheet generation is a later, mechanical step), no answers to
questions the record is not about (organisational controls, HR,
physical security — a questionnaire mapper that invents those is
worse than one that omits them), no new event types, no network
calls (Rekor/TSA *records* are read; nothing is fetched or
submitted), no changes to the store/anchor/witness formats.

## Honest limits

ANSWERED means "this record, verified just now, evidences this" —
not "the organisation is compliant". Completeness is bounded by
what producers emit; retention answers state the policy recorded
in the chain, not proof the operator honoured it in their archive.
