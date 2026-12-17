"""Cycle 6 scale fix: evidence gather threads its already-verified
chain result and already-loaded events through the anchor check
and the access receipt instead of re-verifying / re-reading the
store (a 50k-event evidence run parsed the store 7 times). These
tests pin that the optimised path is verdict-identical to the
default re-checking path — including on a tampered store, where
the threaded path must still refuse.
"""

from __future__ import annotations

from agenttrace import accesslog, anchor, evidence, store
from agenttrace.schema import new_event

KEY = "test-signing-key-not-a-real-secret"


def _anchored_store(tmp_path, n=4):
    s = tmp_path / "store.jsonl"
    a = tmp_path / "anchors.jsonl"
    evs = [new_event(trace_id="trace-perf", ts=f"2026-11-21T00:00:0{i}Z",
                     source="agent-canary", agent="agent-canary",
                     type="run_started", payload={"i": i})
           for i in range(n)]
    store.append_events(s, evs)
    anchor.anchor_store(s, a, KEY, environment="test")
    return s, a


def test_threaded_anchor_check_matches_default(tmp_path):
    s, a = _anchored_store(tmp_path)
    default = anchor.verify_against_anchors(s, a, KEY)
    events = store.load_events(s)
    chain = store.verify(s)
    threaded = anchor.verify_against_anchors(
        s, a, KEY, events=events, verified=chain)
    assert threaded.ok == default.ok
    assert threaded.detail == default.detail


def test_verify_and_load_events_matches_separate_calls(tmp_path):
    s, _a = _anchored_store(tmp_path)
    result, events = store.verify_and_load_events(s)
    assert result == store.verify(s)
    assert events == store.load_events(s)


def test_threaded_anchor_check_still_refuses_tamper(tmp_path):
    s, a = _anchored_store(tmp_path)
    lines = s.read_text().splitlines()
    lines[1] = lines[1].replace('"i": 1', '"i": 99')
    s.write_text("\n".join(lines) + "\n")
    chain = store.verify(s)
    assert not chain.ok
    threaded = anchor.verify_against_anchors(
        s, a, KEY, events=None, verified=chain)
    assert not threaded.ok
    assert "chain broken" in threaded.detail


def test_store_head_from_supplied_events_matches_default(tmp_path):
    s, _a = _anchored_store(tmp_path)
    events = store.load_events(s)
    assert anchor.store_head(s, events=events) == anchor.store_head(s)


def test_gather_verdict_unchanged_on_anchored_store(tmp_path):
    s, a = _anchored_store(tmp_path)
    report = evidence.gather(s, a, key=KEY)
    assert evidence.verified(report)
    assert report["anchor_state"] == "verified"
    assert report["event_count"] == 4


def test_record_access_with_precomputed_head_count(tmp_path):
    s, _a = _anchored_store(tmp_path)
    events = store.load_events(s)
    entry = accesslog.record_access(
        s, action="evidence",
        store_head_count=(events[-1]["hash"], len(events)))
    assert entry["store_head"] == events[-1]["hash"]
    assert entry["store_events"] == len(events)
    ok, detail = accesslog.verify_access_log(s)
    assert ok, detail
