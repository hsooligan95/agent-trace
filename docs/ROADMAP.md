# Roadmap — what the evidence says to build, in what order

This roadmap comes from two December 2026 research passes over the
competitive field — a documentation-level audit of Langfuse, LangSmith,
Arize Phoenix, Braintrust, Helicone, AgentOps, AWS Bedrock AgentCore
and halo-record, plus a primary-source read of the rules buyers are
actually assessed against (EU AI Act Art. 12/19, NIST SP 800-53 AU
family, NIST AI RMF, SOC 2 CC7). The honest headline: the observability
incumbents document **no** audit-axis cryptography at all — their
"audit logs" are admin-plane records — and the one open-source peer on
this axis (halo-record) is a library, not a product. The gap is real;
so are the counterarguments, which are listed with the plan.

## Shipped (December 2026)

- **Evidence pack + assessor bundle** — generated from a verification
  run; a broken record can only produce a NOT VERIFIED pack. Control
  mapping with declared gaps, failed runs, recorded cost, redaction
  evidence, retention declaration. (`agenttrace evidence`, `bundle`)
- **Self-verifying HTML pack** — the record re-verifies itself in the
  assessor's browser; no install, no server, no secret.
- **Merkle inclusion proofs** — prove one event is in the signed
  record without disclosing the rest. (`agenttrace prove`)
- **RFC 3161 trusted timestamps** on anchor signatures.
  (`agenttrace anchor --tsa`)
- **Attestations in the record** — coverage statements (including what
  was *not* captured), policy snapshots and retention/legal-hold
  changes, human approval receipts bound to an action's hash.
  (`agenttrace coverage`, `policy`, `approve`)

## Next

- **Decision-provenance graph** — an explicit, exportable chain from
  tool output → decision → action, with the policy snapshot in force
  linked in. AU-3 and AI RMF MANAGE 4.1 both ask for reconstruction;
  the decision records exist, the linked export does not yet.
- **Witness via a public transparency log** — publishing anchors to a
  Rekor-style public log as an alternative witness, so the witness
  lives somewhere with other people's monitors watching it.
- **Per-decision cost sealing** — producers already can emit cost;
  the missing piece is a first-class cost event type with per-customer
  sealed totals for chargeback.

## Later / specced, not yet built

- **Crypto-shredded erasure** — per-subject keys so a GDPR erasure
  destroys the key, keeps the chain verifiable, and issues a signed
  erasure receipt. Highest risk item here: it touches the record
  format, so it gets a full spec and adversarial review before code.
- **Deterministic replay verification** — TraceReplay reconstructs
  state; the upgrade is a replay *verdict*: re-executing a recorded
  run against its recorded tool outputs and reporting divergence.

## The counterarguments, kept on purpose

- The EU AI Act requires logs and six-month retention — **not**
  tamper-evidence. The strongest regulatory hook is NIST AU-9
  (protect audit information from modification and deletion), and the
  pitch leads with it.
- AWS gives platform answers (CloudTrail validation, S3 Object Lock)
  that may satisfy a given reviewer without any agent-specific tool.
  The wedge is that those say nothing about agent *decisions*.
- Practitioner demand evidence is thinner than vendor/regulatory
  evidence: practitioners ask for exportable evidence, retention,
  replay and cost — outcomes, not mechanisms. The product sells
  outcomes; the cryptography is how it keeps the promise.
- halo-record exists and is good. The defensible ground is the
  combination as one runnable, verifiable system — and the pilot
  service around it.
