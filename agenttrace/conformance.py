"""Conformance checker for the AgentTrace format (docs/FORMAT.md).

Runs the vectors in a conformance kit (default: the repo's
``conformance/`` directory) against this build's real verification
code and reports per-vector PASS/FAIL. The kit's golden vectors are
derived from a real record; its negative vectors are the same record
with one named tampering each, pinned to the exact check and seq
where verification must fail.

A third party implementing the format can run the same vectors
against their own implementation's outputs: every vector names the
check, its inputs (files in the kit), and the expected result.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from . import anchor as anchor_mod
from . import merkle as merkle_mod
from . import store as store_mod
from . import witness as witness_mod


@dataclass
class VectorResult:
    id: str
    ok: bool
    detail: str = ""


@dataclass
class KitResult:
    results: list[VectorResult] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(r.ok for r in self.results)

    @property
    def passed(self) -> int:
        return sum(1 for r in self.results if r.ok)


def _expect_detail(detail: str, expect: dict) -> str | None:
    needle = expect.get("detail_contains")
    if needle and needle not in detail:
        return f"detail {detail!r} does not contain {needle!r}"
    return None


def _run_vector(kit: Path, vector: dict) -> VectorResult:
    vid = vector.get("id", "?")
    check = vector.get("check")
    expect = vector.get("expect", {})
    try:
        if check == "event_hash":
            events = store_mod.load_events(kit / vector["store"])
            entry = events[vector["seq"] - 1]
            body = {k: v for k, v in entry.items() if k != "hash"}
            got = store_mod.event_hash(body)
            if got != expect["hash"] or entry["hash"] != expect["hash"]:
                return VectorResult(vid, False,
                                    f"seq {vector['seq']} hash {got} "
                                    f"!= expected {expect['hash']}")
            return VectorResult(vid, True, f"seq {vector['seq']} hash "
                                           "recomputes to the pinned value")
        if check == "head":
            trace_ids, count, head = anchor_mod.store_head(kit / vector["store"])
            if count != expect["event_count"] or head != expect["head"]:
                return VectorResult(vid, False,
                                    f"head ({count}, {head}) != expected "
                                    f"({expect['event_count']}, {expect['head']})")
            return VectorResult(vid, True,
                                f"head matches ({count} events, "
                                f"{len(trace_ids)} trace(s))")
        if check == "chain_verify":
            result = store_mod.verify(kit / vector["store"])
            if result.ok != expect["ok"]:
                return VectorResult(vid, False,
                                    f"verify ok={result.ok}, expected "
                                    f"{expect['ok']} ({result.detail})")
            if expect["ok"] and result.count != expect.get("count", result.count):
                return VectorResult(vid, False,
                                    f"count {result.count} != expected "
                                    f"{expect['count']}")
            if not expect["ok"]:
                if result.broken_seq != expect.get("broken_seq"):
                    return VectorResult(vid, False,
                                        f"broken_seq {result.broken_seq} != "
                                        f"expected {expect.get('broken_seq')}")
                bad = _expect_detail(result.detail, expect)
                if bad:
                    return VectorResult(vid, False, bad)
                return VectorResult(vid, True,
                                    f"fails as pinned at seq "
                                    f"{result.broken_seq}: {result.detail}")
            return VectorResult(vid, True, result.detail)
        if check == "anchor_log_verify":
            result = anchor_mod.verify_anchor_log(kit / vector["anchors"])
            if result.ok != expect["ok"]:
                return VectorResult(vid, False,
                                    f"anchor log ok={result.ok}, expected "
                                    f"{expect['ok']} ({result.detail})")
            if expect["ok"] and result.anchors_checked != expect.get(
                    "anchors_checked", result.anchors_checked):
                return VectorResult(vid, False,
                                    f"anchors_checked {result.anchors_checked}"
                                    f" != expected {expect['anchors_checked']}")
            if not expect["ok"]:
                bad = _expect_detail(result.detail, expect)
                if bad:
                    return VectorResult(vid, False, bad)
                return VectorResult(vid, True,
                                    f"fails as pinned: {result.detail}")
            return VectorResult(vid, True, result.detail)
        if check == "anchored_verify":
            result = anchor_mod.verify_against_anchors(
                kit / vector["store"], kit / vector["anchors"])
            if result.ok != expect["ok"]:
                return VectorResult(vid, False,
                                    f"anchored ok={result.ok}, expected "
                                    f"{expect['ok']} ({result.detail})")
            if not expect["ok"]:
                bad = _expect_detail(result.detail, expect)
                if bad:
                    return VectorResult(vid, False, bad)
                return VectorResult(vid, True,
                                    f"refused as pinned: {result.detail}")
            return VectorResult(vid, True, result.detail)
        if check == "merkle_proof":
            events = store_mod.load_events(kit / vector["store"])
            leaf = events[vector["seq"] - 1]["hash"]
            proof = vector["proof"]
            got = merkle_mod.verify_proof(leaf, proof)
            if got != expect["ok"]:
                return VectorResult(vid, False,
                                    f"proof verifies={got}, expected "
                                    f"{expect['ok']}")
            anchors = [e for e in anchor_mod.load_anchor_entries(
                kit / vector["anchors"]) if e.get("kind") == "anchor"]
            anchor = anchors[vector["anchor_index"] - 1]
            if proof["root"] != expect["root"] or \
                    anchor.get("merkle_root") != expect["root"]:
                return VectorResult(vid, False,
                                    "proof root does not match the "
                                    "anchor's signed merkle_root")
            return VectorResult(vid, True,
                                f"seq {vector['seq']} proven against the "
                                "signed anchor root")
        if check == "ed25519_anchor_signature":
            anchors = [e for e in anchor_mod.load_anchor_entries(
                kit / vector["anchors"]) if e.get("kind") == "anchor"]
            entry = anchors[vector["anchor_index"] - 1]
            if entry.get("public_key") != vector["public_key"]:
                return VectorResult(vid, False,
                                    "entry public_key differs from the "
                                    "pinned vector key")
            if entry.get("key_id") != expect["key_id"] or \
                    entry.get("sig_alg") != expect["sig_alg"]:
                return VectorResult(vid, False,
                                    "key_id / sig_alg differ from the "
                                    "pinned expectation")
            got = anchor_mod._verify_ed25519(
                entry["public_key"], entry["signature"],
                anchor_mod._signature_payload(entry))
            if got != expect["ok"]:
                return VectorResult(vid, False,
                                    f"signature verifies={got}, expected "
                                    f"{expect['ok']}")
            return VectorResult(vid, True,
                                "Ed25519 signature verifies under the "
                                "entry's public key; key_id matches the "
                                "key fingerprint")
        if check == "witness_verify":
            ok, detail = witness_mod.verify_witness(
                kit / vector["anchors"], kit / vector["witness"])
            if ok != expect["ok"]:
                return VectorResult(vid, False,
                                    f"witness ok={ok}, expected "
                                    f"{expect['ok']} ({detail})")
            return VectorResult(vid, True, detail)
        return VectorResult(vid, False, f"unknown check {check!r}")
    except Exception as exc:  # a vector that crashes the checker fails
        return VectorResult(vid, False, f"{type(exc).__name__}: {exc}")


def run_kit(kit_dir: str | Path) -> KitResult:
    """Run every vector in the kit at `kit_dir` and return the results."""
    kit = Path(kit_dir)
    manifest = json.loads((kit / "vectors.json").read_text(encoding="utf-8"))
    return KitResult([_run_vector(kit, v) for v in manifest["vectors"]])
