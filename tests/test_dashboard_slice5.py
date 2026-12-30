"""Slice-5 tests: the trace waterfall (/api/waterfall) and the
session-context review queue (/api/review, /api/review-item).

The waterfall pins the honesty rules: a bar's width is the event's
own recorded duration, the interval to the next event, or -- when
timestamps cannot carry an axis -- an equal sequence slot whose
width is explicitly NOT a duration. run_finished's duration_s is
the run's duration and must surface on the segment, never as the
event's own bar.

The review queue pins the Langfuse-#11926 fix: a pending approval
or a block is never shown alone -- its detail carries the whole
trace, the state before/after, and (for approvals) the exact
action payload an approval must bind by hash. Approved actions are
counted, not queued; the queue stays read-only like the rest of
the dashboard.
"""

import http.client
import json
import sys
import threading
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from agenttrace import approvals, store  # noqa: E402
from agenttrace.schema import new_event  # noqa: E402
from dashboard.server import (build_review, build_review_item,  # noqa: E402
                              build_waterfall, make_server)

CONFORMANCE = REPO / "conformance" / "store.jsonl"
FIXTURES = REPO / "tests" / "fixtures"
DRILL = FIXTURES / "drill-store-45d404d0.jsonl"

ACTION = {"tool": "wire_transfer", "amount_usd": "5000",
          "destination": "acct-123"}
ACTION2 = {"tool": "refund", "amount_usd": "250",
           "destination": "acct-123"}
ACTION3 = {"tool": "grant_access", "scope": "prod-db",
           "destination": "svc-deploy"}


def _ts(minute: int, second: int) -> str:
    return f"2026-11-21T19:{minute:02d}:{second:02d}+00:00"


def _ev(ts, type_, payload=None, kind="event", source="ops-agent",
        trace="trace-review"):
    return new_event(trace_id=trace, ts=ts, source=source,
                     agent=source, type=type_,
                     payload=payload or {}, kind=kind)


def _gated(action, ts, type_="wire_transfer", trace="trace-review"):
    return _ev(ts, type_, {"approval_required": True, "action": action},
               trace=trace)


def _review_store(tmp_path) -> Path:
    """One trace: a pending gated action, a block, an approved
    gated action (counted, not queued), a rejected gated action,
    and plain events around them -- a full session to review in."""
    path = tmp_path / "store.jsonl"
    store.append_events(path, [
        _ev(_ts(25, 0), "session_start", {"user": "oncall"}),
        _ev(_ts(25, 5), "tool_call", {"tool": "get_balance"}),
        _gated(ACTION, _ts(25, 10)),
        _ev(_ts(25, 20), "policy_decision",
            {"choice": "BLOCK", "decision_point": "gate.tools",
             "evidence": {"reasons": ["amount over daily limit"]}},
            kind="decision_record", source="agent-gate"),
        _gated(ACTION2, _ts(25, 30), type_="refund"),
        _gated(ACTION3, _ts(25, 40), type_="grant_access"),
        _ev(_ts(25, 50), "note", {"text": "session continues"}),
    ])
    approvals.record_approval(path, trace_id="trace-review",
                              source="ops-agent",
                              approver="cfo@acme.example", action=ACTION2,
                              decision="approved", action_type="refund")
    approvals.record_approval(path, trace_id="trace-review",
                              source="ops-agent",
                              approver="ciso@acme.example", action=ACTION3,
                              decision="rejected",
                              action_type="grant_access")
    return path


