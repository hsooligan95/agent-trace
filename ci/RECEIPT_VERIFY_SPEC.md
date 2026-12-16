# Spec — external receipt verification (Nobulex / AGT bilateral receipts)

Status: approved build (2026-12-15, Cycle 4).
Problem: AgentTrace verifies only records it produced itself. The
Microsoft agent-governance-toolkit proposal #1249 (closed completed;
draft spec, author Arian Gogani, 2026-04-21) and the Nobulex
implementation define receipts a third party can verify "without
trusting the operator": bilateral Ed25519 signatures (pre- and
post-execution), a hash chain, and hashes over the RFC 8785 JCS
canonical form. This pass adds the verifier:
`agenttrace/receipts.py` + `agenttrace verify-receipt FILE
[--trust TRUSTFILE]`. No producer changes; AgentTrace still does
not EMIT this format.

## Input

One file, one of:

- a single JSON receipt object,
- a JSON array of receipt objects,
- JSONL, one receipt object per line (a receipt chain).

Three receipt shapes are accepted, dispatched by shape, because the
field is fragmented and no framework has adopted one as a standard
(the demand is real at practitioner level, unstandardised at
protocol level — see the Cycle 4 research note):

1. **Bilateral (AGT proposal profile)** — the primary shape:
   `receiptId`, `agentDid`, `timestamp`, `covenantHash`,
   `inputHash` (top-level, or `action.inputHash`), `decision`
   (`permit`/`deny`; `allow` also accepted), `authorizationHash`,
   `authorizationSignature`, `resultHash`, `resultSignature`
   (required when `decision` is permit; a deny receipt legitimately
   has no result), `previousReceiptHash`, `signerKeyId`.
2. **`decision_receipt` (Nobulex conformance shape)** — `v: 2`,
   `type: "decision_receipt"`, `algorithm: "ed25519"`, top-level
   `kid`, `payload` object, `signature` = lowercase hex Ed25519
   over the JCS canonical form of the whole envelope with
   `signature` removed. This is the shape the Nobulex driver in the
   shared conformance suite emits (see Test vectors).
3. **Acta envelope (draft-farley-acta-signed-receipts)** —
   `{payload, signature: {alg: "EdDSA", kid, sig}}`, signature =
   hex Ed25519 over the JCS canonical form of `payload`;
   `payload.previousReceiptHash` carries the chain link.

Signature encodings: hex (128 chars) or base64, auto-detected.
Hash fields: bare lowercase hex, or `sha256:`-prefixed.

## Canonicalization — RFC 8785 JCS, exactly

