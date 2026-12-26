"""Signer authentication for `verify --require-key-id` (item 17,
Roth rec #7, 2026-12-24).

Anchor signatures verify against the public key carried inside the
record, so a record re-signed wholesale with a NEW key used to pass
"Chain OK / Anchor OK" (the Roth forgery demo). Pinning the expected
key_id out-of-band is what authenticates the signer: a different
signer fails with exit 4 (signer mismatch) — distinct from chain
corruption (1), usage errors (2), and completeness gaps (3).
"""

from pathlib import Path

import pytest

from agenttrace import anchor, store
from agenttrace.cli import main as cli_main
from agenttrace.schema import new_event


def _store(tmp_path: Path) -> Path:
    path = tmp_path / "store.jsonl"
    store.append_events(path, [
        new_event(trace_id="trace-rk", ts=f"2026-12-25T00:00:0{i}Z",
                  source="rk", agent="rk", type="run_started",
                  payload={"i": i}) for i in range(3)])
    return path


@pytest.fixture()
def trusted_key():
    return anchor.generate_ed25519_key()


def test_genuine_record_passes_with_required_key(tmp_path, trusted_key,
                                                 capsys):
    path = _store(tmp_path)
    anchors = tmp_path / "anchors.jsonl"
    anchor.anchor_store(path, anchors, alg="ed25519",
                        ed25519_key=trusted_key, environment="test")
    kid = anchor.ed25519_key_id(trusted_key)
    rc = cli_main(["verify", "--store", str(path), "--anchors",
                   str(anchors), "--require-key-id", kid])
    assert rc == 0
    assert "Signer OK" in capsys.readouterr().out


def test_resigned_forgery_fails_signer_mismatch(tmp_path, trusted_key,
                                                capsys):
    # The Roth acceptance test: same store, anchors re-signed with a
    # DIFFERENT key. Without --require-key-id it passes (consistency
    # only); with the trusted key pinned it must FAIL as a mismatch.
    path = _store(tmp_path)
    anchors = tmp_path / "anchors.jsonl"
    forger_key = anchor.generate_ed25519_key()
    anchor.anchor_store(path, anchors, alg="ed25519",
                        ed25519_key=forger_key, environment="test")
    assert cli_main(["verify", "--store", str(path), "--anchors",
                     str(anchors)]) == 0
    capsys.readouterr()
    kid = anchor.ed25519_key_id(trusted_key)
    rc = cli_main(["verify", "--store", str(path), "--anchors",
                   str(anchors), "--require-key-id", kid])
    assert rc == 4
    out = capsys.readouterr().out
    assert "Signer FAILED" in out and "signer mismatch" in out


def test_key_rotation_old_anchors_do_not_fail(tmp_path, trusted_key):
    # Anchor logs span rotations: an early anchor under a retired key
    # must not fail a record whose HEAD anchor is the required signer.
    path = _store(tmp_path)
    anchors = tmp_path / "anchors.jsonl"
    old_key = anchor.generate_ed25519_key()
    anchor.anchor_store(path, anchors, alg="ed25519",
                        ed25519_key=old_key, environment="test")
    store.append_events(path, [
        new_event(trace_id="trace-rk", ts="2026-12-25T00:01:00Z",
                  source="rk", agent="rk", type="run_finished",
                  payload={})])
    anchor.anchor_store(path, anchors, alg="ed25519",
                        ed25519_key=trusted_key, environment="test")
    kid = anchor.ed25519_key_id(trusted_key)
    assert cli_main(["verify", "--store", str(path), "--anchors",
                     str(anchors), "--require-key-id", kid]) == 0
    # And the retired key no longer authenticates the head.
    old_kid = anchor.ed25519_key_id(old_key)
    assert cli_main(["verify", "--store", str(path), "--anchors",
                     str(anchors), "--require-key-id", old_kid]) == 4


def test_require_key_id_without_anchors_is_usage_error(tmp_path):
    path = _store(tmp_path)
    assert cli_main(["verify", "--store", str(path),
                     "--require-key-id", "deadbeef"]) == 2
