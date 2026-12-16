"""Cycle 5 lane 2: signer isolation, measured and recorded in anchors.

The grade is DERIVED from measurements taken from the real system
at anchor time — never self-declared. A same-user dev setup must
grade co-located (the lowest level); if the rubric ever grades it
higher, the rubric is wrong. The recorded block lives inside the
signed payload of NEW anchors only: old anchors and old stores
verify exactly as before. See ci/SIGNER_ISOLATION_SPEC.md.
"""
import json
import os

import pytest

from agenttrace import anchor, signer_isolation as si, store
from agenttrace.cli import main as cli_main
from agenttrace.schema import new_event

KEY = "test-signing-key-not-a-real-secret"


def _events(n=3, trace_id="trace-si"):
    return [new_event(trace_id=trace_id, ts=f"2026-12-15T00:00:0{i}Z",
                      source="test", agent="test", type=f"e{i}",
                      payload={"i": i}) for i in range(n)]


def _store(tmp_path):
    path = tmp_path / "store.jsonl"
    store.append_events(path, _events())
    return path


def _base_measurements(**over):
    m = {
        "key_class": "ed25519-private-key-file",
        "key_source": "file",
        "key_path": "/elsewhere/signing-key.pem",
        "key_file_mode": "0600",
        "key_file_world_readable": False,
        "key_file_group_readable": False,
        "key_file_owner_uid": 999,
        "key_file_gid": 999,
        "process_euid": 1000,
        "process_gids": [1000],
        "key_owner_is_process_user": False,
        "producer_roots": ["/home/producer"],
        "key_under_producer_roots": False,
        "signing_process": "same-process",
    }
    m.update(over)
    return m


# ------------------------------------------------------------------
# Rubric unit tests (synthetic measurement dicts)

def test_rubric_separated_user_when_every_fact_is_separate():
    assert si.grade(_base_measurements()) == "separated-user"


def test_rubric_env_key_is_co_located():
    m = _base_measurements(key_class="hmac-shared-secret",
                           key_source="env", key_path=None,
                           key_file_mode=None, key_file_owner_uid=None,
                           key_owner_is_process_user=None,
                           key_under_producer_roots=None)
    assert si.grade(m) == "co-located"


def test_rubric_same_owner_is_co_located():
    m = _base_measurements(key_file_owner_uid=1000,
                           key_owner_is_process_user=True)
    assert si.grade(m) == "co-located"


def test_rubric_key_under_producer_roots_is_co_located():
    m = _base_measurements(key_under_producer_roots=True)
    assert si.grade(m) == "co-located"


def test_rubric_world_readable_is_co_located():
    m = _base_measurements(key_file_mode="0644",
                           key_file_world_readable=True)
    assert si.grade(m) == "co-located"


def test_rubric_group_readable_by_own_group_is_co_located():
    m = _base_measurements(key_file_mode="0640",
                           key_file_group_readable=True,
                           key_file_gid=1000)
    assert si.grade(m) == "co-located"


def test_rubric_group_readable_by_foreign_group_is_not_upgraded():
    # Group-readable by a group the process is NOT in: the rubric
    # cannot prove separated-user (its rule demands group bits off),
    # and must not claim co-located either — unknown, conservatively.
    m = _base_measurements(key_file_mode="0640",
                           key_file_group_readable=True,
                           key_file_gid=555)
    assert si.grade(m) == "unknown"


def test_rubric_remote_source_grades_remote():
    m = _base_measurements(key_source="remote", key_path=None,
                           key_file_owner_uid=None,
                           key_owner_is_process_user=None,
                           key_under_producer_roots=None)
    assert si.grade(m) == "remote"


def test_rubric_unmeasurable_is_unknown_never_good():
    m = _base_measurements(key_source="injected-object", key_path=None,
                           key_file_mode=None, key_file_owner_uid=None,
                           key_owner_is_process_user=None,
                           key_under_producer_roots=None)
    assert si.grade(m) == "unknown"


# ------------------------------------------------------------------
# Real measurement: the current environment, honestly graded

def test_measure_real_same_user_temp_key_grades_co_located(tmp_path):
    pytest.importorskip("cryptography")
    key_file = tmp_path / "signing-key-ed25519.pem"
    anchor.save_ed25519_key(anchor.generate_ed25519_key(), key_file)
    block = si.build_block("ed25519-private-key-file", "file", key_file)
    m = block["measurements"]
    assert m["key_file_mode"] == "0600"
    assert m["key_file_world_readable"] is False
    assert m["key_file_owner_uid"] == os.geteuid()
    assert m["key_owner_is_process_user"] is True
    assert m["signing_process"] == "same-process"
    # THE honesty pin: same user, same environment — lowest grade.
    assert block["grade"] == "co-located"


def test_measure_missing_key_file_records_unknowns(tmp_path):
    block = si.build_block("ed25519-private-key-file", "file",
                           tmp_path / "no-such-key.pem")
    m = block["measurements"]
    assert m["key_file_mode"] is None
    assert m["key_owner_is_process_user"] is None
    assert block["grade"] == "unknown"


# ------------------------------------------------------------------
# Anchor integration: the field is recorded and signed

