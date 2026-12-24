"""Tracekit .tkb verification: driven by Tracekit's OWN published
golden / conformance artifacts, copied byte-for-byte into
tests/fixtures/tkb/ from github.com/Cygnux-Labs/Tracekit (MIT):

  closed.tkb / open.tkb / run-set.tkb / trust-v2.json
      <- tests/golden/v2/   (closed.tkb sha256 fb9c9169...790 and
         open.tkb sha256 9f428387...218 match the hashes pinned in
         Tracekit's tests/golden/v2/expected.json)
  record-edited, record-bad-signature, checkpoint-body-edited,
  proofs-inclusion-altered, manifest-wrong-hash,
  witness-unpinned-only, record-deleted, key-used-after-retire,
  manifest-newer-verifier / trust-negative.json
      <- tests/golden/negative/
  v1-demo-run.tkb <- tests/golden/v1/demo-run.tkb

The mutated-copy test builds a TAMPER fixture from the golden
bundle locally (one record byte flipped, manifest repaired); it is
a negative fixture only, never an interop claim.
"""

import hashlib
import io
import json
import zipfile
from pathlib import Path

import pytest

from agenttrace import store as store_mod
from agenttrace import tkb
from agenttrace.cli import main

FIX = Path(__file__).parent / "fixtures" / "tkb"
V2_TRUST = FIX / "trust-v2.json"
NEG_TRUST = FIX / "trust-negative.json"

CLOSED_SHA256 = ("fb9c9169bc24a82e81a5e7526b3ffd7ec5453454f0330100"
                 "fd123971bea6b790")


def verify(name, trust=V2_TRUST):
    return tkb.verify_bundle(FIX / name, trust)


def test_fixture_is_tracekits_published_golden_bundle():
    data = (FIX / "closed.tkb").read_bytes()
    assert hashlib.sha256(data).hexdigest() == CLOSED_SHA256


def test_golden_closed_bundle_verifies():
    v = verify("closed.tkb")
    assert v.verdict == "VERIFIED"
    assert v.records == 5 and v.runs == 1 and v.tree_size == 18
    assert v.origin == "tracekit.example.org/log/golden"
    assert v.isolation == "same-user"  # reported, not hidden
    assert not v.open_run
    assert all(ok for _, ok, _ in v.checks)


def test_golden_open_bundle_verifies_as_open():
    v = verify("open.tkb")
    assert v.verdict == "VERIFIED"
    assert v.open_run


@pytest.mark.parametrize("name,verdict,needle", [
    ("record-edited.tkb", "TAMPERED", "seq 5"),
    ("record-bad-signature.tkb", "TAMPERED", "seq 3"),
    ("record-deleted.tkb", "TAMPERED", "seq 7"),
    ("checkpoint-body-edited.tkb", "FAILED", "checkpoint"),
    ("proofs-inclusion-altered.tkb", "FAILED", "inclusion"),
    ("manifest-wrong-hash.tkb", "FAILED", "manifest"),
    ("witness-unpinned-only.tkb", "FAILED", "witness quorum"),
    ("key-used-after-retire.tkb", "FAILED", "seq 10"),
])
def test_conformance_negatives(name, verdict, needle):
    v = verify(name, NEG_TRUST)
    assert v.verdict == verdict
    assert v.verdict != "VERIFIED"
    failing = [name for name, ok, _ in v.checks if not ok]
    assert needle in v.detail or needle in v.headline() \
        or needle in failing


def test_unpinned_log_key_never_verifies():
    # The v2 golden bundle under a trust file pinning a DIFFERENT
    # log key: every internal signature is genuine, and it must
    # still not verify — bundle keys are never self-trusted.
    v = verify("closed.tkb", NEG_TRUST)
    assert v.verdict == "FAILED"
    assert "pinned log key" in v.detail


def test_no_trust_config_is_a_usage_error(tmp_path):
    with pytest.raises(ValueError):
        tkb.verify_bundle(FIX / "closed.tkb", tmp_path / "nope.json")
    assert main(["verify-bundle", str(FIX / "closed.tkb"),
                 "--trust", str(tmp_path / "nope.json")]) == 2


@pytest.mark.parametrize("name", [
    "v1-demo-run.tkb", "manifest-newer-verifier.tkb", "run-set.tkb",
])
def test_unsupported_features_are_unsupported_not_failed(name):
    trust = NEG_TRUST if name != "run-set.tkb" else V2_TRUST
    v = verify(name, trust)
    assert v.verdict == "UNSUPPORTED"


