# Clean-room format implementation findings

Normative source: `docs/FORMAT.md`, canonical Cycle 5 dated 2026-12-15.
Fixture source: the permitted files in `conformance/`. No implementation,
generator, existing tests, interop files, or other repository sources were read.

**26 findings.** These are specification/interoperability findings, not 26
cryptographic defects. A serializer expression can precisely specify output
while leaving its input data model unspecified. The choices below describe
this implementation, including deliberately stricter choices; passing the kit
does not establish which unspecified choices another implementation makes.

## Introduction and record framing

The three-file layout, UTF-8 JSONL, ignored blank lines, SHA-256, and lowercase
hex convention are implementable as written. LF and CRLF are accepted.

### E01 — Normative authority points outside the document

- **Section:** opening status paragraph.
- **Unclear:** “as the code implements it” and implementation function references
  leave no independent resolution rule when prose is incomplete. A clean-room
  implementer cannot inspect those functions.
- **Choice:** this document's explicit rules are authoritative; kit expectations
  are evidence of examples, not a replacement algorithm. All unresolved choices
  are recorded here.
- **Should say:** the document is the complete normative contract, implementation
  references are informative, and disagreements require a versioned erratum.

## §1 — Canonical form

Key sorting by Unicode code point, lowercase ASCII Unicode escapes, compact
separators, reserialization rather than raw-line hashing, nested objects,
surrogate-pair escaping, and inclusion of additional fields are implementable
from the formula. Serialization uses no Python runtime or JCS library.

### E02 — Parsing must preserve numeric types and precision

- **Section:** §1, Python `json.dumps` formula and number explanation.
- **Unclear:** no parsing algorithm says whether `1`, `1.0`, and `1e0` become
  different types. Python serializes the first as `1` and the latter two as
  `1.0`. Parsing everything into a JavaScript number loses that distinction;
  integers above 2^53 also lose precision. Integer `-0` and float `-0.0` differ.
- **Choice:** retain numeric source tokens using Node's JSON reviver context.
  Integral tokens use exact integers (BigInt when needed); tokens with a decimal
  point or exponent use binary64 and a distinct float wrapper. Integer `-0`
  normalizes to `0`; float negative zero remains `-0.0`. Float serialization
  computes shortest round-tripping decimals with nearest/even selection,
  Python's exponent thresholds, two-digit minimum exponents, and `.0` for
  integral floats rendered without an exponent.
- **Should say:** parse integers without precision loss and decimal/exponent
  tokens as IEEE-754 binary64, preserving the integer/float distinction; specify
  these cases and add canonical byte vectors, including subnormal values.

### E03 — Non-finite values conflict with the JSON framing

- **Section:** §1 and opening JSONL definition.
- **Unclear:** Python defaults can serialize NaN and infinities, although these
  are outside standard JSON. A syntactically valid token such as `1e400` also
  overflows binary64. The allowed numeric domain is not stated.
- **Choice:** reject non-standard JSON tokens and binary64 overflow as input
  errors, exit 2. No NaN/Infinity spelling is silently hashed.
- **Should say:** prohibit non-finite floats and overflow, or explicitly define
  their accepted input spellings and canonical representations.

### E04 — Duplicate JSON member names

- **Section:** §1 and JSONL framing.
- **Unclear:** sorting a parsed object does not determine how repeated names in
  an input object are resolved.
- **Choice:** Node's standard JSON parser keeps the final occurrence, as Python's
  ordinary JSON parser does. No additional duplicate-name rejection is imposed.
- **Should say:** require unique member names, or explicitly require last-value
  resolution, with a vector demonstrating the policy.

## §2 — Event record

All core field types, optional field omission, payload object requirement,
schema version `"1"`, allowed kinds, additional hashed fields, and rejection of
boolean/float sequence numbers are implementable. Timestamps and decision
semantics cannot be authenticated by a structural verifier.

### E05 — Schema failures other than unsupported versions

- **Section:** §2, §3.1(1), §7.3.
- **Unclear:** missing fields, null optional fields, invalid kinds, and incorrect
  types must fail, but their detail strings and exit classification are absent.
  Only unsupported-version errors explicitly receive exit 2.
- **Choice:** all schema-gate failures raise `VerificationError`, converted to
  exit 2 by the CLI. Unsupported-version details identify the offending version;
  other details name the field. They are never reported as a hash mismatch.
- **Should say:** publish schema-error codes/messages and specify exit 2 or 1
  for each class of malformed event.