def test_graded_hmac_anchor_records_block_and_verifies(tmp_path,
                                                       monkeypatch):
    monkeypatch.setenv(anchor.ENV_VAR, KEY)
    path = _store(tmp_path)
    anchors = tmp_path / "anchors.jsonl"
    entry = anchor.anchor_store(path, anchors, KEY, environment="test",
                                grade_signer_isolation=True)
    block = entry["signer_isolation"]
    assert block["grade"] == "co-located"  # env key: reachable by design
    assert block["measurements"]["key_source"] == "env"
    assert block["measurements"]["key_class"] == "hmac-shared-secret"
    assert anchor.verify_anchor_log(anchors, KEY).ok
    assert anchor.verify_against_anchors(path, anchors, KEY).ok


def test_graded_ed25519_anchor_records_block_and_verifies(tmp_path):
    pytest.importorskip("cryptography")
    key_file = tmp_path / "signing-key-ed25519.pem"
    priv = anchor.generate_ed25519_key()
    anchor.save_ed25519_key(priv, key_file)
    path = _store(tmp_path)
    anchors = tmp_path / "anchors.jsonl"
    entry = anchor.anchor_store(path, anchors, alg="ed25519",
                                ed25519_key=priv, environment="test",
                                grade_signer_isolation=True,
                                key_path=key_file)
    block = entry["signer_isolation"]
    assert block["grade"] == "co-located"  # same-user temp key
    assert block["measurements"]["key_file_mode"] == "0600"
    # Ed25519 anchors verify with NO secret anywhere.
    assert anchor.verify_anchor_log(anchors).ok
    assert anchor.verify_against_anchors(path, anchors).ok


def test_tampered_recorded_grade_fails_verification(tmp_path):
    # The field is inside the signed payload: upgrading your own
    # recorded grade after the fact breaks the anchor signature.
    path = _store(tmp_path)
    anchors = tmp_path / "anchors.jsonl"
    anchor.anchor_store(path, anchors, KEY, environment="test",
                        grade_signer_isolation=True)
    entries = anchor.load_anchor_entries(anchors)
    entries[0]["signer_isolation"]["grade"] = "remote"
    anchors.write_text(json.dumps(entries[0]) + "\n", encoding="utf-8")
    result = anchor.verify_anchor_log(anchors, KEY)
    assert not result.ok
    assert "signature mismatch" in result.detail


# ------------------------------------------------------------------
# Backward compatibility: old anchors/stores verify exactly as before

def test_ungraded_anchor_has_no_new_field(tmp_path):
    path = _store(tmp_path)
    anchors = tmp_path / "anchors.jsonl"
    entry = anchor.anchor_store(path, anchors, KEY, environment="test")
    assert "signer_isolation" not in entry
    assert anchor.verify_against_anchors(path, anchors, KEY).ok


def test_mixed_log_old_then_graded_verifies(tmp_path, monkeypatch):
    monkeypatch.setenv(anchor.ENV_VAR, KEY)
    path = _store(tmp_path)
    anchors = tmp_path / "anchors.jsonl"
    anchor.anchor_store(path, anchors, KEY, environment="test")
    store.append_events(path, [new_event(
        trace_id="trace-si", ts="2026-12-15T00:01:00Z", source="test",
        agent="test", type="e3", payload={"i": 3})])
    anchor.anchor_store(path, anchors, KEY, environment="test",
                        grade_signer_isolation=True)
    log = anchor.verify_anchor_log(anchors, KEY)
    assert log.ok and log.anchors_checked == 2
    entries = anchor.load_anchor_entries(anchors)
    assert "signer_isolation" not in entries[0]
    assert entries[1]["signer_isolation"]["grade"] == "co-located"
    assert anchor.verify_against_anchors(path, anchors, KEY).ok


# ------------------------------------------------------------------
# Verify surface

def test_cli_verify_surfaces_recorded_grade(tmp_path, monkeypatch,
                                            capsys):
    monkeypatch.setenv(anchor.ENV_VAR, KEY)
    monkeypatch.setenv("AGENTTRACE_HOME", str(tmp_path / "home"))
    path = _store(tmp_path)
    anchors = tmp_path / "anchors.jsonl"
    anchor.anchor_store(path, anchors, KEY, environment="test",
                        grade_signer_isolation=True)
    rc = cli_main(["verify", "--store", str(path),
                   "--anchors", str(anchors)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "Signer isolation (recorded measurement at anchor time)" in out
    assert "grade co-located" in out
    assert "not a failure of the record" in out


def test_cli_verify_surfaces_grade_from_reanchor_of_same_head(
        tmp_path, monkeypatch, capsys):
    # Regression (Roth proof): the head was first anchored ungraded,
    # then re-anchored with grading. Verify matches the FIRST exact
    # anchor, but must surface the grade the LATEST anchor for that
    # head recorded.
    monkeypatch.setenv(anchor.ENV_VAR, KEY)
    path = _store(tmp_path)
    anchors = tmp_path / "anchors.jsonl"
    anchor.anchor_store(path, anchors, KEY, environment="test")
    anchor.anchor_store(path, anchors, KEY, environment="test",
                        grade_signer_isolation=True)
    rc = cli_main(["verify", "--store", str(path),
                   "--anchors", str(anchors)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "grade co-located" in out


def test_cli_verify_silent_for_ungraded_anchor(tmp_path, monkeypatch,
                                               capsys):
    monkeypatch.setenv(anchor.ENV_VAR, KEY)
    path = _store(tmp_path)
    anchors = tmp_path / "anchors.jsonl"
    anchor.anchor_store(path, anchors, KEY, environment="test")
    rc = cli_main(["verify", "--store", str(path),
                   "--anchors", str(anchors)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "Signer isolation" not in out
