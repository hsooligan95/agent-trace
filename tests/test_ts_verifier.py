"""TypeScript/Python verifier agreement: the clean-room TypeScript
verifier in implementations/ts-verifier/ was written from
docs/FORMAT.md and the conformance kit alone (2026-12-17) — it must
pass all 18 conformance vectors, including the seven negatives with
their pinned check, seq, and failure detail. Where Node is
available the kit run executes; where it is not, the run skips
rather than claiming a pass it did not run. The scaffold itself is
still checked so it cannot silently rot. Mirrors the pattern of
tests/test_rust_verifier.py.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
IMPL = ROOT / "implementations" / "ts-verifier"

node = shutil.which("node")
needs_node = pytest.mark.skipif(
    node is None,
    reason="node not installed on this machine: the TypeScript "
           "conformance run cannot execute here (it is verified on "
           "machines with Node — see implementations/ts-verifier/"
           "README.md)")


def test_ts_verifier_scaffold_present():
    for name in ("verifier.ts", "run-vectors.ts", "README.md",
                 "SPEC-ERRATA.md"):
        assert (IMPL / name).exists(), name
    text = (IMPL / "verifier.ts").read_text(encoding="utf-8")
    # The chain contract's load-bearing pieces are in the source.
    for token in ("createHash", "createHmac", "createPublicKey",
                  "GENESIS", "canonical"):
        assert token in text


@needs_node
def test_ts_verifier_passes_conformance_kit():
    run = subprocess.run(
        [node, str(IMPL / "run-vectors.ts")],
        capture_output=True, text=True, timeout=300, cwd=ROOT)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "18/18 PASS" in run.stdout
