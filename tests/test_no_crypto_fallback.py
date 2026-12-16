"""Base install (no `cryptography` package) must not traceback.

Bug 8 (PyPI readiness proof, RESULT.md §4b): on a base install,
`agenttrace setup` and a default `agenttrace anchor` died with a
raw ModuleNotFoundError because anchor.load_ed25519_key imported
cryptography BEFORE checking whether an Ed25519 key file exists —
the "auto: Ed25519 when its key exists, else HMAC" fallback never
got a chance.

These tests simulate the package's absence honestly: each runs a
child python with a meta_path blocker that makes every
`cryptography` import fail, the way a real base install behaves.
Semantics under test:

* no Ed25519 key file -> default anchor falls back to HMAC;
  setup continues HMAC-only and says so.
* explicit --alg ed25519 with no key -> the CLI's plain
  "no Ed25519 key found" error, exit 2.
* an Ed25519 key file EXISTS but the package is missing -> the
  plain-language "needs the signing extra" ValueError (exit 2 via
  the CLI), never a traceback and never a silent HMAC downgrade.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KEY = "test-signing-key-0123456789abcdef"

BLOCKER = r"""
import sys


class _BlockCryptography:
    def find_spec(self, name, path=None, target=None):
        if name == "cryptography" or name.startswith("cryptography."):
            raise ImportError("blocked by test: no cryptography here")
        return None


sys.meta_path.insert(0, _BlockCryptography())
for _mod in [m for m in list(sys.modules)
             if m == "cryptography" or m.startswith("cryptography.")]:
    del sys.modules[_mod]
"""

MAKE_STORE = r"""
from pathlib import Path
from agenttrace import store
from agenttrace.schema import new_event

store.append_events(Path(STORE), [
    new_event(trace_id="trace-nocrypto", ts="2026-12-15T00:00:00Z",
              source="test", agent="test", type="run_started",
              payload={"i": 0}),
    new_event(trace_id="trace-nocrypto", ts="2026-12-15T00:00:01Z",
              source="test", agent="test", type="run_finished",
              payload={"i": 1}),
])
"""


def _run_child(tmp_path, body, *, home=None):
    home = home or (tmp_path / "home")
    home.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    env["AGENTTRACE_HOME"] = str(home)
    env["AGENTTRACE_SIGNING_KEY"] = KEY
    code = (BLOCKER
            + f"STORE = {str(tmp_path / 'store.jsonl')!r}\n"
            + f"ANCHORS = {str(tmp_path / 'anchors.jsonl')!r}\n"
            + body)
    return subprocess.run([sys.executable, "-c", code],
                          capture_output=True, text=True, cwd=ROOT, env=env)


def test_default_anchor_falls_back_to_hmac_without_cryptography(tmp_path):
    proc = _run_child(tmp_path, MAKE_STORE + r"""
from agenttrace.cli import main

raise SystemExit(main(["anchor", "--store", STORE, "--anchors", ANCHORS]))
""")
    assert proc.returncode == 0, proc.stderr
    assert "Traceback" not in proc.stderr
    assert "(hmac)" in proc.stdout
    entries = [json.loads(line) for line in
               Path(tmp_path / "anchors.jsonl").read_text(
                   encoding="utf-8").splitlines() if line.strip()]
    assert len(entries) == 1
    assert entries[0].get("sig_alg") != "ed25519"
    assert entries[0]["version"] in (1, 2)


def test_load_ed25519_key_missing_file_is_none_without_cryptography(tmp_path):
    proc = _run_child(tmp_path, r"""
from pathlib import Path
from agenttrace import anchor

assert anchor.load_ed25519_key(Path("no-such-key.pem")) is None
print("load-ok")
""")
    assert proc.returncode == 0, proc.stderr
    assert "load-ok" in proc.stdout
    assert "Traceback" not in proc.stderr


def test_setup_continues_hmac_only_without_cryptography(tmp_path):
    proc = _run_child(tmp_path, r"""
from agenttrace.setup import run_setup

rc = run_setup(yes=True, store=STORE, anchors=ANCHORS,
               environment="test")
raise SystemExit(rc)
""")
    assert proc.returncode == 0, proc.stderr
    assert "Traceback" not in proc.stderr
    assert "public-key signing unavailable" in proc.stdout
    assert "shared-secret" in proc.stdout
    # Setup still saved its config and anchored the starter trace.
    assert (tmp_path / "home" / "config.json").exists()
    entries = [json.loads(line) for line in
               Path(tmp_path / "anchors.jsonl").read_text(
                   encoding="utf-8").splitlines() if line.strip()]
    assert entries and entries[0].get("sig_alg") != "ed25519"


def test_explicit_ed25519_without_key_is_clean_error(tmp_path):
    proc = _run_child(tmp_path, MAKE_STORE + r"""
from agenttrace.cli import main

raise SystemExit(main(["anchor", "--store", STORE, "--anchors", ANCHORS,
                       "--alg", "ed25519"]))
""")
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "no Ed25519 key found" in proc.stderr
    assert "Traceback" not in proc.stderr
    assert not (tmp_path / "anchors.jsonl").exists()


def test_existing_ed25519_key_without_cryptography_is_clean_error(tmp_path):
    home = tmp_path / "home"
    home.mkdir(parents=True)
    # A key file exists (contents never get parsed — the package
    # check fires first), so this is an explicitly-Ed25519 setup:
    # it must error plainly, never silently downgrade to HMAC.
    (home / "signing-key-ed25519.pem").write_bytes(b"not a real key\n")
    proc = _run_child(tmp_path, MAKE_STORE + r"""
from agenttrace.cli import main

raise SystemExit(main(["anchor", "--store", STORE, "--anchors", ANCHORS]))
""", home=home)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "needs the 'cryptography' package" in proc.stderr
    assert 'pip install "agenttrace[signing]"' in proc.stderr
    assert "Traceback" not in proc.stderr
    assert "ModuleNotFoundError" not in proc.stderr
    assert not (tmp_path / "anchors.jsonl").exists()
