"""Redaction verification report: re-proving a store's redaction claims.

A store built through the real pipeline verifies; a hand-planted
un-redacted secret, an incomplete redaction, an unknown pattern class,
an inconsistent match count, and a broken chain each fail the report
and name the seq.
"""

import json
from pathlib import Path

from agenttrace import ingest, store
from agenttrace.redact import redaction_report, render_redaction_report
from agenttrace.schema import new_event

SAMPLES = Path(__file__).resolve().parent.parent / "samples"

SECRET = "leak me at planted@example.com or 123-45-6789"


def _event(payload, **kw):
    base = dict(trace_id="trace-report", ts="2026-11-21T00:00:00Z",
                source="test", agent="demo-agent", type="tool_result",
                payload=payload)
    base.update(kw)
    return new_event(**base)


def _write_raw_store(path, events):
    """Write events as a properly chained store WITHOUT the capture
    redaction pass -- the bypass a planted secret would need."""
    prev = store.GENESIS
    with path.open("w", encoding="utf-8") as fh:
        for i, event in enumerate(events, start=1):
            entry = {**event, "seq": i, "prev_hash": prev}
            entry["hash"] = store.event_hash(entry)
            prev = entry["hash"]
            fh.write(json.dumps(entry) + "\n")
    return path


def test_pipeline_store_with_redactions_verifies(tmp_path):
    path = tmp_path / "store.jsonl"
    store.append_events(path, [
        _event({"note": "contact jane.doe@example.com please"}),
        _event({"decision": "BLOCK", "n": 3}),
    ])
    report = redaction_report(path)
    assert report["verdict"] == "VERIFIED"
    assert report["chain_ok"] is True
    assert report["event_count"] == 2
    assert report["events_with_redaction"] == 1
    assert report["events_clean"] == 1
    assert report["findings"] == []
    assert report["head_hash"] == store.load_events(path)[-1]["hash"]


def test_clean_store_reports_no_redactions_recorded(tmp_path):
    path = tmp_path / "store.jsonl"
    store.append_events(path, [_event({"decision": "BLOCK"})])
    report = redaction_report(path)
    assert report["verdict"] == "NO REDACTIONS RECORDED"
    assert report["events_with_redaction"] == 0
    assert report["events_clean"] == 1
    assert report["findings"] == []


def test_planted_unredacted_secret_fails_and_names_seq(tmp_path):
    path = _write_raw_store(tmp_path / "store.jsonl", [
        _event({"decision": "BLOCK"}),
        _event({"note": SECRET}),
    ])
    report = redaction_report(path)
    assert report["verdict"] == "FAILED"
    (finding,) = report["findings"]
    assert finding["kind"] == "UNREDACTED_MATCH"
    assert finding["seq"] == 2
    assert "email" in finding["patterns"]
    assert "ssn" in finding["patterns"]


def test_incomplete_redaction_fails(tmp_path):
    event = _event({"note": "reach planted@example.com"})
    event["redaction"] = {"patterns": ["email"], "matches": 1}
    path = _write_raw_store(tmp_path / "store.jsonl", [event])
    report = redaction_report(path)
    assert report["verdict"] == "FAILED"
    kinds = {f["kind"] for f in report["findings"]}
    assert "INCOMPLETE_REDACTION" in kinds
    assert all(f["seq"] == 1 for f in report["findings"])


def test_unknown_pattern_class_fails(tmp_path):
    event = _event({"note": "scrubbed [REDACTED:EMAIL] here"})
    event["redaction"] = {"patterns": ["email", "made-up-class"],
                          "matches": 1}
    path = _write_raw_store(tmp_path / "store.jsonl", [event])
    report = redaction_report(path)
    assert report["verdict"] == "FAILED"
    (finding,) = [f for f in report["findings"]
                  if f["kind"] == "UNKNOWN_PATTERN_CLASS"]
    assert finding["patterns"] == ["made-up-class"]


def test_match_count_below_token_count_fails(tmp_path):
    event = _event({"note": "[REDACTED:EMAIL] and [REDACTED:SSN]"})
    event["redaction"] = {"patterns": ["email", "ssn"], "matches": 1}
    path = _write_raw_store(tmp_path / "store.jsonl", [event])
    report = redaction_report(path)
    assert report["verdict"] == "FAILED"
    assert any(f["kind"] == "MATCH_COUNT_BELOW_TOKENS"
               for f in report["findings"])


def test_broken_chain_fails_verdict(tmp_path):
    path = tmp_path / "store.jsonl"
    store.append_events(path, [
        _event({"note": "contact jane.doe@example.com please"}),
    ])
    lines = path.read_text(encoding="utf-8").splitlines()
    entry = json.loads(lines[0])
    entry["payload"]["note"] = "tampered"
    path.write_text(json.dumps(entry) + "\n", encoding="utf-8")
    report = redaction_report(path)
    assert report["chain_ok"] is False
    assert report["verdict"] == "FAILED"
    assert any(f["kind"] == "CHAIN_BROKEN" for f in report["findings"])


def test_gate_sample_store_verifies(tmp_path):
    """Real fixture through the real ingest path: the gate sample's
    scrubbed excerpts re-verify clean."""
    path = tmp_path / "store.jsonl"
    store.append_events(path, ingest.ingest_gate_audit(
        SAMPLES / "gate-audit.jsonl"))
    report = redaction_report(path)
    assert report["verdict"] == "VERIFIED"
    assert report["events_with_redaction"] >= 1
    assert report["findings"] == []


def test_render_is_standalone_evidence_markdown(tmp_path):
    path = tmp_path / "store.jsonl"
    store.append_events(path, [
        _event({"note": "contact jane.doe@example.com please"}),
    ])
    report = redaction_report(path)
    text = render_redaction_report(report)
    assert report["head_hash"] in text
    assert "**VERIFIED**" in text
    assert "## Method" in text
    assert "## Limits" in text
    assert "not a proof that no PII" in text
    assert "Operator signature:" in text
    assert "\r" not in text