### E06 — Hash syntax versus schema check precedence

- **Section:** introductory hash convention, §2 table, §3.1.
- **Unclear:** the global rule requires 64 lowercase hex characters, while the
  stored-event schema table specifies only strings. It does not say whether
  malformed hex is rejected at the schema gate before sequence/linkage checks.
- **Choice:** event hash fields are string-checked at the schema gate. Sequence
  precedes linkage, then recomputed-hash equality, so malformed string values
  cannot verify. Merkle inputs and anchor commitments are explicitly checked
  for the global hex grammar.
- **Should say:** identify which lexical constraints belong to schema validation
  and publish the corresponding ordered failure result.

## §3 — Hash chain

Genesis, included/excluded fields, SHA-256 bytes, linkage, and distinct sorted
trace IDs are implementable as written.

### E07 — Empty-store head triple

- **Section:** §3 head definition and §7.2 empty-store exception.
- **Unclear:** “last event's hash” has no value for an empty store, but the empty
  store has verification semantics.
- **Choice:** head triple is `([], 0, "0" × 64)`. Empty-store verification uses
  the explicit special case rather than matching a zero-event anchor.
- **Should say:** define the empty head, or declare that a head operation on an
  empty store is unavailable and explain zero-event anchors.

## §3.1 — Ordered chain verification

Schema → sequence → linkage → hash, first-failure behavior, pinned failure
details, found sequence number, and `chain intact` are implementable as written.

### E08 — Result count and unused fields on failure/success

- **Section:** §3.1 and §7.3 `VerifyResult`.
- **Unclear:** `count` on failure could include the failed record or mean the
  successfully checked prefix. The success value of `broken_seq` is unspecified.
- **Choice:** failure count is the number of preceding valid events;
  `broken_seq` is omitted on success. This gives reordered position 5 count 4
  and `broken_seq: 6`.
- **Should say:** define count on every outcome and whether unused fields are
  omitted or null.

### E09 — Malformed JSON and parsing order

- **Section:** JSONL framing and §3.1 “walks ... top to bottom”.
- **Unclear:** malformed JSON, invalid UTF-8, top-level non-objects, and JSON BOMs
  have no specified detail or exit code. Eager whole-file JSON parsing can expose
  a later parse error before an earlier chain failure.
- **Choice:** strict UTF-8 decoding; reject a BOM rather than silently discard
  it. Parse nonblank records lazily, so an earlier chain failure wins over later
  malformed JSON. Malformed input is exit 2 with a nonblank-record index where
  available. UTF-8 decoding occurs before record iteration.
- **Should say:** define accepted framing/encoding, input-error diagnostics,
  and precedence between decoding, parsing, and cryptographic failures.

## §4 and §4.1 — Anchor entries and signed payload

Anchor filtering, chaining only anchors, signing all fields except `signature`
and `tsa`, and optional historical Merkle roots are implementable as written.

### E10 — Anchor structural validation and its position

- **Section:** §4.1 and §7.1.
- **Unclear:** required fields/types are tabulated, but §7.1 lists only chaining
  and signature checks. There is no anchor schema-error stage or diagnostic.
- **Choice:** preserve chaining and cryptographic checks first; then reject
  invalid count, head, timestamps' string type, environment, scope, and optional
  root syntax. Counts must be nonnegative integers, excluding booleans/floats.
  Timestamp strings are not parsed for calendar validity. Additional fields are
  signed. Failure names are implementation-defined (`anchor_schema`).
- **Should say:** provide an anchor validator, lexical timestamp policy,
  additional-field policy, failure messages, and exact placement in §7.1.

### E11 — Scope arrays and set equality

- **Section:** §4.1 `trace_ids`, §4.2, §4.3, §7.2.
- **Unclear:** sorted arrays are required, but uniqueness, nonemptiness, simultaneous
  `trace_id`/`trace_ids`, and a one-element multi-trace array are not resolved.
- **Choice:** require exactly one scope field, correct version-specific scope,
  and code-point-sorted string arrays. No invented uniqueness/cardinality rule
  is added at log verification. Store matching compares the array with the
  store's sorted distinct trace IDs; duplicates therefore cannot match a store.
- **Should say:** define cardinality, uniqueness, exclusive fields, sorting, and
  whether matching uses literal arrays or mathematical sets.

### E12 — TSA verification responsibility

