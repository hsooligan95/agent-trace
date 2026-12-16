"""CLI surface for the roadmap batch: provenance, cost, erase,
replay-verdict — exercised through main(), like a user runs them."""
import json
from pathlib import Path

from agenttrace import erasure, store
from agenttrace.cli import main
from agenttrace.schema import new_event

SAMPLES = Path(__file__).parent.parent / "samples"


def _fleet_store(tmp_path):
    s = tmp_path / "fleet.jsonl"
    assert main(["ingest", "--store", str(s),
                 "--canary", str(SAMPLES / "canary-verdict.json"),
                 "--gate", str(SAMPLES / "gate-audit.jsonl"),
                 "--factoryfloor",
                 str(SAMPLES / "factory-floor-trace.jsonl"),
                 "--ledger", str(SAMPLES / "ledger-otlp.json")]) == 0
    return s


def test_provenance_cli_json_and_dot(tmp_path):
    s = _fleet_store(tmp_path)
    out = tmp_path / "graph.json"
    assert main(["provenance", "--store", str(s),
                 "--out", str(out)]) == 0
    graph = json.loads(out.read_text())
    assert graph["decisions"], "the fleet samples carry decisions"
    assert graph["window_edges_are_inference"] is True
    dot = tmp_path / "graph.dot"
    assert main(["provenance", "--store", str(s), "--format", "dot",
                 "--out", str(dot)]) == 0
    assert "shape=box" in dot.read_text()


def test_cost_cli_round_trip(tmp_path):
    s = _fleet_store(tmp_path)
    assert main(["cost", "record", "--store", str(s), "--customer",
                 "acme", "--amount", "0.10"]) == 0
    assert main(["cost", "record", "--store", str(s), "--customer",
                 "acme", "--amount", "0.20"]) == 0
    assert main(["cost", "record", "--store", str(s), "--customer",
                 "acme", "--amount", "not-money"]) == 2
    assert main(["cost", "seal", "--store", str(s)]) == 0
    assert main(["cost", "verify", "--store", str(s)]) == 0
    assert main(["cost", "totals", "--store", str(s),
                 "--customer", "acme"]) == 0


def test_replay_verdict_cli_on_real_samples(tmp_path):
    s = _fleet_store(tmp_path)
    events = store.load_events(s)
    trace_id = events[0]["trace_id"]
    rc = main(["replay-verdict", "--store", str(s),
               "--trace-id", trace_id, "--record"])
    assert rc in (0, 2)  # VERIFIED, or UNVERIFIABLE mix — never a crash
    types = [e["type"] for e in store.load_events(s)]
    assert "replay_verdict" in types
    assert store.verify(s).ok


def test_policy_and_approve_cli_print_seq(tmp_path):
    # Regression: attest._record returned the pre-store event, so the
    # policy/approve CLI printers crashed on ev['seq'] (KeyError)
    # after successfully appending. Found by a real-data run.
    s = tmp_path / "s.jsonl"
    store.append_events(s, [new_event(
        trace_id="t", ts="2026-12-15T00:00:00+00:00", source="x",
        agent="x", type="run_started", payload={})])
    pol = tmp_path / "policy.md"
    pol.write_text("be excellent to each other\n")
    assert main(["policy", "snapshot", str(pol), "--store",
                 str(s)]) == 0
    assert main(["policy", "set", "--store", str(s),
                 "--retention-days", "365"]) == 0
    assert main(["approve", "--store", str(s), "--action-hash",
                 "a" * 64, "--approver", "Andrew",
                 "--decision", "approved"]) == 0


def test_erase_cli_requires_confirm_and_shreds(tmp_path):
    s = tmp_path / "s.jsonl"
    store.append_events(s, [new_event(
        trace_id="t", ts="2026-12-15T00:00:00+00:00", source="x",
        agent="x", type="run_started", payload={})])
    keyring = tmp_path / "keys.json"
    assert main(["erase", "keygen", "--keyring", str(keyring),
                 "--subject", "subject-1"]) == 0
    ev = new_event(trace_id="t", ts="2026-12-15T00:01:00+00:00",
                   source="x", agent="x", type="note",
                   payload={"secret_note": "real payload text"})
    erasure.append_subject_event(s, ev, "subject-1", keyring)
    # No --confirm: refused, nothing destroyed.
    assert main(["erase", "shred", "--store", str(s), "--keyring",
                 str(keyring), "--subject", "subject-1"]) == 2
    assert "subject-1" in erasure.load_keyring(keyring)
    assert main(["erase", "shred", "--store", str(s), "--keyring",
                 str(keyring), "--subject", "subject-1",
                 "--confirm"]) == 0
    assert "subject-1" not in erasure.load_keyring(keyring)
    assert store.verify(s).ok
    types = [e["type"] for e in store.load_events(s)]
    assert "erasure_receipt" in types
