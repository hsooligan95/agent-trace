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
- **Decision-provenance graph** — the exportable chain from tool
  output → decision → action, with the policy snapshot in force
  linked in (its file digest rides on the edge). Links the payload
  itself names (call IDs, span parenting) are kept distinct from
  ordering inference, and labelled so in the export.
  (`agenttrace provenance`; spec: ci/PROVENANCE_SPEC.md)
- **Witness via a public transparency log** — anchors published to
  Sigstore's public Rekor log, a witness with other people's
  monitors watching it. The production swarm anchor (1,956 events)
  has been in the public log since 2026-12-15 — log index
  4430772253 — and its RFC 6962 inclusion proof verifies against
  the live tree. (`agenttrace witness --rekor`, `--check-rekor`;
  spec: ci/REKOR_WITNESS_SPEC.md)
- **Per-decision cost sealing** — a first-class `cost_record` event
  type (Decimal-exact amounts, optionally bound to a decision's
  seq) with per-customer totals sealed into the record: the seal
  commits the totals and a Merkle root over the cost events, and
  verification re-derives both. (`agenttrace cost`; spec:
  ci/COST_SEALING_SPEC.md)
- **Crypto-shredded erasure** — per-subject AES-256-GCM keys so a
  GDPR erasure destroys the key, keeps the chain verifiable, and
  records a signed-at-next-anchor erasure receipt. Built to the
  full spec + adversarial review written before the code.
  (`agenttrace erase`; ci/ERASURE_SPEC.md)
- **Deterministic replay verdict** — TraceReplay reconstructs
  state; the verdict re-derives every decision in a trace from its
  recorded inputs (groundedness claims recomputed against their
  threshold, canary records checked verbatim against the verdict
  event, gate decisions matched to their recorded tool calls) and
  reports VERIFIED / DIVERGED / UNVERIFIABLE per decision, plus a
  cross-run equivalence verdict. (`agenttrace replay-verdict`;
  spec: ci/REPLAY_VERDICT_SPEC.md)

## Next

Nothing is currently staged here: the December 2026 roadmap above
is fully built. What the evidence says to want next, honestly
bounded:

- **Buyer evidence before more mechanism.** The Critic's standing
  verdict — the combination is unowned, the buyer evidence is
  zero — still governs: the hosted evidence vault stays sequenced
  after pilot signal, deliberately not built.
- **Checkpoint verification for Rekor records.** The one declared
  cryptographic gap in what shipped: `--check-rekor` verifies
  inclusion proofs, not the signed tree head against Rekor's
  published log key.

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
