"""Backlog 58: legal holds — chained place/lift events that gate
erasure. An active hold covering any event in an erasure refuses it,
naming the hold; a lifted hold no longer blocks; holds themselves are
ordinary chained events, so the chain verifies throughout."""
from datetime import datetime, timezone

import pytest

from agenttrace import erasure, holds, store
from agenttrace.cli import main as cli_main
from agenttrace.schema import new_event


def _event(payload, trace_id="t"):
    now = datetime.now(timezone.utc).isoformat()
    return new_event(trace_id=trace_id, ts=now, source="alpha",
                     agent="x", type="run_started", payload=payload)


def _subject_store(tmp_path, subject="alice"):
    s = tmp_path / "s.jsonl"
    k = tmp_path / "keyring.json"
    erasure.add_subject_key(k, subject)
    erasure.append_subject_event(s, _event({"note": "secret"}), subject, k)
    return s, k


def test_place_and_list_active_hold(tmp_path):
    s = tmp_path / "s.jsonl"
    store.append_events(s, [_event({"n": 1})])
    placed = holds.place_hold(s, matter="ACME v. Beta, 26-cv-101",
                              by="counsel@acme.example")
    assert placed["type"] == holds.TYPE_PLACED
    assert placed["payload"]["matter"] == "ACME v. Beta, 26-cv-101"
    active = holds.active_holds(store.load_events(s))
    assert [h["seq"] for h in active] == [placed["seq"]]
    assert store.verify(s).ok


def test_hold_blocks_erasure_and_names_itself(tmp_path):
    s, k = _subject_store(tmp_path)
    holds.place_hold(s, matter="ACME v. Beta, 26-cv-101",
                     by="counsel@acme.example")
    with pytest.raises(ValueError, match="legal hold 'ACME v. Beta"):
        erasure.erase_subject(s, k, "alice")
    # Nothing was shredded: the key still exists, no receipt appended.
    assert "alice" in erasure.load_keyring(k)
    types = [e["type"] for e in store.load_events(s)]
    assert "erasure_receipt" not in types


def test_lifted_hold_no_longer_blocks(tmp_path):
    s, k = _subject_store(tmp_path)
    placed = holds.place_hold(s, matter="M-1", by="counsel@acme.example")
    holds.lift_hold(s, hold_seq=placed["seq"], by="counsel@acme.example",
                    reason="matter settled")
    assert holds.active_holds(store.load_events(s)) == []
    receipt = erasure.erase_subject(s, k, "alice")
    assert receipt["type"] == "erasure_receipt"
    assert store.verify(s).ok


def test_scoped_hold_outside_range_does_not_block(tmp_path):
    s, k = _subject_store(tmp_path)
    # The subject's encrypted event is seq 1; hold only seq 99+.
    holds.place_hold(s, matter="M-2", by="counsel@acme.example",
                     seq_from=99)
    receipt = erasure.erase_subject(s, k, "alice")
    assert receipt["type"] == "erasure_receipt"


def test_scoped_hold_on_other_trace_does_not_block(tmp_path):
    s, k = _subject_store(tmp_path)
    holds.place_hold(s, matter="M-3", by="counsel@acme.example",
                     scope_trace_id="some-other-trace")
    receipt = erasure.erase_subject(s, k, "alice")
    assert receipt["type"] == "erasure_receipt"


def test_lift_unknown_or_inactive_hold_refused(tmp_path):
    s = tmp_path / "s.jsonl"
    store.append_events(s, [_event({"n": 1})])
    with pytest.raises(ValueError, match="no active legal hold"):
        holds.lift_hold(s, hold_seq=42, by="counsel@acme.example")


def test_cli_hold_round_trip(tmp_path):
    s, _k = _subject_store(tmp_path)
    assert cli_main(["hold", "place", "--store", str(s),
                     "--matter", "M-9", "--by", "counsel@acme.example"]) == 0
    assert cli_main(["hold", "list", "--store", str(s)]) == 0
    placed = holds.active_holds(store.load_events(s))[0]
    assert cli_main(["hold", "lift", "--store", str(s),
                     "--hold-seq", str(placed["seq"]),
                     "--by", "counsel@acme.example"]) == 0
    assert holds.active_holds(store.load_events(s)) == []
