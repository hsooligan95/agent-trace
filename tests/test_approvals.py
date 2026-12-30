"""Backlog 59: hash-bound human-approval evidence.

A gated action (payload carries approval_required + the exact action
object) is covered only by a human_approval event in the SAME trace
whose action_hash matches the hash of the action exactly as stored.
Altering the action after approval breaks the binding and is flagged;
a bare approval for a different payload, a rejection, or an approval
in another trace does not cover it. Verify surfaces the problems and
exits 3 (intact chain, evidence hole), like INCOMPLETE capture.
"""
from datetime import datetime, timezone

import pytest

from agenttrace import approvals, completeness, store
from agenttrace.cli import main as cli_main
from agenttrace.schema import new_event

ACTION = {"tool": "wire_transfer", "amount_usd": "5000",
          "destination": "acct-123"}


def _gated(action=None, trace_id="run-9"):
    now = datetime.now(timezone.utc).isoformat()
    return new_event(trace_id=trace_id, ts=now, source="ops-agent",
                     agent="ops-agent", type="wire_transfer",
                     payload={"approval_required": True,
                              "action": ACTION if action is None else action})


def _store_with_gated(tmp_path):
    s = tmp_path / "s.jsonl"
    store.append_events(s, [_gated()])
    return s


def test_bound_approval_covers_gated_action(tmp_path):
    s = _store_with_gated(tmp_path)
    approvals.record_approval(s, trace_id="run-9", source="ops-agent",
                              approver="cfo@acme.example", action=ACTION,
                              decision="approved",
                              action_type="wire_transfer")
    report = approvals.assess_approvals(store.load_events(s))
    assert report == {"gated": 1, "approved": 1, "problems": []}
    assert store.verify(s).ok


def test_unapproved_gated_action_is_flagged(tmp_path):
    s = _store_with_gated(tmp_path)
    report = approvals.assess_approvals(store.load_events(s))
    assert report["gated"] == 1 and report["approved"] == 0
    assert "no approval bound" in report["problems"][0]


def test_tampered_action_no_longer_matches_approval(tmp_path):
    """Approve the $5,000 action, then the stored action is rebuilt
    (chain re-computed, the free move) with a $5,000,000 amount: the
    approval must NOT cover it."""
    s = _store_with_gated(tmp_path)
    approvals.record_approval(s, trace_id="run-9", source="ops-agent",
                              approver="cfo@acme.example", action=ACTION,
                              decision="approved")
    entries = store.load_events(s)
    tampered = dict(ACTION, amount_usd="5000000")
    entries[0] = {**entries[0],
                  "payload": {"approval_required": True, "action": tampered}}
    prev = store.GENESIS
    rebuilt = []
    for i, e in enumerate(entries, start=1):
        e = {k: v for k, v in e.items()
             if k not in ("seq", "prev_hash", "hash")}
        e["seq"] = i
        e["prev_hash"] = prev
        e["hash"] = store.event_hash(e)
        prev = e["hash"]
        rebuilt.append(e)
    s.write_text("".join(store.canonical(e) + "\n" for e in rebuilt),
                 encoding="utf-8")
    assert store.verify(s).ok  # the free move: chain still verifies
    report = approvals.assess_approvals(store.load_events(s))
    assert report["approved"] == 0
    assert "no approval bound" in report["problems"][0]


def test_rejection_does_not_cover(tmp_path):
    s = _store_with_gated(tmp_path)
    approvals.record_approval(s, trace_id="run-9", source="ops-agent",
                              approver="cfo@acme.example", action=ACTION,
                              decision="rejected")
    report = approvals.assess_approvals(store.load_events(s))
    assert report["approved"] == 0
    assert "was rejected" in report["problems"][0]


def test_approval_in_another_trace_does_not_bind(tmp_path):
    s = _store_with_gated(tmp_path)
    approvals.record_approval(s, trace_id="other-run", source="ops-agent",
                              approver="cfo@acme.example", action=ACTION,
                              decision="approved")
    report = approvals.assess_approvals(store.load_events(s))
    assert report["approved"] == 0 and len(report["problems"]) == 1


def test_completeness_report_carries_approvals_and_verify_flags(tmp_path):
    s = _store_with_gated(tmp_path)
    report = completeness.completeness_for_store(s)
    assert report["approvals"]["gated"] == 1
    assert report["approvals"]["problems"]
    # Chain intact, evidence hole: exit 3, problem printed.
    assert cli_main(["verify", "--store", str(s)]) == 3
    approvals.record_approval(s, trace_id="run-9", source="ops-agent",
                              approver="cfo@acme.example", action=ACTION,
                              decision="approved")
    assert cli_main(["verify", "--store", str(s)]) == 0


def test_approval_event_validation():
    with pytest.raises(ValueError, match="decision"):
        approvals.approval_event(trace_id="t", source="s", approver="a",
                                 action=ACTION, decision="maybe")
    with pytest.raises(ValueError, match="approver"):
        approvals.approval_event(trace_id="t", source="s", approver="",
                                 action=ACTION, decision="approved")
