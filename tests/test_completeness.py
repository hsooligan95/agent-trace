"""Capture-completeness tests (ci/CAPTURE_COMPLETENESS_SPEC.md).

The core distinction under test: integrity (the hash chain) and
completeness (whether capture was whole) are separate dimensions.
A record can be intact but incomplete, and verify must say so.
"""

import json
from pathlib import Path

from agenttrace import completeness, emit, ingest, store
from agenttrace.cli import main as cli_main
from agenttrace.schema import new_event

TRACE = "trace-completeness-1"
SRC = "test-producer"


def _data(n, trace=TRACE):
    return [new_event(trace_id=trace, ts="2026-12-16T00:00:00+00:00",
                      source=SRC, agent=SRC, type=f"work_{i}",
                      payload={"i": i}) for i in range(n)]


def _attested_store(path, n=3, expected=None):
    events = [completeness.started_event(
        trace_id=TRACE, source=SRC, run_id="run-1")]
    events += _data(n)
    events.append(completeness.finished_event(
        trace_id=TRACE, source=SRC, run_id="run-1",
        expected_event_count=n if expected is None else expected))
    store.append_events(path, events)
    return path


def test_attested_complete_run_verifies_complete(tmp_path):
    path = _attested_store(tmp_path / "s.jsonl")
    assert store.verify(path).ok
    report = completeness.completeness_for_store(path)
    assert report["state"] == completeness.COMPLETE
    run = report["runs"][0]
    assert run["run_id"] == "run-1"
    assert run["segments"][0]["expected_event_count"] == 3
    assert run["segments"][0]["actual_event_count"] == 3
    assert cli_main(["verify", "--store", str(path)]) == 0


def test_verify_prints_both_dimensions(tmp_path, capsys):
    path = _attested_store(tmp_path / "s.jsonl")
    assert cli_main(["verify", "--store", str(path)]) == 0
    out = capsys.readouterr().out
    assert "Chain OK" in out
    assert "Completeness: COMPLETE" in out


def test_declared_gap_is_intact_but_incomplete(tmp_path, capsys):
    """The concrete distinction: a producer restart declares a gap;
    every hash still verifies, yet completeness is INCOMPLETE."""
    path = tmp_path / "s.jsonl"
    events = [completeness.started_event(
        trace_id=TRACE, source=SRC, run_id="run-1")]
    events += _data(2)
    events.append(completeness.gap_event(
        trace_id=TRACE, source=SRC, run_id="run-1",
        last_seq_before=2, first_seq_after=5,
        reason="producer restarted"))
    events.append(completeness.started_event(
        trace_id=TRACE, source=SRC, run_id="run-1"))
    events += _data(1)
    events.append(completeness.finished_event(
        trace_id=TRACE, source=SRC, run_id="run-1",
        expected_event_count=1))
    store.append_events(path, events)

    assert store.verify(path).ok  # integrity: intact
    report = completeness.completeness_for_store(path)
    assert report["state"] == completeness.INCOMPLETE
    run = report["runs"][0]
    assert run["gaps"][0]["last_seq_before"] == 2
    assert run["gaps"][0]["first_seq_after"] == 5
    assert "producer restarted" in run["problems"][0]
    # Exit 3: intact but incomplete -- distinct from integrity's 1.
    assert cli_main(["verify", "--store", str(path)]) == 3
    out = capsys.readouterr().out
    assert "Chain OK" in out
    assert "Completeness: INCOMPLETE" in out
    assert "run-1" in out


def test_dropped_events_inside_attested_run_are_incomplete(tmp_path):
    path = _attested_store(tmp_path / "s.jsonl", n=4)
    copy = tmp_path / "copy.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    # Delete one data event (seq 3) from the scratch copy.
    kept = [ln for ln in lines if json.loads(ln)["seq"] != 3]
    copy.write_text("\n".join(kept) + "\n", encoding="utf-8")
    # Integrity verdict is whatever the chain itself gives: broken.
    assert not store.verify(copy).ok
    # Completeness independently names the run and the mismatch:
    # the recount (3 present) is re-derived, not trusted.
    report = completeness.assess_completeness(store.load_events(copy))
    assert report["state"] == completeness.INCOMPLETE
    problem = report["runs"][0]["problems"][0]
    assert "count mismatch" in problem
    assert "declared 4" in problem and "holds 3" in problem


def test_legacy_store_is_not_attested_and_verifies_as_before(tmp_path,
                                                             capsys):
    path = tmp_path / "legacy.jsonl"
    store.append_events(path, _data(3))
    assert store.verify(path).ok
    report = completeness.completeness_for_store(path)
    assert report["state"] == completeness.NOT_ATTESTED
    assert report["runs"] == []
    assert cli_main(["verify", "--store", str(path)]) == 0
    out = capsys.readouterr().out
    assert "Chain OK" in out
    assert "Completeness: NOT ATTESTED" in out


