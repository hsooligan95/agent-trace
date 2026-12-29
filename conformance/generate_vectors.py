"""Regenerate the conformance kit's vectors from a real record.

Usage:
    python conformance/generate_vectors.py SOURCE_DIR [KIT_DIR]

SOURCE_DIR holds a real AgentTrace record (store.jsonl +
anchors.jsonl) — for the shipped kit, a copy of the Roth converter
record (see README.md in this directory for provenance). The source
is only ever READ; the store and anchors are copied into the kit and
every expected value in vectors.json is computed from that copy by
the AgentTrace library code itself — nothing is hand-entered.

Negative variants are built from the copy under KIT_DIR/negatives/:
each is the copied record with exactly one named tampering applied.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agenttrace import anchor as anchor_mod  # noqa: E402
from agenttrace import merkle as merkle_mod  # noqa: E402
from agenttrace import store as store_mod  # noqa: E402
from agenttrace import witness as witness_mod  # noqa: E402
from agenttrace.schema import new_event  # noqa: E402


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n")


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    src = Path(argv[1])
    kit = Path(argv[2]) if len(argv) > 2 else Path(__file__).resolve().parent
    neg = kit / "negatives"
    neg.mkdir(parents=True, exist_ok=True)

    store_copy = kit / "store.jsonl"
    anchors_copy = kit / "anchors.jsonl"
    shutil.copyfile(src / "store.jsonl", store_copy)
    shutil.copyfile(src / "anchors.jsonl", anchors_copy)

    events = store_mod.load_events(store_copy)
    hashes = [e["hash"] for e in events]
    anchors = [e for e in anchor_mod.load_anchor_entries(anchors_copy)
               if e.get("kind") == "anchor"]
    last_anchor = anchors[-1]

    # Witness log derived from the copied anchors by the real code.
    witness_copy = kit / "witness.jsonl"
    if witness_copy.exists():
        witness_copy.unlink()
    witness_mod.witness_latest(anchors_copy, witness_copy)

    vectors = []

    for seq in (1, 2, 100, len(events)):
        vectors.append({
            "id": f"golden-event-hash-seq-{seq}",
            "check": "event_hash",
            "store": "store.jsonl",
            "seq": seq,
            "expect": {"hash": hashes[seq - 1]},
            "produced_by": "agenttrace.store.event_hash over the stored "
                           "event minus its 'hash' field",
        })

    vectors.append({
        "id": "golden-head",
        "check": "head",
        "store": "store.jsonl",
        "expect": {"event_count": len(events), "head": hashes[-1]},
        "produced_by": "agenttrace.anchor.store_head",
    })
    vectors.append({
        "id": "golden-chain-verify",
        "check": "chain_verify",
        "store": "store.jsonl",
        "expect": {"ok": True, "count": len(events)},
        "produced_by": "agenttrace.store.verify",
    })
    vectors.append({
        "id": "golden-anchor-log-verify",
        "check": "anchor_log_verify",
        "anchors": "anchors.jsonl",
        "expect": {"ok": True, "anchors_checked": len(anchors)},
        "produced_by": "agenttrace.anchor.verify_anchor_log",
    })
    vectors.append({
        "id": "golden-anchored-verify",
        "check": "anchored_verify",
        "store": "store.jsonl",
        "anchors": "anchors.jsonl",
        "expect": {"ok": True},
        "produced_by": "agenttrace.anchor.verify_against_anchors",
    })

    # Merkle inclusion proof for seq 42 against the last anchor's
    # committed root.
    proof = merkle_mod.prove(hashes, 41)
    assert proof["root"] == last_anchor["merkle_root"]
    vectors.append({
        "id": "golden-merkle-proof-seq-42",
        "check": "merkle_proof",
        "store": "store.jsonl",
        "anchors": "anchors.jsonl",
        "anchor_index": len(anchors),
        "seq": 42,
        "proof": proof,
        "expect": {"ok": True, "root": last_anchor["merkle_root"]},
        "produced_by": "agenttrace.merkle.prove over the store's event "
                       "hashes; root cross-checked against the last "
                       "anchor's signed merkle_root",
    })

    # Ed25519 signature vector for the first anchor: the public key
    # travels in the entry; no private key is in this kit, ever.
    first = anchors[0]
    vectors.append({
        "id": "golden-ed25519-anchor-1",
        "check": "ed25519_anchor_signature",
        "anchors": "anchors.jsonl",
        "anchor_index": 1,
        "public_key": first["public_key"],
        "expect": {"ok": True, "key_id": first["key_id"],
                   "sig_alg": "ed25519"},
        "produced_by": "agenttrace.anchor._verify_ed25519 over the "
                       "anchor entry minus 'signature'/'tsa'; key_id is "
                       "sha256(raw public key bytes)[:16] hex",
    })

    vectors.append({
        "id": "golden-witness-verify",
        "check": "witness_verify",
        "anchors": "anchors.jsonl",
        "witness": "witness.jsonl",
        "expect": {"ok": True},
        "produced_by": "agenttrace.witness.witness_latest + "
                       "agenttrace.witness.verify_witness",
    })

    # ---------------- negative variants ----------------
    raw_lines = store_copy.read_text(encoding="utf-8").splitlines()

    # 1. Bit-flipped payload at seq 10: one character changed inside
    # the payload; hashes left untouched.
    rows = [json.loads(l) for l in raw_lines]
    line = rows[9]["payload"]["line"]
    rows[9]["payload"]["line"] = ("X" if line[0] != "X" else "Y") + line[1:]
    _write_jsonl(neg / "tampered-payload-store.jsonl", rows)
    vectors.append({
        "id": "negative-tampered-payload",
        "check": "chain_verify",
        "store": "negatives/tampered-payload-store.jsonl",
        "expect": {"ok": False, "broken_seq": 10, "count": 9,
                   "detail_contains": "hash mismatch"},
        "produced_by": "one character flipped in seq 10's payload.line "
                       "of the copied store; agenttrace.store.verify "
                       "must fail at seq 10",
    })

    # 2. Reordered events: the seq 5 and seq 6 lines swapped.
    swapped = list(raw_lines)
    swapped[4], swapped[5] = swapped[5], swapped[4]
    (neg / "reordered-store.jsonl").write_text(
        "\n".join(swapped) + "\n", encoding="utf-8")
    vectors.append({
        "id": "negative-reordered-events",
        "check": "chain_verify",
        "store": "negatives/reordered-store.jsonl",
        "expect": {"ok": False, "broken_seq": 6, "count": 4,
                   "detail_contains": "seq discontinuity"},
        "produced_by": "store lines for seq 5 and seq 6 swapped; "
                       "agenttrace.store.verify must fail at position "
                       "5, whose line holds seq 6",
    })

    # 3. Recomputed chain ("rechained"): payload altered at seq 10
    # and every hash from there on recomputed with the real chaining
    # rule, so the chain verifies internally — only the signed
    # anchors can catch it.
    rows = [json.loads(l) for l in raw_lines]
    line = rows[9]["payload"]["line"]
    rows[9]["payload"]["line"] = ("X" if line[0] != "X" else "Y") + line[1:]
    prev = rows[8]["hash"]
    for row in rows[9:]:
        row["prev_hash"] = prev
        body = {k: v for k, v in row.items() if k != "hash"}
        row["hash"] = store_mod.event_hash(body)
        prev = row["hash"]
    _write_jsonl(neg / "rechained-store.jsonl", rows)
    vectors.append({
        "id": "negative-rechained-store",
        "check": "anchored_verify",
        "store": "negatives/rechained-store.jsonl",
        "anchors": "anchors.jsonl",
        "expect": {"ok": False, "detail_contains": "no anchor matches"},
        "produced_by": "seq 10 payload altered and all later hashes "
                       "recomputed via agenttrace.store.event_hash; the "
                       "chain verifies, agenttrace.anchor."
                       "verify_against_anchors must refuse it",
    })

    # 4. Wrong-key anchor: the last anchor's public_key replaced with
    # a freshly generated Ed25519 public key (private key discarded).
    fresh = anchor_mod.generate_ed25519_key()
    wrong = [dict(e) for e in
             anchor_mod.load_anchor_entries(anchors_copy)]
    idx = max(i for i, e in enumerate(wrong) if e.get("kind") == "anchor")
    wrong[idx]["public_key"] = anchor_mod.ed25519_public_b64(fresh)
    _write_jsonl(neg / "wrong-key-anchors.jsonl", wrong)
    vectors.append({
        "id": "negative-wrong-key-anchor",
        "check": "anchor_log_verify",
        "anchors": "negatives/wrong-key-anchors.jsonl",
        "expect": {"ok": False,
                   "detail_contains": "key_id does not match"},
        "produced_by": "last anchor's public_key replaced with a fresh "
                       "Ed25519 public key; agenttrace.anchor."
                       "verify_anchor_log must fail on the key_id / "
                       "public-key fingerprint check",
    })

    # 5. Truncated store: first 200 events only. The prefix chain
    # verifies; anchored verification must refuse it.
    (neg / "truncated-store.jsonl").write_text(
        "\n".join(raw_lines[:200]) + "\n", encoding="utf-8")
    vectors.append({
        "id": "negative-truncated-store",
        "check": "anchored_verify",
        "store": "negatives/truncated-store.jsonl",
        "anchors": "anchors.jsonl",
        "expect": {"ok": False,
                   "detail_contains": "extends the anchored head by 40"},
        "produced_by": "store cut to its first 200 events; the prefix "
                       "chain is intact, so only agenttrace.anchor."
                       "verify_against_anchors can (and must) refuse "
                       "it — it reports the cut store as an unanchored "
                       "extension of the seq-160 anchor, because 200 "
                       "events match no anchor exactly",
    })

    # 6. A validly signed exact-match anchor with the wrong root.
    # Only the public key is written; the throwaway private key stays in memory.
    wrong_root_key = anchor_mod.generate_ed25519_key()
    wrong_root_anchor = dict(last_anchor)
    wrong_root_anchor.pop("tsa", None)
    wrong_root_anchor.update({
        "prev_anchor_signature": None,
        "key_id": anchor_mod.ed25519_key_id(wrong_root_key),
        "public_key": anchor_mod.ed25519_public_b64(wrong_root_key),
        "merkle_root": merkle_mod.root(hashes[:-1]),
    })
    wrong_root_anchor["signature"] = anchor_mod._sign_ed25519(
        wrong_root_key, anchor_mod._signature_payload(wrong_root_anchor))
    wrong_root_path = neg / "anchors-wrong-root.jsonl"
    _write_jsonl(wrong_root_path, [wrong_root_anchor])
    assert anchor_mod.verify_anchor_log(wrong_root_path).ok
    vectors.append({
        "id": "negative-wrong-root-anchor",
        "check": "anchored_verify",
        "store": "store.jsonl",
        "anchors": "negatives/anchors-wrong-root.jsonl",
        "expect": {"ok": False,
                   "detail_contains": "merkle root does not match"},
        "produced_by": "full-store exact-match anchor with the root of "
                       "the count-1 prefix, signed by agenttrace.anchor."
                       "_sign_ed25519 with a fresh throwaway key; "
                       "verify_anchor_log succeeds",
    })
    # 7. The golden seq-42 proof with only its claimed index changed.
    vectors.append({
        "id": "negative-proof-wrong-index",
        "check": "merkle_proof",
        "store": "store.jsonl",
        "anchors": "anchors.jsonl",
        "anchor_index": len(anchors),
        "seq": 42,
        "proof": dict(proof, leaf_index=40),
        "expect": {"ok": False, "root": proof["root"]},
        "produced_by": "golden seq-42 proof from agenttrace.merkle.prove "
                       "with leaf_index changed from 41 to 40; "
                       "all other fields unchanged",
    })

    # ---------------- signer authentication (§7.4) ----------------
    # 8. The re-signed forgery: ten payload lines rewritten, every hash
    # rebuilt, every anchor re-signed with a fresh key. It agrees with
    # itself completely, so only a required key can refuse it.
    trusted = last_anchor["key_id"]
    vectors.append({
        "id": "golden-required-signer",
        "check": "anchored_verify",
        "store": "store.jsonl",
        "anchors": "anchors.jsonl",
        "require_key": trusted,
        "expect": {"ok": True},
        "produced_by": "the genuine record, verified with its own "
                       "signer's key_id as the required key",
    })
    rows = [json.loads(l) for l in raw_lines]
    targets = [r for r in rows
               if "No Conversion" in str(r["payload"].get("line", ""))][:10]
    assert len(targets) == 10
    for row in targets:
        row["payload"]["line"] = row["payload"]["line"].replace(
            "No Conversion", "Convert $5,000,000 in 2026")
    prev = store_mod.GENESIS
    for row in rows:
        row["prev_hash"] = prev
        row["hash"] = store_mod.event_hash(
            {k: v for k, v in row.items() if k != "hash"})
        prev = row["hash"]
    _write_jsonl(neg / "resigned-store.jsonl", rows)
    new_hashes = [r["hash"] for r in rows]
    forger = anchor_mod.generate_ed25519_key()  # never written anywhere

    def resign(entry, prev_sig, **changes):
        entry = {k: v for k, v in entry.items()
                 if k not in ("signature", "tsa")}
        entry.update(prev_anchor_signature=prev_sig,
                     key_id=anchor_mod.ed25519_key_id(forger),
                     public_key=anchor_mod.ed25519_public_b64(forger),
                     **changes)
        entry["signature"] = anchor_mod._sign_ed25519(
            forger, anchor_mod._signature_payload(entry))
        return entry

    resigned, prev_sig = [], None
    for entry in anchors:
        n = entry["event_count"]
        resigned.append(resign(entry, prev_sig, head=new_hashes[n - 1],
                               merkle_root=merkle_mod.root(new_hashes[:n])))
        prev_sig = resigned[-1]["signature"]
    _write_jsonl(neg / "resigned-anchors.jsonl", resigned)
    assert anchor_mod.verify_against_anchors(
        neg / "resigned-store.jsonl", neg / "resigned-anchors.jsonl").ok
    vectors.append({
        "id": "negative-resigned-by-another-key",
        "check": "anchored_verify",
        "store": "negatives/resigned-store.jsonl",
        "anchors": "negatives/resigned-anchors.jsonl",
        "require_key": trusted,
        "expect": {"ok": False, "detail_contains": "signer mismatch"},
        "produced_by": "ten 'No Conversion' lines changed to 'Convert "
                       "$5,000,000 in 2026', all hashes rebuilt, all "
                       "anchors re-signed with a throwaway key. Without "
                       "require_key it verifies; with the genuine "
                       "signer's key_id it must fail as a signer mismatch",
    })

    # 9. anchored_at going backwards is not a verdict (E27).
    times = ["2026-12-16T00:00:00+00:00", "2026-12-15T00:00:00+00:00"]
    backwards, prev_sig = [], None
    for entry, stamp in zip(anchors[-2:], times):
        backwards.append(resign(entry, prev_sig, anchored_at=stamp))
        prev_sig = backwards[-1]["signature"]
    _write_jsonl(kit / "anchors-clock-stepped-back.jsonl", backwards)
    vectors.append({
        "id": "golden-anchored-at-steps-back",
        "check": "anchored_verify",
        "store": "store.jsonl",
        "anchors": "anchors-clock-stepped-back.jsonl",
        "expect": {"ok": True},
        "produced_by": "the last two anchors re-signed by a throwaway key "
                       "with the later one stamped a day earlier; order "
                       "comes from the signature links, not the clock",
    })

    # 10. A witness record that misquotes the anchor it names (E19).
    record = dict(witness_mod.load_witness_entries(witness_copy)[-1])
    record["event_count"] += 1
    record["witness_hash"] = witness_mod._witness_hash(record)
    _write_jsonl(neg / "witness-wrong-count.jsonl", [record])
    vectors.append({
        "id": "negative-witness-metadata",
        "check": "witness_verify",
        "anchors": "anchors.jsonl",
        "witness": "negatives/witness-wrong-count.jsonl",
        "expect": {"ok": False,
                   "detail_contains": "event_count does not match"},
        "produced_by": "the golden witness record with event_count raised "
                       "by one and witness_hash recomputed; its digest "
                       "still names a real anchor",
    })

    # 11. Cost totals (§10): exact sums, and a stored negative refused.
    def cost_store(path, rows):
        path.unlink(missing_ok=True)
        store_mod.append_events(path, [new_event(
            trace_id="cost", ts="2026-12-25T00:00:00Z", source="kit",
            agent="kit", type="cost_record",
            payload={"customer": c, "amount_usd": a, "currency": "USD"})
            for c, a in rows])

    cost_store(kit / "costs-store.jsonl",
               [("acme", "0.10"), ("acme", "0.20"), ("globex", "12"),
                ("acme", "0.003")])
    vectors.append({
        "id": "golden-cost-totals",
        "check": "cost_totals",
        "store": "costs-store.jsonl",
        "expect": {"ok": True,
                   "totals": {"acme": "0.303", "globex": "12"}},
        "produced_by": "agenttrace.costing.customer_totals",
    })
    cost_store(neg / "negative-cost-store.jsonl",
               [("acme", "5.00"), ("acme", "-4.00")])
    vectors.append({
        "id": "negative-stored-negative-cost",
        "check": "cost_totals",
        "store": "negatives/negative-cost-store.jsonl",
        "expect": {"ok": False, "broken_seq": 2,
                   "detail_contains": "seq 2"},
        "produced_by": "an intact chain holding a cost_record of -4.00, "
                       "which the producer refuses to write; the reader "
                       "must refuse to total it",
    })
    manifest = {
        "kit": "agenttrace-format-conformance",
        "format_spec": "docs/FORMAT.md",
        "source": {
            "description": "Copy of the Roth converter production-shaped "
                           "record (314 events, 5 Ed25519 anchors); the "
                           "original was never modified — see the lane "
                           "proof for its sha256 before/after.",
            "store_sha256": _sha256(store_copy),
            "anchors_sha256": _sha256(anchors_copy),
            "event_count": len(events),
            "anchor_count": len(anchors),
        },
        "vectors": vectors,
    }
    (kit / "vectors.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {len(vectors)} vectors to {kit / 'vectors.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
