# Evidence pack + assessor bundle — spec

## Problem
The pilot sells an "evidence pack" and the site describes one, but the
pack is produced by hand during an engagement. No competitor in agent
observability generates an assessor-ready, self-verifying evidence
artifact. Make it a product feature.

## Commands

### `agenttrace evidence [--store S] [--anchors A] [--witness W] [--out FILE]`
1. Verify first: chain (`store.verify`); anchors when a log is given or
   saved (`verify_against_anchors`, key optional — Ed25519 needs none);
   witness when a log is given (`verify_witness`).
2. Emit a Markdown pack:
   - Verdict banner: VERIFIED (all checks passed) or NOT VERIFIED with
     the failing check and its detail. A broken record can never
     produce a clean pack.
   - Record summary: events, traces, sources, time range, event types.
   - Integrity: head hash, anchor (version, algorithm, key fingerprint,
     anchored count/at), witness status.
   - Failed runs: every `run_finished` with a non-zero exit code.
   - Control mapping: EU AI Act Art. 12/19, NIST SP 800-53 AU-2/3/6/9/11,
     SOC 2 CC7.2/7.3 — mechanism, evidence in this record, honest gap.
   - Limits: auto-stated (completeness = capture coverage; key custody;
     retention is operator policy).
   - Independent verification: exact commands + the public fingerprint.
3. Exit code: 0 when verified (or chain-only OK when no anchors exist),
   1 when any verification failed. The pack is written either way.

### `agenttrace bundle [--store S] [--anchors A] [--witness W] --out FILE.zip`
One file an assessor can keep: the store, anchor log, witness log (when
present), `evidence-pack.md` (generated as above), and `VERIFY.md`
(plain-language instructions + public fingerprint + the exact commands,
including the no-install in-browser and Rust-verifier options where
real). Exit code follows the same verification rule.

## Addendum (2026-12-15, competitor research): self-verifying HTML
halo-record ships a browser-self-verifying HTML report; that is the
one presentation feature worth matching. `agenttrace evidence
--format html` emits ONE self-contained file embedding the record,
anchors and witness log, with a JavaScript verifier that recomputes
the hash chain and checks the Ed25519 anchor signatures in the
reader's own browser (WebCrypto) — no server, no install, no secret.
The generator's own verdict is printed too, clearly labelled as the
generator's; the browser's verdict is computed live from the embedded
data. HMAC-signed anchors are reported as "needs the operator's key"
in-browser (they verify fully in the CLI). Canonical-JSON parity with
the Python implementation is the critical correctness property.

## Non-goals
No hosted service, no new dependencies (stdlib zipfile only), no
changes to the store/anchor/witness formats.
