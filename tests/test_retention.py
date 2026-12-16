"""Retention configurator: one derivation (retention.py) read by
both get_retention and the bundle's RETENTION.md, warnings that
never block, and the anchored-shrink guard (ci/RETENTION_SPEC.md).
"""
import zipfile
from datetime import datetime, timezone

from agenttrace import anchor, attest, evidence, retention, store
from agenttrace.schema import new_event

KEY = "test-signing-key-not-a-real-secret"


def _store(tmp_path):
    s = tmp_path / "s.jsonl"
    now = datetime.now(timezone.utc).isoformat()
    store.append_events(s, [new_event(trace_id="t", ts=now, source="x",
                                      agent="x", type="run_started",
                                      payload={})])
    return s


def test_unconfigured_store(tmp_path):
    s = _store(tmp_path)
    state = retention.get_retention(s)
    assert state["configured"] is False
    assert state["retention_days"] is None
    assert state["source_seq"] is None
    assert state["legal_hold"] is False
    assert state["anchored"] is None


def test_set_and_get_roundtrip_without_warnings(tmp_path):
    s = _store(tmp_path)
    result = retention.set_retention(s, 365)
    assert result["warnings"] == []
    assert result["event"]["payload"]["retention_days"] == 365
    state = retention.get_retention(s)
    assert state["configured"] is True
    assert state["retention_days"] == 365
    assert state["source_seq"] == result["event"]["seq"]
    assert store.verify(s).ok


def test_below_eu_floor_warns_but_records(tmp_path):
    s = _store(tmp_path)
    result = retention.set_retention(s, 90)
    assert len(result["warnings"]) == 1
    assert "180" in result["warnings"][0]
    assert "Art. 19" in result["warnings"][0]
    # Warnings never block: the value is on the record.
    assert retention.get_retention(s)["retention_days"] == 90
    assert store.verify(s).ok


def test_invalid_days_rejected_before_writing(tmp_path):
    s = _store(tmp_path)
    for bad in (0, -5):
        try:
            retention.set_retention(s, bad)
            raise AssertionError("should have raised")
        except ValueError:
            pass
    assert retention.get_retention(s)["configured"] is False


def test_legal_hold_fold_is_per_field(tmp_path):
    s = _store(tmp_path)
    retention.set_retention(s, 365)
    attest.set_policy(s, legal_hold=True)
    state = retention.get_retention(s)
    # A hold-only policy event must not clear the retention value.
    assert state["retention_days"] == 365
    assert state["legal_hold"] is True
    assert state["legal_hold_seq"] > state["source_seq"]


def test_anchored_flag_and_shrink_warning(tmp_path):
    s = _store(tmp_path)
    a = tmp_path / "anchors.jsonl"
    retention.set_retention(s, 365)
    # Not yet anchored.
    assert retention.get_retention(s, a)["anchored"] is False
    anchor.anchor_store(s, a, KEY, environment="test")
    assert retention.get_retention(s, a)["anchored"] is True
    # 200 days is above the EU floor, so the ONLY warning must be
    # the anchored-shrink one.
    result = retention.set_retention(s, 200, anchors_path=a)
    assert len(result["warnings"]) == 1
    assert "anchored" in result["warnings"][0]
    assert "365" in result["warnings"][0]
    # The shrink is recorded, and the new event is not yet anchored.
    assert result["retention"]["retention_days"] == 200
    assert result["retention"]["anchored"] is False
    assert store.verify(s).ok


def test_unanchored_shrink_has_no_shrink_warning(tmp_path):
    s = _store(tmp_path)
    a = tmp_path / "anchors.jsonl"
    retention.set_retention(s, 365)
    result = retention.set_retention(s, 200, anchors_path=a)
    assert result["warnings"] == []


def test_bundle_retention_reflects_configured_value(tmp_path,
                                                    monkeypatch):
    monkeypatch.setenv("AGENTTRACE_SIGNING_KEY", KEY)
    s = _store(tmp_path)
    a = tmp_path / "anchors.jsonl"
    retention.set_retention(s, 365)
    anchor.anchor_store(s, a, KEY, environment="test")
    z = tmp_path / "bundle.zip"
    evidence.build_bundle(s, a, None, z)
    with zipfile.ZipFile(z) as zf:
        text = zf.read("RETENTION.md").decode()
    assert "policy_change event at seq 2 (365 days)" in text
    assert "configured 365 days — above the EU AI Act Art. 19 " \
           "six-month floor" in text
    assert "Retain until at least" in text


def test_bundle_retention_names_below_floor_value(tmp_path):
    s = _store(tmp_path)
    retention.set_retention(s, 90)
    z = tmp_path / "bundle.zip"
    evidence.build_bundle(s, None, None, z)
    with zipfile.ZipFile(z) as zf:
        text = zf.read("RETENTION.md").decode()
    assert "configured 90 days — below the EU AI Act Art. 19 " \
           "six-month floor" in text


def test_bundle_retention_unconfigured_keeps_default(tmp_path):
    s = _store(tmp_path)
    z = tmp_path / "bundle.zip"
    evidence.build_bundle(s, None, None, z)
    with zipfile.ZipFile(z) as zf:
        text = zf.read("RETENTION.md").decode()
    assert "the six-month floor (EU AI Act Art. 12/19)" in text
    assert "no retention configured in the record" in text
    assert "this declaration uses 183 days" in text
