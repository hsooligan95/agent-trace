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
- **Checkpoint verification for Rekor records** — the declared
  gap above is closed: `--check-rekor` now also verifies the
  checkpoint (signed tree head) signature against Rekor's
  published log key, so the full chain — anchor signature, Rekor
  body binding, RFC 6962 inclusion, log-signed checkpoint —
  verifies end to end. Verified live against the production
  swarm anchor's entry (log index 4430772253).
  (spec: ci/REKOR_CHECKPOINT_SPEC.md) — DIFFERENTIATED: no
  observability product documents anchored-record verification
  at all; Sigstore's own clients verify checkpoints, but not as
  part of an agent-record audit chain.
- **Security-questionnaire mapper (CAIQ/SIG-style)** — 15 control
  questions answered from the record's live verified state, each
  with its evidence pointer; anything the record cannot support
  is answered NOT EVIDENCED, and a broken chain degrades every
  answer. (`agenttrace questionnaire`;
  spec: ci/QUESTIONNAIRE_SPEC.md) — DIFFERENTIATED: no
  docs-checked observability vendor documents a questionnaire
  mapper; Vanta/Drata-class tools answer from their own control
  state, not from a verified agent-action record.
- **Retention configurator** — retention as a policy event in the
  record: show/set with the EU AI Act Art. 19 floor comparison,
  a warning (never a block) below the floor or when shrinking an
  anchor-covered value, and the bundle's RETENTION.md derived
  from the same effective value. (`agenttrace retention`;
  spec: ci/RETENTION_SPEC.md) — DIFFERENTIATED: competitor
  retention is a mutable, plan-tiered setting; none documents it
  as a signed, versioned record.
- **Evidence-pack PDF with auditor signature block** — the pack
  as a printable PDF (standard-library generator, no new
  dependency) ending in a signature block with the head hash,
  anchor reference and verdict printed for cross-checking; a NOT
  VERIFIED pack is stamped so it cannot look signable.
  (`agenttrace evidence --format pdf`) — DIFFERENTIATED: the
  closest peer ships a self-verifying HTML report; no
  docs-checked vendor ships a signable PDF pack.
- **Erasure verification report** — every `erasure_receipt` in a
  record re-verified (chain intact, destroyed key absent by
  fingerprint, envelopes still undecryptable, counts matching)
  as a standalone attestation with the method's limits stated.
  (`agenttrace erase report`) — UNIQUE among the docs-checked
  set: none documents re-verifying a completed erasure.
- **Sealed costs in the dashboard** — the overview re-verifies
  the record's cost seal and shows its per-customer totals; a
  drifted seal shows SEAL UNVERIFIED, and a record with no seal
  says so explicitly. — DIFFERENTIATED: cost dashboards are
  commodity; sealed, re-verified totals bound to the anchored
  record are documented for none of the checked vendors.
- **LangChain + CrewAI producers** — callback/step producers
  writing framework runs into the record with the frameworks' own
  correlation IDs preserved (CrewAI emits none — one listener,
  one trace, no invented linkage). (`agenttrace.producers`) —
  TABLE-STAKES, labelled honestly: every observability vendor
  ships framework integrations; the differentiation is the
  record they feed, not the adapters.
- **Redaction verification report** — the record's redaction
  claims re-proven after the fact: every stored payload re-run
  through the capture scrubber (a further firing = incomplete
  redaction; an unrecorded event that would fire = an un-redacted
  match, named by seq), recorded pattern classes and match counts
  checked against the tokens present. Honest limits printed:
  "no match" means no *known-pattern* match, not a proof no PII
  exists. (`agenttrace redact-report`) — DIFFERENTIATED:
  gateways and observability tools document capture-time masking;
  none documents a verifier for a stored record's claims.
- **Base-install anchor fallback (bug fix)** — on an install
  without the `cryptography` package, `setup` and the default
  `anchor` no longer die with a traceback: with no Ed25519 key
  present they fall back to HMAC as designed, and an explicitly
  Ed25519 setup gets the plain-language signing-extra error.

## Next

- **PyPI publication.** The package is release-ready (artifacts
  build, metadata checks pass, a clean-environment install runs
  the full demo); publishing needs the maintainer's PyPI token —
  the one step that cannot be automated from here.
- **Buyer evidence before more mechanism.** The Critic's standing
  verdict — the combination is unowned, the buyer evidence is
  zero — still governs: the hosted evidence vault stays sequenced
  after pilot signal, deliberately not built.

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