def _rezip(bundle: Path, replace: dict, out: Path):
    """Copy a bundle, replacing entries and repairing the manifest
    hashes for the replaced ones (so the tamper is IN the records,
    not in the manifest)."""
    zin = zipfile.ZipFile(bundle)
    manifest = json.loads(zin.read("manifest.json"))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zout:
        for name in zin.namelist():
            data = replace.get(name, zin.read(name))
            if name in manifest.get("files", {}):
                manifest["files"][name] = hashlib.sha256(data).hexdigest()
            if name == "manifest.json":
                continue
            zout.writestr(name, data)
        zout.writestr("manifest.json", json.dumps(manifest, indent=1))
    out.write_bytes(buf.getvalue())
    return out


def test_mutated_record_byte_is_tampered_at_that_record(tmp_path):
    zin = zipfile.ZipFile(FIX / "closed.tkb")
    run_name = next(n for n in zin.namelist() if n.startswith("runs/"))
    run_data = zin.read(run_name).replace(b'"golden"', b'"xolden"', 1)
    assert run_data != zin.read(run_name)
    bad = _rezip(FIX / "closed.tkb", {run_name: run_data},
                 tmp_path / "mutated.tkb")
    v = tkb.verify_bundle(bad, V2_TRUST)
    assert v.verdict == "TAMPERED"
    assert v.tampered_seq == 1


def test_swapped_checkpoint_fails_the_checkpoint_check(tmp_path):
    zin = zipfile.ZipFile(FIX / "closed.tkb")
    note_name = next(n for n in zin.namelist()
                     if n.startswith("checkpoints/"))
    note = zin.read(note_name).replace(b"QWFmiZfo", b"RWFmiZfo", 1)
    assert note != zin.read(note_name)
    bad = _rezip(FIX / "closed.tkb", {note_name: note},
                 tmp_path / "swapped-note.tkb")
    v = tkb.verify_bundle(bad, V2_TRUST)
    assert v.verdict == "FAILED"
    assert "checkpoint" in v.detail or \
        any(name == "checkpoint" and not ok
            for name, ok, _ in v.checks)


def _trust_with(tmp_path, **overrides):
    trust = json.loads(V2_TRUST.read_text())
    trust.update(overrides)
    target = tmp_path / "trust.json"
    target.write_text(json.dumps(trust))
    return target


def test_negative_witnesses_required_is_a_trust_input_error(tmp_path):
    # O01 (fuzz round 2, decided 2026-12-23): a negative threshold
    # would be trivially satisfied by zero cosignatures, silently
    # disabling the witness quorum — it is a trust-config input
    # error, never a satisfied quorum.
    target = _trust_with(tmp_path, witnesses_required=-1)
    with pytest.raises(ValueError, match="negative"):
        tkb.verify_bundle(FIX / "closed.tkb", target)


def test_negative_witnesses_required_cli_exits_2(tmp_path):
    target = _trust_with(tmp_path, witnesses_required=-1)
    assert main(["verify-bundle", str(FIX / "closed.tkb"),
                 "--trust", str(target)]) == 2


def test_cli_exit_codes(tmp_path):
    assert main(["verify-bundle", str(FIX / "closed.tkb"),
                 "--trust", str(V2_TRUST)]) == 0
    assert main(["verify-bundle", str(FIX / "record-edited.tkb"),
                 "--trust", str(NEG_TRUST)]) == 1
    assert main(["verify-bundle", str(FIX / "run-set.tkb"),
                 "--trust", str(V2_TRUST)]) == 3


def test_verdict_can_be_recorded_as_attestation(tmp_path):
    store = tmp_path / "store.jsonl"
    v = verify("closed.tkb")
    ev = tkb.record_bundle_verdict(store, v, "closed.tkb")
    assert ev["type"] == "tkb_verdict"
    assert ev["payload"]["verdict"] == "VERIFIED"
    assert ev["payload"]["bundle"] == "closed.tkb"
    assert ev["payload"]["bundle_sha256"] == CLOSED_SHA256
    assert store_mod.verify(store).ok
    # the bundle's own records never enter the store
    assert len(store_mod.load_events(store)) == 1
