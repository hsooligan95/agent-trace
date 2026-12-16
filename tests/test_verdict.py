"""Replay-verdict tests over the REAL producer samples.

Stores are built by ingesting the real sample artifacts (canary
verdict JSON, gate audit JSONL, factory-floor trace JSONL) into one
tmp store, re-keyed to distinct trace IDs so each producer's verdict
is judged on its own trace. Tamper cases mutate in-memory copies of
the loaded store events -- the store on disk is never touched.
"""

import copy
from pathlib import Path

from agenttrace import ingest, store
from agenttrace.schema import KIND_DECISION_RECORD, new_event
from agenttrace.verdict import compare_runs, record_verdict, verdict_for_trace

SAMPLES = Path(__file__).resolve().parent.parent / "samples"

CANARY_TRACE = "trace-verdict-canary"
GATE_TRACE = "trace-verdict-gate"
FACTORY_TRACE = "trace-verdict-factory"


def _build_store(tmp_path):
    path = tmp_path / "store.jsonl"
    batches = [
        (CANARY_TRACE, ingest.ingest_canary_verdict(
            SAMPLES / "canary-verdict.json")),
        (GATE_TRACE, ingest.ingest_gate_audit(
            SAMPLES / "gate-audit.jsonl")),
        (FACTORY_TRACE, ingest.ingest_factory_floor_trace(
            SAMPLES / "factory-floor-trace.jsonl")),
    ]
    for trace_id, events in batches:
        for event in events:
            event["trace_id"] = trace_id
        store.append_events(path, events)
    return path, store.load_events(path)


def _decision(events, trace_id, decision_point=None):
    for e in events:
        if e["trace_id"] == trace_id and e["kind"] == KIND_DECISION_RECORD:
            if decision_point is None \
                    or e["payload"]["decision_point"] == decision_point:
                return e
    raise AssertionError("decision record not found")


# ------------------------------------------------------------------
# Real shapes: every producer's sample verdict verifies.
# ------------------------------------------------------------------

def test_canary_sample_verifies(tmp_path):
    _, events = _build_store(tmp_path)
    result = verdict_for_trace(events, CANARY_TRACE)
    assert result["trace_id"] == CANARY_TRACE
    assert result["verdict"] == "VERIFIED"
    assert result["counts"] == {"verified": 1, "diverged": 0,
                                "unverifiable": 0}
    (decision,) = result["decisions"]
    assert decision["decision_point"] == "agent-canary.compare"
    assert decision["status"] == "VERIFIED"
    assert isinstance(decision["seq"], int)


def test_gate_sample_verifies(tmp_path):
    _, events = _build_store(tmp_path)
    result = verdict_for_trace(events, GATE_TRACE)
    assert result["verdict"] == "VERIFIED"
    assert result["counts"] == {"verified": 2, "diverged": 0,
                                "unverifiable": 0}
    points = {d["decision_point"] for d in result["decisions"]}
    assert points == {"agent-gate.policy", "agent-gate.screening"}
    assert all(d["status"] == "VERIFIED" for d in result["decisions"])


def test_factory_floor_sample_verifies(tmp_path):
    _, events = _build_store(tmp_path)
    result = verdict_for_trace(events, FACTORY_TRACE)
    assert result["verdict"] == "VERIFIED"
    assert result["counts"] == {"verified": 1, "diverged": 0,
                                "unverifiable": 0}
    (decision,) = result["decisions"]
    assert decision["decision_point"] == "factory-floor-agent.groundedness"
    assert decision["status"] == "VERIFIED"


# ------------------------------------------------------------------
# Tampering: re-derivation names the diverged field.
# ------------------------------------------------------------------

def test_tampered_canary_success_rate_diverges(tmp_path):
    _, events = _build_store(tmp_path)
    tampered = copy.deepcopy(events)
    record = _decision(tampered, CANARY_TRACE)
    record["payload"]["evidence"]["candidate_success_rate"] = 0.99
    result = verdict_for_trace(tampered, CANARY_TRACE)
    assert result["verdict"] == "DIVERGED"
    assert result["counts"]["diverged"] == 1
    (decision,) = result["decisions"]
    assert decision["status"] == "DIVERGED"
    assert "candidate_success_rate" in decision["detail"]
    assert "0.99" in decision["detail"]


def test_tampered_claim_grounded_flag_diverges(tmp_path):
    _, events = _build_store(tmp_path)
    tampered = copy.deepcopy(events)
    record = _decision(tampered, FACTORY_TRACE)
    record["payload"]["evidence"]["claims"][0]["grounded"] = False
    result = verdict_for_trace(tampered, FACTORY_TRACE)
    assert result["verdict"] == "DIVERGED"
    (decision,) = result["decisions"]
    assert decision["status"] == "DIVERGED"
    assert "claims[0].grounded" in decision["detail"]


