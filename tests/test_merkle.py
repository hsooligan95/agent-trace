"""Merkle inclusion proofs: prove one event is in the signed record
without disclosing the rest — and the anchor-side commitment."""
import hashlib
import json
from pathlib import Path

import pytest

from agenttrace import anchor, merkle, store
from agenttrace.cli import main
from agenttrace.schema import new_event

KEY = "test-signing-key-not-a-real-secret"


def _hashes(n):
    return [hashlib.sha256(f"event-{i}".encode()).hexdigest()
            for i in range(n)]


def test_proofs_round_trip_all_sizes():
    for n in (1, 2, 3, 5, 8, 9, 31):
        hashes = _hashes(n)
        for i in range(n):
            proof = merkle.prove(hashes, i)
            assert proof["root"] == merkle.root(hashes)
            assert merkle.verify_proof(hashes[i], proof)


def test_wrong_leaf_and_wrong_root_fail():
    hashes = _hashes(6)
    proof = merkle.prove(hashes, 2)
    assert not merkle.verify_proof(hashes[3], proof)
    proof2 = dict(proof, root=merkle.root(_hashes(7)))
    assert not merkle.verify_proof(hashes[2], proof2)


def test_golden_proof_position_binding():
    kit = Path(__file__).resolve().parent.parent / "conformance"
    vectors = json.loads((kit / "vectors.json").read_text())["vectors"]
    proof = next(v["proof"] for v in vectors
                 if v["id"] == "golden-merkle-proof-seq-42")
    leaf = store.load_events(kit / "store.jsonl")[41]["hash"]
    assert merkle.verify_proof(leaf, proof)
    assert not merkle.verify_proof(leaf, dict(proof, leaf_index=40))
    assert not merkle.verify_proof(leaf, dict(proof, leaf_count=1))


@pytest.mark.parametrize("field,value", [
    ("leaf_index", True), ("leaf_index", 0.0), ("leaf_index", "0"),
    ("leaf_index", -1), ("leaf_index", 5), ("leaf_index", None),
    ("leaf_count", True), ("leaf_count", 5.0), ("leaf_count", "5"),
    ("leaf_count", 0), ("leaf_count", -1), ("leaf_count", None),
])
def test_invalid_position_metadata_fails(field, value):
    hashes = _hashes(5)
    proof = merkle.prove(hashes, 0)
    assert not merkle.verify_proof(hashes[0], dict(proof, **{field: value}))


def test_position_requires_both_fields_and_exact_height():
    hashes = _hashes(5)
    proof = merkle.prove(hashes, 4)
    for field in ("leaf_index", "leaf_count"):
        partial = dict(proof)
        del partial[field]
        assert not merkle.verify_proof(hashes[4], partial)
    for siblings in (proof["siblings"][:-1], proof["siblings"] * 2):
        assert not merkle.verify_proof(
            hashes[4], dict(proof, siblings=siblings))
    single = merkle.prove(hashes[:1], 0)
    assert not merkle.verify_proof(hashes[0], dict(single, leaf_hash=hashes[1]))


def test_position_binds_side_and_self_sibling():
    hashes = _hashes(5)
    proof = merkle.prove(hashes, 4)
    for level, change in ((0, {"side": "left"}),
                          (0, {"hash": hashes[0]}),
                          (1, {"hash": hashes[1]})):
        siblings = [dict(step) for step in proof["siblings"]]
        siblings[level].update(change)
        node = hashes[4]
        for step in siblings:
            left, right = ((node, step["hash"]) if step["side"] == "right"
                           else (step["hash"], node))
            node = hashlib.sha256(bytes.fromhex(left + right)).hexdigest()
        tampered = dict(proof, siblings=siblings, root=node)
        assert not merkle.verify_proof(hashes[4], tampered)
        legacy = {k: v for k, v in tampered.items()
                  if k not in ("leaf_index", "leaf_count")}
        assert merkle.verify_proof(hashes[4], legacy)


def test_legacy_fold_only_proof_still_verifies():
    hashes = _hashes(5)
    proof = merkle.prove(hashes, 4)
    legacy = {k: v for k, v in proof.items()
              if k not in ("leaf_index", "leaf_count")}
    assert merkle.verify_proof(hashes[4], legacy)
    assert merkle.verify_proof(hashes[4], dict(legacy, leaf_hash=hashes[0]))


def _anchored(tmp_path, n=5):
    s, a = tmp_path / "s.jsonl", tmp_path / "a.jsonl"
    evs = [new_event(trace_id="t", ts=f"2026-11-21T00:00:0{i}Z",
                     source="x", agent="x", type="run_started",
                     payload={"i": i}) for i in range(n)]
    store.append_events(s, evs)
    entry = anchor.anchor_store(s, a, KEY, environment="test")
    return s, a, entry


def test_anchor_commits_merkle_root(tmp_path):
    s, a, entry = _anchored(tmp_path)
    hashes = [e["hash"] for e in store.load_events(s)]
    assert entry["merkle_root"] == merkle.root(hashes)
    assert anchor.verify_anchor_log(a, KEY).ok  # root is signed payload


def test_cli_prove_and_check(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTTRACE_SIGNING_KEY", KEY)
    s, a, _ = _anchored(tmp_path)
    proof_file = tmp_path / "proof.json"
    rc = main(["prove", "--store", str(s), "--anchors", str(a),
               "--seq", "3", "--out", str(proof_file)])
    assert rc == 0
    rc = main(["prove", "--check", str(proof_file)])
    assert rc == 0


def test_cli_prove_check_rejects_wrong_index(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTTRACE_SIGNING_KEY", KEY)
    s, a, _ = _anchored(tmp_path)
    proof_file = tmp_path / "proof.json"
    assert main(["prove", "--store", str(s), "--anchors", str(a),
                 "--seq", "3", "--out", str(proof_file)]) == 0
    doc = json.loads(proof_file.read_text())
    doc["proof"]["leaf_index"] = 1
    proof_file.write_text(json.dumps(doc) + "\n")
    assert main(["prove", "--check", str(proof_file)]) == 1


def test_prove_detects_event_swap(tmp_path, monkeypatch):
    import json
    monkeypatch.setenv("AGENTTRACE_SIGNING_KEY", KEY)
    s, a, _ = _anchored(tmp_path)
    proof_file = tmp_path / "proof.json"
    assert main(["prove", "--store", str(s), "--anchors", str(a),
                 "--seq", "3", "--out", str(proof_file)]) == 0
    doc = json.loads(proof_file.read_text())
    doc["event"]["payload"]["i"] = 999  # alter the disclosed event
    proof_file.write_text(json.dumps(doc))
    assert main(["prove", "--check", str(proof_file)]) == 1


def test_prove_needs_a_covering_anchor(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTTRACE_SIGNING_KEY", KEY)
    s, a, _ = _anchored(tmp_path, n=3)
    store.append_events(s, [new_event(
        trace_id="t", ts="2026-11-21T00:09:00Z", source="x", agent="x",
        type="run_started", payload={})])
    # seq 4 exists but no anchor covers it yet
    assert main(["prove", "--store", str(s), "--anchors", str(a),
                 "--seq", "4"]) == 1