- **Section:** §4.1 optional `tsa` and “self-authenticating”.
- **Unclear:** there is no token encoding, trust-store policy, timestamp
  validation algorithm, or failure stage for RFC 3161. Calling it
  self-authenticating does not supply those rules.
- **Choice:** exclude `tsa` from signature verification exactly as specified;
  include it in witness anchor digests, which cover the complete anchor. Do not
  claim to verify timestamp authority signatures or times.
- **Should say:** define the token schema and independent verification profile,
  or explicitly make TSA verification outside this format verifier's scope.

## §4.2 — HMAC v1/v2

HMAC-SHA256, lowercase hex signatures, UTF-8 key fingerprints, versions' scopes,
and constant-time comparison are implementable as written. Both versions receive
synthetic tests because the published kit contains only version 3 anchors.

### E13 — Secret text interpretation and invalid-key errors

- **Section:** §4.2 key paragraph and §7.1 HMAC path.
- **Unclear:** the signature key's byte encoding is implied by the fingerprint,
  not explicit. “16 characters” could mean bytes or Unicode code points; key-file
  whitespace handling and short-key verdicts are absent.
- **Choice:** UTF-8 bytes for HMAC and fingerprint; minimum 16 Unicode code points.
  Read key-file text verbatim, including any trailing newline. A supplied short
  key is an unavailable/invalid verification input, exit 2. Missing-key failure
  occurs after log chaining and before fingerprint comparison.
- **Should say:** specify UTF-8 for both operations, the length unit, exact
  key-file loading behavior, and short-key diagnostics/exit code.

## §4.3 — Ed25519 v3

Raw 32-byte public keys, SHA-256 fingerprint truncation, canonical signed bytes,
and fingerprint-before-signature ordering are implementable as written. Node's
crypto API receives the raw key wrapped in its standard Ed25519 SPKI encoding;
the wrapper is not included in the fingerprint.

### E14 — Version/algorithm dispatch and unknown algorithms

- **Section:** §4.2, §4.3, §7.1 “per-algorithm”.
- **Unclear:** dispatch by `version` versus `sig_alg` is not expressly stated;
  conflicting fields and future versions have no failure contract.
- **Choice:** versions 1/2 use HMAC; version 3 requires `sig_alg: "ed25519"`.
  For version 3, fingerprint is checked before the algorithm declaration and
  signature. Unsupported versions/algorithms receive exit 2; no fallback.
- **Should say:** define dispatch and reject conflicting algorithm fields,
  unknown versions, and unknown algorithms with a pinned check and exit code.

### E15 — Base64 acceptance and malformed key/signature diagnostics

- **Section:** §4.3 and §7.1.
- **Unclear:** alphabet, padding, whitespace acceptance, signature length, and
  errors for malformed encoding are not pinned.
- **Choice:** canonical padded standard base64, no whitespace; exactly 32 key
  bytes and 64 signature bytes. Invalid public-key encoding fails the key stage;
  malformed signatures fail `signature mismatch`, exit 1. Fingerprints still
  precede signature decoding/checking.
- **Should say:** specify accepted base64 grammar, Ed25519 signature length,
  malformed-data messages, and their order.

### E16 — Out-of-band fingerprint pin and key rotation

- **Section:** §4.3 final paragraph.
- **Unclear:** pinning is required for operator identity, but no verifier input
  or multi-key rotation policy is defined.
- **Choice:** an optional CLI `--key-id`/API expected-key argument checks every
  anchor after its signature verifies. A mixed-key log needs a richer external
  policy; no implicit trust is assigned to the embedded key. The unpinned kit
  run establishes only cryptographic consistency.
- **Should say:** separate cryptographic verification from operator trust,
  define the optional pin input and its failure, and describe rotation policy.
- **Resolved (2026-12-25):** FORMAT.md §7.4 makes the required-key check part of
  the contract, accepts several keys for rotation, and pins it with two vectors.

## §4.4 — Failure records

Fully implementable as written: unsigned failure records are skipped and do not
change the previous-anchor signature. They still occupy a nonblank-record
position in the §7.1 diagnostic numbering. No added finding.

## §5 — Merkle tree and inclusion proofs

Hex decoding before concatenation, SHA-256 parents, repeated odd nodes,
single-leaf roots, empty-tree errors, sibling direction, and trusted signed root
selection are implementable. The kit proof is checked against its requested
event and anchor, independently recomputing the tree root.

### E17 — Proof position/count validation versus fold-only verification

