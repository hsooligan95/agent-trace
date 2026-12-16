"""Regenerate the DERIVED negative artifacts of the interop kit.

Run from anywhere:  python conformance/interop/generate_negatives.py

Only the files under negatives/ are written. Every one is derived
mechanically from a GOLDEN artifact shipped in this kit (itself a
byte-identical copy of a producer-published artifact — see
README.md for provenance and SHA-256 digests). The published
Tracekit negative bundles in bundles/ are NOT generated here; they
are Tracekit's own published artifacts, copied byte-for-byte.

Derived negatives are tamper fixtures only: they pin the verdict
AgentTrace's verifiers must produce, never an interop claim about
the producer.
"""

from __future__ import annotations

import json
from pathlib import Path

KIT = Path(__file__).resolve().parent
APS_KID = "3iR-H6Xx_3rpt7eNMUVNazSZkUclb_cekBJZZL4mlUs"
# The published Acta chain-link test key (a different key than the
# APS key): pinning it under the APS kid is a pinned-key mismatch.
CHAIN_LINK_KEY_HEX = ("675403043288cc7cd110c6a4a70eca137b6eba5bb8"
                      "cfc008a40cdfb3e453c29e")


def main() -> None:
    neg_b = KIT / "negatives" / "bundles"
    neg_r = KIT / "negatives" / "receipts"
    neg_b.mkdir(parents=True, exist_ok=True)
    neg_r.mkdir(parents=True, exist_ok=True)

    # Truncated bundle: the golden closed bundle cut to 100 bytes —
    # no longer a readable ZIP archive.
    closed = (KIT / "bundles" / "closed.tkb").read_bytes()
    (neg_b / "truncated-closed.tkb").write_bytes(closed[:100])

    vec2 = json.loads((KIT / "receipts" / "aps-vec2.json")
                      .read_text(encoding="utf-8"))

    # Tampered signature: first hex character of the signature
    # flipped (the same tamper tests/test_receipts.py applies).
    bad = dict(vec2)
    bad["signature"] = "0" + vec2["signature"][1:]
    (neg_r / "tampered-signature.json").write_text(
        json.dumps(bad) + "\n", encoding="utf-8")

    # Tampered payload: the signed decision changed after signing.
    bad = json.loads(json.dumps(vec2))
    bad["payload"]["decision"] = "deny"
    (neg_r / "tampered-payload.json").write_text(
        json.dumps(bad) + "\n", encoding="utf-8")

    # Broken chain linkage: the second Acta receipt's
    # previousReceiptHash replaced with a wrong digest. The link
    # sits inside the signed payload, so the signature check is
    # what must catch it (see vectors.json produced_by).
    lines = (KIT / "receipts" / "acta-chain-linked.jsonl") \
        .read_text(encoding="utf-8").splitlines()
    second = json.loads(lines[1])
    second["payload"]["previousReceiptHash"] = "sha256:" + "f" * 64
    lines[1] = json.dumps(second)
    (neg_r / "broken-chain-link.jsonl").write_text(
        "\n".join(lines) + "\n", encoding="utf-8")

    # Truncated receipt: the golden vec2 receipt cut mid-object.
    raw = (KIT / "receipts" / "aps-vec2.json").read_bytes()
    (neg_r / "truncated-receipt.json").write_bytes(raw[:80])

    # Unsupported / unrecognized shape: a JSON object that is none
    # of the three receipt shapes the verifier accepts.
    (neg_r / "unrecognized-shape.json").write_text(
        json.dumps({"hello": 1}) + "\n", encoding="utf-8")

    # Trust variants for the pinned-key negatives: one pins nothing
    # for the APS kid, one pins a DIFFERENT (genuine, published)
    # key under the APS kid.
    (neg_r / "trust-unpinned.json").write_text(
        json.dumps({"keys": {}}) + "\n", encoding="utf-8")
    (neg_r / "trust-wrong-key.json").write_text(
        json.dumps({"keys": {APS_KID: {
            "public_key_hex": CHAIN_LINK_KEY_HEX}}}) + "\n",
        encoding="utf-8")
    print("derived negatives regenerated under", KIT / "negatives")


if __name__ == "__main__":
    main()
