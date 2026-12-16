"""Attestations: coverage statements, policy records, approval
receipts — all ordinary chained events, all verifiable."""
import hashlib
import json
from datetime import datetime, timezone

from agenttrace import attest, store
from agenttrace.cli import main
from agenttrace.schema import new_event


def _store(tmp_path, sources=("alpha", "beta")):
    s = tmp_path / "s.jsonl"
    now = datetime.now(timezone.utc).isoformat()
    evs = [new_event(trace_id="t", ts=now, source=src, agent="x",
                     type="run_started", payload={}) for src in sources]
    store.append_events(s, evs)
    return s


def test_coverage_names_the_missing_source(tmp_path):
    s = _store(tmp_path)
    report = attest.coverage_report(s, ["alpha", "beta", "gamma"])
    assert report["missing"] == ["gamma"]
    assert report["present"]["alpha"]["events"] == 1


def test_coverage_recorded_as_a_chained_event(tmp_path):
    s = _store(tmp_path)
    report = attest.coverage_report(s, ["alpha", "gamma"])
    ev = attest.record_coverage(s, report)
    assert ev["type"] == "coverage_attestation"
    assert "gamma" in ev["payload"]["statement"]
    assert store.verify(s).ok


def test_coverage_cli_exit_code(tmp_path):
    s = _store(tmp_path)
    exp = tmp_path / "expect.json"
    exp.write_text(json.dumps({"sources": ["alpha", "gamma"]}))
    assert main(["coverage", "--store", str(s), "--expect",
                 str(exp)]) == 1
    exp.write_text(json.dumps({"sources": ["alpha", "beta"]}))
    assert main(["coverage", "--store", str(s), "--expect",
                 str(exp), "--record"]) == 0
    types = [e["type"] for e in store.load_events(s)]
    assert "coverage_attestation" in types


def test_policy_snapshot_binds_the_file_digest(tmp_path):
    s = _store(tmp_path)
    pol = tmp_path / "policy.md"
    pol.write_text("agents must never email customers directly\n")
    ev = attest.snapshot_policy(s, pol)
    assert ev["payload"]["sha256"] == hashlib.sha256(
        pol.read_bytes()).hexdigest()
    assert store.verify(s).ok


def test_policy_change_and_approval_receipt(tmp_path):
    s = _store(tmp_path)
    ev = attest.set_policy(s, retention_days=365, legal_hold=True)
    assert ev["payload"]["retention_days"] == 365
    assert ev["payload"]["legal_hold"] is True
    rc = attest.record_approval(s, "a" * 64, "Andrew", "approved")
    assert rc["payload"]["approver"] == "Andrew"
    assert store.verify(s).ok


def test_approval_rejects_a_weak_binding(tmp_path):
    s = _store(tmp_path)
    try:
        attest.record_approval(s, "short", "Andrew", "approved")
        raise AssertionError("should have raised")
    except ValueError:
        pass
