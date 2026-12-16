"""Merkle inclusion proofs: prove one event is in the signed record
without disclosing the rest — and the anchor-side commitment."""
import hashlib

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