- **Section:** §5 proof object and “succeeds iff the fold reaches root”.
- **Unclear:** a fold alone ignores `leaf_index` and `leaf_count`. The document
  does not require bounds, path length, parity-consistent sides, or duplicated
  self-siblings for odd leaves; these checks can change verdicts.
- **Choice:** require integer bounds, positive count, exact tree height,
  position-consistent sides, and self-duplication for an unpaired node, then
  require equality with an independently supplied trusted root. This is
  deliberately stricter than an unqualified fold-only interpretation.
- **Should say:** specify whether proofs bind position and count; publish the
  complete verifier algorithm and negative metadata/path vectors.
- **Resolved (2026-12-21):** FORMAT.md §5/§9 now require position binding when either position field is present, preserve legacy fold-only proofs when both are absent, and pin wrong-index refusal in the conformance kit.

### E18 — Merkle-root comparison absent from anchored checks

- **Section:** §4.1 root, §5, §7.2 exact-match stage.
- **Unclear:** roots commit store leaves, yet §7.2 matches only scope, count,
  and head. A correctly signed but incorrect root would otherwise pass. The
  check order and handling of multiple exact anchors are not specified.
- **Choice:** preserve the first exact match rule. Before accepting that anchor,
  recompute and compare its root if present; omission remains acceptable. Do not
  scan later exact anchors after selecting the first. Extensions already fail;
  roots for unavailable prefixes are not recomputed. Standalone anchor-log
  verification authenticates root bytes but cannot compare them with a store.
- **Should say:** add an explicit root-consistency subcheck for the selected
  exact match, with failure detail and historical/no-store rules.
- **Resolved (2026-12-21):** FORMAT.md §7.2/§9 now require root consistency on the first exact anchor, immediate failure containing `merkle root does not match`, and the signed wrong-root conformance negative.

## §6 — Witness log

Complete-anchor digests including signature and TSA, witness self-hash exclusion,
null genesis, shared Rekor chaining, chain → anchor log → digest ordering, and
empty-witness failure are implementable as written.

### E19 — Witness schema and failure contract

- **Section:** §6 fields and ordered verification paragraph.
- **Unclear:** metadata types, allowed kinds, unknown record behavior, redundant
  head/count/key consistency checks, and failure details/counts are unspecified.
- **Choice:** implement precisely the three listed cryptographic checks; all
  witness fields participate in its hash, but redundant metadata is not compared
  with anchor fields and a separate witness schema gate is not invented. Return
  implementation-defined check names/details; success count means log records.
- **Should say:** publish a witness schema, skip/reject policy, whether metadata
  equality is required, and exact results with their check order. If a kind or
  metadata check is intended, make it normative rather than implied by examples.
- **Resolved (2026-12-25):** FORMAT.md §6 step 4 requires the copied fields to equal
  the named anchor's; pinned by `negative-witness-metadata`.

### E20 — Rekor inclusion proof is mentioned but not specified

- **Section:** §6 `rekor` records and §5 non-RFC tree warning.
- **Unclear:** `inclusion_proof` is named, but its schema, RFC transparency-tree
  algorithm, trusted checkpoint, and validation procedure are absent. A source
  file reference cannot supply a clean-room contract.
- **Choice:** hash and chain Rekor records exactly like witness records and
  verify the referenced local anchor digest. Do not claim independent Rekor
  publication or transparency inclusion verification. Never reuse §5's tree
  algorithm for an RFC transparency tree.
- **Should say:** scope local witness verification explicitly, and publish a
  separate complete Rekor verification profile if remote inclusion is required.

## §7.1 — Anchor-log check order

Anchor-chain precedence, skipped-record numbering, fingerprint/signature order,
missing-key detection, exact listed failures, and successfully checked anchor
count are implementable as written.

### E21 — Empty or non-anchor-only logs

- **Section:** §7.1 success result and §7.2 empty-store exception.
- **Unclear:** empty-log success is implied but not explicit; a file containing
  only operational records has entries but zero anchors.
- **Choice:** anchor-log verification succeeds with zero checked anchors and
  null last good anchor. §7.2's “no anchors” means zero anchor-kind entries,
  irrespective of skipped operational lines.
- **Should say:** state these empty results and distinguish JSONL record count
  from anchor count.

## §7.2 — Anchored store verification

Chain before anchor log, whole-log signature verification, first exact match,
newest-prefix extension search using the prefix trace set, and failure for
unanchored extensions are implementable. In particular, the 200-event negative
is a 40-event extension of the 160-event anchor, not automatically “truncation”.