def test_forged_expected_count_is_caught_by_rederivation(tmp_path):
    path = _attested_store(tmp_path / "s.jsonl", n=3)
    copy = tmp_path / "forged.jsonl"
    lines = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        entry = json.loads(ln)
        if entry["type"] == "capture_run_finished":
            entry["payload"]["expected_event_count"] = 99
            ln = json.dumps(entry)
        lines.append(ln)
    copy.write_text("\n".join(lines) + "\n", encoding="utf-8")
    # The edit breaks the chain hash (integrity) ...
    assert not store.verify(copy).ok
    # ... and the recount independently disagrees with the claim.
    report = completeness.assess_completeness(store.load_events(copy))
    assert report["state"] == completeness.INCOMPLETE
    assert "declared 99" in report["runs"][0]["problems"][0]


def test_unclosed_run_is_incomplete(tmp_path):
    path = tmp_path / "s.jsonl"
    store.append_events(path, [
        completeness.started_event(trace_id=TRACE, source=SRC,
                                   run_id="run-open"),
        *_data(1),
    ])
    report = completeness.completeness_for_store(path)
    assert report["state"] == completeness.INCOMPLETE
    assert "never closed" in report["runs"][0]["problems"][0]


def test_gap_reason_defaults_to_honest_unknown():
    event = completeness.gap_event(trace_id=TRACE, source=SRC,
                                   run_id="r", reason="")
    assert event["payload"]["reason"] == "unknown"
    assert event["payload"]["last_seq_before"] is None


def test_ingest_drop_with_completeness_attestation(tmp_path):
    drop = tmp_path / "drop.jsonl"
    lines = [new_event(trace_id=TRACE, ts="2026-12-16T00:00:00+00:00",
                       source=SRC, agent=SRC, type="work",
                       payload={"i": i}) for i in range(3)]
    drop.write_text("".join(json.dumps(e) + "\n" for e in lines),
                    encoding="utf-8")
    path = tmp_path / "s.jsonl"
    added, skipped = ingest.ingest_drop_into_store(
        path, drop, attest_completeness=True)
    assert (added, skipped) == (3, 0)
    assert store.verify(path).ok
    report = completeness.completeness_for_store(path)
    assert report["state"] == completeness.COMPLETE
    assert report["attested_runs"] == 1
    seg = report["runs"][0]["segments"][0]
    assert seg["expected_event_count"] == 3
    assert seg["actual_event_count"] == 3
    # Re-ingest: nothing added, no second attestation.
    added, skipped = ingest.ingest_drop_into_store(
        path, drop, attest_completeness=True)
    assert (added, skipped) == (0, 3)
    report = completeness.completeness_for_store(path)
    assert report["attested_runs"] == 1
    assert report["state"] == completeness.COMPLETE


def test_ingest_drop_without_flag_stays_not_attested(tmp_path):
    drop = tmp_path / "drop.jsonl"
    drop.write_text(json.dumps(new_event(
        trace_id=TRACE, ts="2026-12-16T00:00:00+00:00", source=SRC,
        agent=SRC, type="work", payload={})) + "\n", encoding="utf-8")
    path = tmp_path / "s.jsonl"
    ingest.ingest_drop_into_store(path, drop)
    report = completeness.completeness_for_store(path)
    assert report["state"] == completeness.NOT_ATTESTED


def test_emit_helpers_produce_attested_run(tmp_path, monkeypatch):
    drop = tmp_path / "drop.jsonl"
    monkeypatch.setenv("AGENTTRACE_DROP", str(drop))
    monkeypatch.setenv("AGENTTRACE_TRACE_ID", TRACE)
    monkeypatch.setenv("AGENTTRACE_SOURCE", SRC)
    monkeypatch.delenv("AGENTTRACE_STORE", raising=False)
    assert emit.emit_run_started(run_id="run-emit")
    assert emit.emit("work", {"i": 0})
    assert emit.emit("work", {"i": 1})
    assert emit.emit_run_finished(run_id="run-emit",
                                  expected_event_count=2)
    path = tmp_path / "s.jsonl"
    added, _ = ingest.ingest_drop_into_store(path, drop)
    assert added == 4
    report = completeness.completeness_for_store(path)
    assert report["state"] == completeness.COMPLETE
    assert report["runs"][0]["run_id"] == "run-emit"


def test_record_helpers_append_to_store(tmp_path):
    path = tmp_path / "s.jsonl"
    completeness.record_run_started(path, trace_id=TRACE, source=SRC,
                                    run_id="run-rec")
    store.append_events(path, _data(1))
    ev = completeness.record_run_finished(
        path, trace_id=TRACE, source=SRC, run_id="run-rec",
        expected_event_count=1)
    assert ev["seq"] == 3 and "hash" in ev
    report = completeness.completeness_for_store(path)
    assert report["state"] == completeness.COMPLETE


def test_proof_fixture_samples_have_no_completeness_events():
    # The repo's real producer samples predate completeness: they
    # must assess NOT ATTESTED, never COMPLETE.
    samples = Path(__file__).resolve().parent.parent / "samples"
    events = ingest.ingest_factory_floor_trace(
        samples / "factory-floor-trace.jsonl")
    for e in events:
        e.setdefault("seq", 0)
    report = completeness.assess_completeness(events)
    assert report["state"] == completeness.NOT_ATTESTED