def _serve(store_path):
    server = make_server(store_path, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def _request(port, method, path, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(method, path, body=body)
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp.status, data


# ---------------------------------------------------------------------
# Waterfall
# ---------------------------------------------------------------------

def test_waterfall_conformance_timed_bars_and_run_segment():
    wf = build_waterfall(CONFORMANCE)
    assert wf["timing"] == "timestamps"
    assert len(wf["bars"]) == 154  # default trace = the last one
    assert wf["span"] > 0
    assert len(wf["segments"]) == 1
    seg = wf["segments"][0]
    assert seg["kind"] == "run" and seg["events"] == 154
    # run_finished's duration_s is the RUN's duration: it lands on
    # the segment, and the run_finished bar itself is a point.
    assert seg["recorded_duration_s"] is not None
    last = wf["bars"][-1]
    assert last["type"] == "run_finished"
    assert last["basis"] == "point" and last["width"] == 0
    assert last["duration_s"] is None
    first = wf["bars"][0]
    assert first["type"] == "run_started" and first["basis"] == "next"
    starts = [b["start"] for b in wf["bars"]]
    assert starts == sorted(starts)
    assert all(b["width"] >= 0 for b in wf["bars"])
    assert any("stored timestamps" in n for n in wf["notes"])


def test_waterfall_unknown_trace_and_empty_store(tmp_path):
    assert build_waterfall(CONFORMANCE, "trace-nope") is None
    assert build_waterfall(tmp_path / "absent.jsonl") is None


def test_waterfall_sequence_fallback_when_timestamps_carry_no_time(tmp_path):
    path = tmp_path / "store.jsonl"
    same = "2026-11-21T19:25:00+00:00"
    store.append_events(path, [
        _ev(same, "note", {"n": 1}, trace="t-flat"),
        _ev(same, "note", {"n": 2}, trace="t-flat"),
        _ev(same, "note", {"n": 3}, trace="t-flat"),
    ])
    wf = build_waterfall(path, "t-flat")
    assert wf["timing"] == "sequence"
    assert [b["basis"] for b in wf["bars"]] == ["sequence"] * 3
    assert [b["width"] for b in wf["bars"]] == [1.0, 1.0, 1.0]
    assert any("NOT durations" in n for n in wf["notes"])


def test_waterfall_own_duration_wins_over_next_interval(tmp_path):
    path = tmp_path / "store.jsonl"
    store.append_events(path, [
        _ev(_ts(25, 0), "step", {"duration_s": 2.5}, trace="t-dur"),
        _ev(_ts(25, 1), "note", {}, trace="t-dur"),
        _ev(_ts(25, 9), "note", {}, trace="t-dur"),
    ])
    wf = build_waterfall(path, "t-dur")
    bar = wf["bars"][0]
    assert bar["basis"] == "duration"
    assert bar["width"] == 2.5 and bar["duration_s"] == 2.5
    # the next bar still runs to ITS next event (8s), untouched
    assert wf["bars"][1]["basis"] == "next"
    assert wf["bars"][1]["width"] == 8.0


def test_waterfall_drill_anomalies_depth_and_span_durations():
    wf = build_waterfall(DRILL)
    assert wf["timing"] == "timestamps"
    assert wf["anomalies"].get("block", 0) >= 1
    assert wf["anomalies"].get("rollback", 0) >= 1
    assert wf["anomalies"].get("cost", 0) >= 1
    # ledger spans nest by parent_span_id and carry their own
    # recorded latency as the bar width basis
    assert max(b["depth"] for b in wf["bars"]) >= 1
    assert any(b["basis"] == "duration" for b in wf["bars"])
    # the drill record has no run_started/run_finished pair, so the
    # whole trace is one loose segment -- grouping is not invented
    assert len(wf["segments"]) == 1
    assert wf["segments"][0]["kind"] == "loose"


# ---------------------------------------------------------------------
# Review queue
# ---------------------------------------------------------------------

def test_review_lists_pending_rejected_and_incidents(tmp_path):
    rv = build_review(_review_store(tmp_path))
    by_status = {(i["kind"], i["status"]) for i in rv["items"]}
    assert ("approval", "pending") in by_status
    assert ("approval", "rejected") in by_status
    assert ("incident", "block") in by_status
    c = rv["counts"]
    assert c["gated"] == 3 and c["approved"] == 1
    assert c["pending"] == 1 and c["rejected"] == 1
    assert c["incidents"] == 1 and c["items"] == 3
    # the approved refund is counted, never queued
    assert all(i["type"] != "refund" for i in rv["items"])


def test_review_empty_queue_on_conformance_record():
    rv = build_review(CONFORMANCE)
    assert rv["items"] == []
    c = rv["counts"]
    assert c["gated"] == 0 and c["approved"] == 0
    assert c["traces"] == 4 and c["events"] == 314


def test_review_item_carries_the_full_session(tmp_path):
    path = _review_store(tmp_path)
    rv = build_review(path)
    pending = next(i for i in rv["items"] if i["status"] == "pending")
    detail = build_review_item(path, pending["seq"])
    assert detail is not None
    item = detail["item"]
    assert item["action"] == ACTION
    assert item["action_hash"] == approvals.action_hash(ACTION)
    events = store.load_events(path)
    trace_events = [e for e in events
                    if e["trace_id"] == "trace-review"]
    # the WHOLE session is the context, not a window around the item
    assert len(detail["steps"]) == len(trace_events)
    flagged = [s for s in detail["steps"] if s["is_item"]]
    assert len(flagged) == 1 and flagged[0]["seq"] == pending["seq"]
    assert detail["state_after"]["events"] \
        == detail["state_before"]["events"] + 1
    assert detail["state_after"]["last_seq"] == pending["seq"]


def test_review_item_flags_action_changed_after_approval(tmp_path):
    path = tmp_path / "store.jsonl"
    store.append_events(path, [_gated(ACTION, _ts(25, 10))])
    # an approval for the same action TYPE but a different payload:
    # the stored action is not the action that was approved
    approvals.record_approval(path, trace_id="trace-review",
                              source="ops-agent",
                              approver="cfo@acme.example",
                              action=dict(ACTION, amount_usd="50"),
                              decision="approved",
                              action_type="wire_transfer")
    rv = build_review(path)
    assert len(rv["items"]) == 1
    item = rv["items"][0]
    assert item["status"] == "pending"
    assert item["changed_after_approval"] is True
    detail = build_review_item(path, item["seq"])
    appr = detail["item"]["approvals"]
    assert len(appr) == 1 and appr[0]["bound"] is False


def test_review_item_unknown_seq_is_none(tmp_path):
    assert build_review_item(_review_store(tmp_path), 99999) is None


# ---------------------------------------------------------------------
# HTTP surface
# ---------------------------------------------------------------------

def test_slice5_endpoints_and_read_only(tmp_path):
    path = _review_store(tmp_path)
    server, port = _serve(path)
    try:
        status, body = _request(port, "GET", "/api/waterfall")
        assert status == 200
        wf = json.loads(body)
        assert wf["trace_id"] == "trace-review"
        assert len(wf["bars"]) == len(store.load_events(path))

        status, _ = _request(port, "GET", "/api/waterfall?trace=nope")
        assert status == 404

        status, body = _request(port, "GET", "/api/review")
        assert status == 200
        assert json.loads(body)["counts"]["items"] == 3

        rv = build_review(path)
        seq = next(i["seq"] for i in rv["items"]
                   if i["status"] == "pending")
        status, body = _request(port, "GET", f"/api/review-item?seq={seq}")
        assert status == 200
        assert json.loads(body)["item"]["seq"] == seq

        status, _ = _request(port, "GET", "/api/review-item?seq=99999")
        assert status == 404

        # review is display only: writes are refused, like everywhere
        status, _ = _request(port, "POST", "/api/review-item",
                             body=b'{"decision": "approved"}')
        assert status == 405
    finally:
        server.shutdown()
