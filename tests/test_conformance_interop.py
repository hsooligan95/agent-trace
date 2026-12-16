"""Interop conformance kit tests (Cycle 6): the shipped vectors in
conformance/interop/ — golden artifacts are the producers' own
published Tracekit bundles and governance-suite receipts, copied
byte-for-byte — must produce exactly the pinned verdicts under
this build's verify-bundle / verify-receipt code: golden vectors
verify, published and derived negatives fail with the pinned
verdict and failure detail, unsupported features are UNSUPPORTED.
Also proves the runner FAILS when a pinned expectation is
corrupted, so a kit that silently passes everything cannot ship.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from agenttrace import conformance as conformance_mod
from agenttrace.cli import main as cli_main

KIT = Path(__file__).resolve().parent.parent / "conformance"
INTEROP = KIT / "interop"

# Tracekit's own published digest for its golden closed bundle
# (tests/golden/v2/expected.json in the Tracekit repo).
CLOSED_SHA256 = ("fb9c9169bc24a82e81a5e7526b3ffd7ec5453454f0330100"
                 "fd123971bea6b790")


@pytest.fixture(scope="module")
def kit_result():
    return conformance_mod.run_interop_kit(INTEROP)


def _manifest():
    return json.loads((INTEROP / "vectors.json")
                      .read_text(encoding="utf-8"))


def test_kit_vector_counts_by_verifier_and_kind():
    vectors = _manifest()["vectors"]
    assert len(vectors) == 26
    bundle = [v for v in vectors if v["verifier"] == "verify-bundle"]
    receipt = [v for v in vectors if v["verifier"] == "verify-receipt"]
    assert len(bundle) == 15 and len(receipt) == 11
    assert sum(1 for v in bundle if v["id"].startswith("golden-")) == 2
    assert sum(1 for v in bundle if v["id"].startswith("negative-")) == 13
    assert sum(1 for v in receipt if v["id"].startswith("golden-")) == 4
    assert sum(1 for v in receipt if v["id"].startswith("negative-")) == 7


def test_golden_artifacts_match_pinned_digests():
    """The kit's copies are the producers' published artifacts:
    every digest pinned in vectors.json recomputes, and the closed
    bundle matches Tracekit's own published digest."""
    digests = _manifest()["source"]["artifact_sha256"]
    assert digests, "no digests pinned"
    for rel, want in digests.items():
        got = hashlib.sha256((INTEROP / rel).read_bytes()).hexdigest()
        assert got == want, rel
    assert hashlib.sha256(
        (INTEROP / "bundles" / "closed.tkb").read_bytes()
    ).hexdigest() == CLOSED_SHA256


def test_all_shipped_vectors_pass(kit_result):
    failures = [(r.id, r.detail) for r in kit_result.results if not r.ok]
    assert failures == []
    assert kit_result.ok


def test_negative_vectors_fail_as_pinned(kit_result):
    by_id = {r.id: r for r in kit_result.results}
    for vid in ("negative-bundle-record-edited",
                "negative-bundle-pinned-log-key-mismatch",
                "negative-bundle-truncated",
                "negative-bundle-unsupported-v1",
                "negative-receipt-tampered-signature",
                "negative-receipt-broken-chain-link",
                "negative-receipt-unpinned-key",
                "negative-receipt-truncated"):
        # The checker's PASS for a negative vector means the real
        # verifier refused the artifact with the pinned verdict
        # and failure detail.
        assert by_id[vid].ok, (vid, by_id[vid].detail)


def test_cli_interop_exit_zero(capsys):
    assert cli_main(["conformance", "--interop",
                     "--kit", str(KIT)]) == 0
    out = capsys.readouterr().out
    assert "26/26 vectors pass" in out


def test_plain_conformance_mentions_interop_kit(capsys):
    assert cli_main(["conformance", "--kit", str(KIT)]) == 0
    out = capsys.readouterr().out
    assert "conformance --interop" in out


def test_runner_fails_on_corrupted_expectation(tmp_path):
    """Unseen-tamper discipline, expectation side: corrupting one
    pinned expectation in a copy of the kit (a golden bundle's
    verdict flipped to TAMPERED, a negative's failed check renamed)
    must turn those vectors FAIL — the runner compares the real
    verifiers' output against the pins, it does not rubber-stamp
    the manifest."""
    kit = tmp_path / "interop"
    shutil.copytree(INTEROP, kit)
    manifest_path = kit / "vectors.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for v in manifest["vectors"]:
        if v["id"] == "golden-bundle-closed":
            v["expect"]["verdict"] = "TAMPERED"
        if v["id"] == "negative-receipt-tampered-signature":
            v["expect"]["failed_check"] = "chain_link"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    result = conformance_mod.run_interop_kit(kit)
    by_id = {r.id: r for r in result.results}
    assert not result.ok
    assert not by_id["golden-bundle-closed"].ok
    assert not by_id["negative-receipt-tampered-signature"].ok
    # Untouched vectors still pass: the failure is the corruption,
    # not the runner.
    assert by_id["golden-receipt-acta-chain"].ok
    assert by_id["negative-bundle-record-edited"].ok


def test_runner_fails_on_unseen_artifact_tamper(tmp_path):
    """Unseen-tamper discipline, artifact side: a fresh tamper the
    shipped kit never saw (one more byte cut from the truncated
    receipt's golden source is not it — flip a payload field in a
    copy of a golden receipt) must turn its golden vector FAIL."""
    kit = tmp_path / "interop"
    shutil.copytree(INTEROP, kit)
    target = kit / "receipts" / "aps-vec3.json"
    doc = json.loads(target.read_text(encoding="utf-8"))
    doc["payload"]["decision"] = "deny"
    target.write_text(json.dumps(doc), encoding="utf-8")
    result = conformance_mod.run_interop_kit(kit)
    by_id = {r.id: r for r in result.results}
    assert not result.ok
    assert not by_id["golden-receipt-aps-vec3"].ok