def test_missing_compare_verdict_event_is_unverifiable(tmp_path):
    _, events = _build_store(tmp_path)
    stripped = [e for e in events
                if not (e["trace_id"] == CANARY_TRACE
                        and e["type"] == "compare_verdict")]
    result = verdict_for_trace(stripped, CANARY_TRACE)
    assert result["verdict"] == "UNVERIFIABLE"
    (decision,) = result["decisions"]
    assert decision["status"] == "UNVERIFIABLE"
    assert "compare_verdict" in decision["detail"]


def test_gate_call_id_without_matching_event_diverges(tmp_path):
    _, events = _build_store(tmp_path)
    stripped = [e for e in events
                if not (e["trace_id"] == GATE_TRACE
                        and e["kind"] != KIND_DECISION_RECORD)]
    result = verdict_for_trace(stripped, GATE_TRACE)
    assert result["verdict"] == "DIVERGED"
    assert all(d["status"] == "DIVERGED" for d in result["decisions"])
    assert "recorded input is absent" in result["decisions"][0]["detail"]


# ------------------------------------------------------------------
# Honest limits: generic records and empty traces.
# ------------------------------------------------------------------

def test_generic_decision_record_is_unverifiable():
    event = new_event(
        trace_id="trace-generic", ts="2026-11-21T20:00:00Z",
        source="music-maker", agent="music-maker",
        type="decision_record", kind=KIND_DECISION_RECORD,
        payload={
            "decision_point": "music-maker.score",
            "decider": "music-maker",
            "computed": True,
            "choice": "ship",
            "evidence": {"score": 9},
        })
    result = verdict_for_trace([event], "trace-generic")
    assert result["verdict"] == "UNVERIFIABLE"
    (decision,) = result["decisions"]
    assert decision["status"] == "UNVERIFIABLE"
    assert "no re-derivation convention" in decision["detail"]


def test_mixed_verified_and_unverifiable_is_unverifiable(tmp_path):
    _, events = _build_store(tmp_path)
    generic = new_event(
        trace_id=CANARY_TRACE, ts="2026-11-21T20:00:00Z",
        source="music-maker", agent="music-maker",
        type="decision_record", kind=KIND_DECISION_RECORD,
        payload={"decision_point": "music-maker.score",
                 "choice": "ship", "evidence": {"score": 9}})
    result = verdict_for_trace(events + [generic], CANARY_TRACE)
    assert result["verdict"] == "UNVERIFIABLE"
    assert result["counts"] == {"verified": 1, "diverged": 0,
                                "unverifiable": 1}


def test_empty_trace_has_no_decisions(tmp_path):
    _, events = _build_store(tmp_path)
    result = verdict_for_trace(events, "trace-that-does-not-exist")
    assert result["verdict"] == "NO DECISIONS"
    assert result["decisions"] == []
    assert result["counts"] == {"verified": 0, "diverged": 0,
                                "unverifiable": 0}
    assert verdict_for_trace([], "trace-that-does-not-exist")["verdict"] \
        == "NO DECISIONS"


# ------------------------------------------------------------------
# Cross-run equivalence.
# ------------------------------------------------------------------

def test_compare_runs_against_itself_matches(tmp_path):
    _, events = _build_store(tmp_path)
    result = compare_runs(events, FACTORY_TRACE, events, FACTORY_TRACE)
    assert result["verdict"] == "MATCH"
    assert result["divergences"] == []
    assert result["trace_id_a"] == FACTORY_TRACE
    assert result["trace_id_b"] == FACTORY_TRACE
    assert result["events_a"] == result["events_b"] > 0


def test_compare_runs_against_modified_copy_diverges(tmp_path):
    _, events = _build_store(tmp_path)
    modified = copy.deepcopy(events)
    for e in modified:
        if e["trace_id"] == FACTORY_TRACE:
            e["trace_id"] = "trace-verdict-factory-copy"
    record = _decision(modified, "trace-verdict-factory-copy")
    record["payload"]["choice"] = "abstained"
    result = compare_runs(events, FACTORY_TRACE,
                          modified, "trace-verdict-factory-copy")
    assert result["verdict"] == "DIVERGED"
    assert result["divergences"]
    assert any(d["kind"] == "decisions_differ"
               for d in result["divergences"])


# ------------------------------------------------------------------
# Recording: the verdict becomes part of the signed record.
# ------------------------------------------------------------------

def test_record_verdict_appends_and_chain_verifies(tmp_path):
    path, events = _build_store(tmp_path)
    before = store.verify(path)
    assert before.ok
    verdict = verdict_for_trace(events, GATE_TRACE)
    stored = record_verdict(path, verdict)
    assert stored["type"] == "replay_verdict"
    assert stored["trace_id"] == "attest"
    assert stored["source"] == "agenttrace"
    assert stored["agent"] == "agenttrace-cli"
    assert stored["payload"] == verdict
    assert stored["seq"] == before.count + 1
    after = store.verify(path)
    assert after.ok and after.count == before.count + 1
    assert store.load_events(path)[-1] == stored
