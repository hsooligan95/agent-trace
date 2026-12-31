"""install.py — the one-command installer.

Only the plan-level behaviour is pinned here (a real install is
exercised by the install matrix, not the unit suite): --dry-run must
print the full plan and change nothing, and the pip target must
carry the signing extra unless --no-signing is given.
"""

import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INSTALL = ROOT / "install.py"


def _load():
    spec = importlib.util.spec_from_file_location("install_script", INSTALL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_install_target_carries_signing_extra_for_local_source():
    mod = _load()
    assert mod.install_target("/some/checkout", signing=True) == \
        "/some/checkout[signing]"
    assert mod.install_target("/some/checkout", signing=False) == \
        "/some/checkout"


def test_install_target_carries_signing_extra_for_github_source():
    mod = _load()
    target = mod.install_target(mod.detect_source(Path("/nonexistent")),
                                signing=True)
    assert target.startswith("agenttrace-evidence[signing] @ git+https://")


def test_detect_source_prefers_local_checkout():
    mod = _load()
    assert mod.detect_source(ROOT) == str(ROOT)


def test_dry_run_prints_plan_and_exits_zero(tmp_path):
    r = subprocess.run(
        [sys.executable, str(INSTALL), "--dry-run",
         "--venv", str(tmp_path / "v")],
        capture_output=True, text=True, timeout=60)
    assert r.returncode == 0
    assert "[signing]" in r.stdout
    assert "dry-run: plan only, nothing changed." in r.stdout
    assert not (tmp_path / "v").exists()
