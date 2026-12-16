# Receipt test vectors — provenance

Fetched 2026-12-15 by reading the published files (GitHub raw text).

Source repo: https://github.com/ScopeBlind/agent-governance-testvectors
(the shared conformance suite for draft-farley-acta-signed-receipts;
nobulex is one of its conformant implementations, and its driver
emits the `decision_receipt` shape in `aps-vec*.json`).

- `aps-vec2.json` = `aps-gateway-enforcement/2-external-verification/receipt.json`
- `aps-vec2-canonical.txt` = same folder's `canonical.txt` (588 bytes,
  the exact bytes that were signed)
- `aps-vec3.json` = `aps-gateway-enforcement/3-state-drift/receipt.json`
- `aps-vec4.json` = `aps-gateway-enforcement/4-portability/receipt.json`
- `acta-chain-linked.jsonl` = `verifier-vectors/chain-link/sequence-linked.jsonl`
- `trust.json` = the two published public keys, from
  `aps-gateway-enforcement/README.md` (seed-derived test key,
  kid `3iR-H6Xx_3rpt7eNMUVNazSZkUclb_cekBJZZL4mlUs`) and
  `verifier-vectors/chain-link/index.json` (kid
  `test:chain-link:ed25519`). These are published TEST keys; the
  private half of the APS key is a public seed (00..01). They pin
  the vectors, nothing real.