All hashes and signed bytes in this module are over the RFC 8785
JSON Canonicalization Scheme: object keys sorted by UTF-16 code
unit, no whitespace, strings escaped per JCS (only `"`, `\` and
control characters; lone surrogates as `\udXXX`), numbers per
ECMAScript `Number::toString` (shortest round-trip digits, decimal
notation in [1e-6, 1e21), exponent otherwise), UTF-8 output.

The repo's existing canonicalizer is NOT reused, honestly assessed:
`store.canonical()` is `json.dumps(sort_keys=True,
separators=(",", ":"))` — code-point key sorting, Python `repr`
number formatting (`1e-07`, not JCS `1e-7`), and `ensure_ascii`
escapes. It agrees with JCS on plain ASCII string/integer data —
which is why the published vectors below verify — and diverges on
floats, non-ASCII keys and control characters. JCS must be exact
or verification is meaningless, so `receipts.py` carries its own
`jcs_canonicalize()`. AgentTrace's own store format is unchanged.

## Bilateral signing payloads (profile definition)

The AGT proposal names the fields and the bilateral structure but
does not pin the exact signed bytes. This profile pins them; a
receipt from a producer using different signed bytes will FAIL
here, and that is stated, not hidden:

- `core` = `{agentDid, covenantHash, decision, inputHash,
  previousReceiptHash, timestamp}` (previousReceiptHash = `null`
  for the first receipt).
- `authorizationHash` must equal `sha256_hex(JCS(core))`, and
  `receiptId` must equal `authorizationHash`.
- `authorizationSignature` = Ed25519 over `JCS(core)` bytes,
  under the key pinned for `signerKeyId` (pre-execution).
- `resultHash`: if the receipt carries a `result` object, it must
  equal `sha256_hex(JCS(result))`; otherwise it is a
  producer-asserted digest whose FORMAT only is checked (the
  outcome data is not in the receipt — see Limits).
- `resultSignature` = Ed25519 over `JCS({authorizationHash,
  receiptId, resultHash})` bytes, same pinned key
  (post-execution).

For shapes 2 and 3 the signed bytes are the shapes' own published
constructions (above), not this profile.

## Chain linkage

`receipt_hash(r)` = `sha256_hex(JCS(r))` over the COMPLETE receipt
as received, signatures included. For every receipt after the
first, `previousReceiptHash` must equal `receipt_hash` of the
receipt before it (bare hex or `sha256:`-prefixed). The first
receipt's link must be absent, `null`, or the genesis value
(`0` x 64, optionally prefixed). A first receipt carrying any
other link is reported (FAILED, check `chain_link`) — this
verifier was given a chain that starts mid-history, and says so.
Exception, shape 3 only: the Acta chain-link vectors define a lone
first receipt's link as "reported, not failed"; shape 3 follows
its own spec there (the link is surfaced in the per-receipt
detail, not failed).

## Trust model

Keys are pinned OUT-OF-BAND in a local trust file
(`--trust TRUSTFILE`):

```json
{"keys": {"<signerKeyId>": {"public_key_hex": "<64 hex>"}},
 "expected_covenant_hash": "<optional sha256 hex>"}
```

A key value may also be a bare hex/base64 string, or
`{"public_key": "<base64 raw key>"}`. Rules:

- A receipt whose `signerKeyId`/`kid` is not pinned in the trust
  file is NEVER `VERIFIED` — its verdict is FAILED, check
  `trust_pin`. With no trust file at all, nothing verifies.
- A public key embedded in the receipt itself is NEVER used, not
  even as a fallback. (Shapes 2 and 3 carry no key by design; a
  bilateral receipt that embeds one is ignored for trust.)
- If `expected_covenant_hash` is pinned, every bilateral receipt's
  `covenantHash` must equal it (check `covenant_hash`). Unpinned,
  covenantHash is format-checked only — the verifier cannot know
  which policy SHOULD have been in effect.

## Verdict semantics

Per receipt, named checks run in order: `structure`,
`trust_pin`, `receipt_id` / `authorization_hash` (bilateral),
`authorization_signature`, `result_hash` (when a `result` object
is present), `result_signature`, `signature` (shapes 2/3),
`covenant_hash` (when pinned), `chain_link`.

- `VERIFIED` — every receipt passed every applicable check.
- `FAILED` — a check failed; the report names the check and the
  0-based receipt index. CLI exit 1.
- `MALFORMED` — the file is not parseable as receipts, or a
  receipt lacks the fields its shape requires. CLI exit 2.

CLI prints one line per receipt (`receipt <i>: OK|FAILED|MALFORMED
[<check>] <detail>`) and a final `verdict: ...` line.

## Honest limits

Verification proves: the receipts are byte-identical to what the
pinned key signed, in the order chained, under the covenant hash
named. It does NOT prove the underlying action actually happened,
that the input/result data behind the hashes is true, that the
covenant was wise, or that the signer is organisationally
independent of the operator — key distinctness is not
independence (the AGT proposal says the same). A receipt set can
be complete-looking and still omit actions the operator chose
never to record.

## Test vectors (real, external)

From `ScopeBlind/agent-governance-testvectors` (the shared
conformance suite for draft-farley-acta-signed-receipts, in which
nobulex is a conformant implementation), fetched 2026-12-15:

- `aps-gateway-enforcement/2|3|4-*/receipt.json` — three
  `decision_receipt` receipts (the shape the suite's Nobulex
  driver emits), kid
  `3iR-H6Xx_3rpt7eNMUVNazSZkUclb_cekBJZZL4mlUs`, public key hex
  `4cb5abf6ad79fbf5abbccafcc269d85cd2651ed4b885b5869f241aedf0a5ba29`.
  Vector 2 ships `canonical.txt` — the exact signed bytes — which
  the JCS test reproduces byte-for-byte (588 bytes).
- `verifier-vectors/chain-link/sequence-linked.jsonl` — two Acta
  envelopes, the second chained to the first
  (`previousReceiptHash` =
  `sha256:d419f940b2f99735fd827fe6b4586b8a7b786fdb7fe9ceb21240be976fef358c`),
  kid `test:chain-link:ed25519`, public key hex
  `675403043288cc7cd110c6a4a70eca137b6eba5bb8cfc008a40cdfb3e453c29e`.

Copies live in `tests/fixtures/receipts/` (provenance:
`SOURCE.md` there). No published bilateral-profile (shape 1)
example receipt could be fetched — the AGT proposal is prose, and
the Nobulex SDK's own receipt format differs from the proposal's
field list — so shape 1 is implemented strictly from the proposal
text, signed/verified round-trip in tests with a fresh key, and
makes NO cross-implementation claim. Shapes 2 and 3 carry the
cross-implementation proof.

## Non-goals

No emitting receipts; no external-authorization profile (the
proposal's optional second signature — a later pass if a real
emitter appears); no key-window/revocation checks (the Acta
verifier-vectors explore them; this pass pins keys only); no
attestation recording of the verdict into an AgentTrace store
(`attest.py` records coverage/policy/approval statements and
`verdict.py` a replay-specific payload — neither fits a receipt
verdict without contortion, so the standalone verdict is the
deliverable).