### E22 — Unpinned verdict details and empty-store precedence

- **Section:** §7.2 success, no-match ellipsis, empty-store paragraph.
- **Unclear:** exact-match success and anchored empty-store failure lack literal
  details; `head (…)` contains a placeholder. It is unclear whether emptiness
  is checked before validating an invalid anchor log.
- **Choice:** fill no-match parentheses with the full current head; success is
  `store head is anchored`. Check the whole log before the empty-store branch;
  with anchors, report that the signed-for history is gone. Use the specified
  empty/no-anchor success detail verbatim.
- **Should say:** publish complete details and explicitly place the empty-store
  branch in the ordered algorithm.

### E23 — Last-good-anchor meaning after matching

- **Section:** §7.2 first match and §7.3 `AnchorResult`.
- **Unclear:** after verifying all anchors, `last_good_anchor` might mean the
  last signature-verified anchor or the anchor selected to match this store.
  An early exact match can precede the latest anchor.
- **Choice:** anchor-log results retain the last signature-verified anchor;
  anchored results identify the selected exact/prefix anchor if one is selected,
  otherwise retain log metadata. `anchors_checked` remains the whole log count.
- **Should say:** define these meanings separately, preferably separate
  `last_verified_anchor` and `matching_anchor` fields.

## §7.3 — Verdicts and exit codes

No partial success, exit 0 for verified, exit 1 for cryptographic/anchoring
failure, and exit 2 for missing HMAC keys or unsupported event versions are
implementable as written.

### E24 — Remaining exit-2 boundary

- **Section:** §7.3 examples and §§4/6 unsupported or malformed inputs.
- **Unclear:** other schema errors, malformed JSON/UTF-8, inaccessible files,
  bad arguments, short keys, and unsupported anchor algorithms are not assigned
  exits. A malformed signature could be “failure” or “could not be performed”.
- **Choice:** input/schema/usage/unsupported-algorithm errors use exit 2; known
  algorithms with invalid signatures/keys or anchor structure use exit 1, except
  unavailable/short HMAC secrets use exit 2. Diagnostics never include key text.
- **Should say:** provide an exhaustive error-category table and a stable
  machine-readable error identifier for each failure class.

### E25 — Check-name and CLI serialization contract

- **Section:** §3.1 check names, §7.3 result pairs and CLI surface.
- **Unclear:** result serialization and machine-readable check identifiers are
  unspecified; the kit names top-level checks and pins detail substrings, not a
  full protocol for all failures.
- **Choice:** JSON CLI output includes `ok`, `detail`, `check`, and `exit_code`,
  plus relevant count/sequence/anchor metadata. The runner displays the manifest
  check independently from the actual internal failing check and compares every
  pinned expectation, including `broken_seq` and `detail_contains`.
- **Should say:** either standardize JSON result fields/check identifiers or
  explicitly leave the CLI representation implementation-defined.

### E26 — Combined store/anchor/witness command

- **Section:** §6 witness ordering and §7.3 CLI surface.
- **Unclear:** witness verification is defined separately; no combined CLI
  input or cross-operation failure precedence is specified.
- **Choice:** the standalone API follows §6 exactly. The optional CLI
  `--witness` first completes anchored-store verification, then runs witness
  verification. It requires `--anchors`. A failed store prevents witness work;
  this is an implementation CLI convention, not a claimed normative ordering.
- **Should say:** define the combined workflow and first-failure precedence, or
  explicitly state that command composition is outside the format contract.

## §8 — Honest limits

Fully implementable as a statement of assurance boundaries. Verification proves
canonical content/link integrity and signatures under supplied/embedded keys.
It does not establish capture completeness, truth of actions, operator identity
without an external pin, key custody independence, TSA validity, or remote
witness/Rekor publication. No added finding.

## Conformance coverage note

All 16 published vectors pass, including their pinned negative checks, sequence
numbers where present, and detail substrings. The kit does not pin HMAC v1/v2,
schema/encoding errors, empty logs, unusual numeric tokens, malformed proofs,
TSA verification, key rotation, or most exact CLI diagnostics. Supplemental
synthetic tests cover the locally implemented behaviors, not a claim that the
spec resolved these findings. A separate development-time comparison against
the normative Python standard-library serializer matched 12,002 finite binary64
values, including subnormals and exponent-format boundaries.
