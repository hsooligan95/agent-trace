#!/usr/bin/env python3
"""AgentTrace one-command installer.

Run it with any Python 3.10+:

    python3 install.py

What it does, in order:

  1. Checks the interpreter is Python 3.10 or newer.
  2. Creates a dedicated virtual environment (default: ./.venv next to
     this script; an existing one is reused and repaired, never
     deleted).
  3. Installs AgentTrace into that environment WITH the `signing`
     extra, so the one optional dependency (`cryptography`, for
     Ed25519 anchor signing/verification and crypto-shredded erasure)
     is present from the start. The core package itself needs nothing
     beyond the standard library; the dependency list lives in
     pyproject.toml and pip resolves it -- this script carries no
     list of its own that could drift out of date.
  4. Self-checks the result: the package and the dashboard import,
     `cryptography` imports (when signing is enabled), and a full
     demo run (record -> verify -> tamper caught -> sign) completes
     in a throwaway directory.

The install source is the directory containing this script when it
sits inside a checkout; run standalone (script downloaded on its
own), it installs from the public GitHub repository instead. Either
way the script is a plain file you can read before running -- there
is no pipe-to-shell step.

Options:
    --venv PATH     where the virtual environment lives
    --source SRC    local path or pip URL to install from, instead
                    of the auto-detected source
    --no-signing    skip the `signing` extra (core stays stdlib-only;
                    Ed25519 anchors and erasure will be unavailable)
    --dry-run       print the plan and exit without changing anything

Exit codes: 0 = installed and every self-check passed; 2 = the
environment cannot run AgentTrace (Python too old); 1 = an install
step or a self-check failed (the failing step is named).
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

GIT_URL = "https://github.com/hsooligan95/agent-trace"
MIN_PYTHON = (3, 10)


def detect_source(script_dir: Path) -> str:
    """Install target: this checkout when present, else GitHub."""
    if (script_dir / "pyproject.toml").is_file():
        return str(script_dir)
    return f"agenttrace-evidence @ git+{GIT_URL}"


def install_target(source: str, signing: bool) -> str:
    """The pip target string, with the signing extra when wanted."""
    if not signing:
        return source
    if source.startswith("agenttrace-evidence @"):
        return f"agenttrace-evidence[signing] @ {source.split('@ ', 1)[1]}"
    return f"{source}[signing]"


def venv_python(venv: Path) -> Path:
    if sys.platform == "win32":
        return venv / "Scripts" / "python.exe"
    return venv / "bin" / "python"


def venv_script(venv: Path, name: str) -> Path:
    if sys.platform == "win32":
        return venv / "Scripts" / f"{name}.exe"
    return venv / "bin" / name


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    print("+", " ".join(cmd), flush=True)
    return subprocess.run(cmd, **kw)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Install AgentTrace into a dedicated virtual "
                    "environment and self-check the result.")
    ap.add_argument("--venv", type=Path, default=None,
                    help="virtual environment path "
                         "(default: .venv next to this script)")
    ap.add_argument("--source", default=None,
                    help="local path or pip URL to install from")
    ap.add_argument("--no-signing", action="store_true",
                    help="skip the signing extra (cryptography)")
    ap.add_argument("--dry-run", action="store_true",
                    help="print the plan and exit")
    args = ap.parse_args(argv)

    script_dir = Path(__file__).resolve().parent
    venv = (args.venv or (script_dir / ".venv")).resolve()
    source = args.source or detect_source(script_dir)
    target = install_target(source, signing=not args.no_signing)
    vpy = venv_python(venv)

    print("AgentTrace installer")
    print(f"  python : {sys.version.split()[0]} ({sys.executable})")
    print(f"  venv   : {venv}")
    print(f"  source : {source}")
    print(f"  target : {target}")
    print(f"  signing: {'no' if args.no_signing else 'yes (cryptography extra)'}")

    if sys.version_info < MIN_PYTHON:
        print(f"FAIL: AgentTrace needs Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+; "
              f"this is {sys.version.split()[0]}. Install a newer Python "
              "and re-run.", file=sys.stderr)
        return 2
    if args.dry_run:
        print("dry-run: plan only, nothing changed.")
        return 0

    # 1-2. Virtual environment (create or reuse).
    if vpy.is_file():
        print(f"reusing existing environment at {venv}")
    else:
        r = run([sys.executable, "-m", "venv", str(venv)])
        if r.returncode != 0 or not vpy.is_file():
            print("FAIL: could not create the virtual environment "
                  f"at {venv}.", file=sys.stderr)
            return 1

    # 3. Install (pip resolves dependencies from pyproject.toml).
    r = run([str(vpy), "-m", "pip", "install", "--quiet", target])
    if r.returncode != 0:
        print("FAIL: pip install did not complete. If this machine is "
              "offline or behind a proxy, point pip at your mirror "
              "(PIP_INDEX_URL) and re-run -- the installer is safe to "
              "re-run.", file=sys.stderr)
        return 1

    # 4. Self-checks.
    checks: list[tuple[str, list[str], dict]] = [
        ("package + dashboard import",
         [str(vpy), "-c", "import agenttrace, dashboard"], {}),
        ("agenttrace --version",
         [str(venv_script(venv, "agenttrace")), "--version"], {}),
    ]
    if not args.no_signing:
        checks.insert(1, ("cryptography import (signing extra)",
                          [str(vpy), "-c", "import cryptography"], {}))
    for name, cmd, kw in checks:
        r = run(cmd, capture_output=True, text=True, **kw)
        if r.returncode != 0:
            print(f"FAIL: self-check '{name}' failed:\n"
                  f"{r.stdout}{r.stderr}", file=sys.stderr)
            return 1
        print(f"  ok: {name}")

    with tempfile.TemporaryDirectory(prefix="agenttrace-install-") as td:
        env_home = str(Path(td) / "home")
        demo_env = dict(os.environ)
        demo_env["AGENTTRACE_HOME"] = env_home
        demo_env["HOME"] = td
        r = run([str(venv_script(venv, "agenttrace")), "demo"],
                capture_output=True, text=True, timeout=300, env=demo_env)
        if r.returncode != 0:
            print(f"FAIL: self-check 'demo run' failed:\n"
                  f"{r.stdout}{r.stderr}", file=sys.stderr)
            return 1
    print("  ok: demo run (record -> verify -> tamper caught -> sign)")

    at = venv_script(venv, "agenttrace")
    print()
    print("Installed and verified. Everyday commands:")
    print(f"  {at} demo        # the 60-second tour")
    print(f"  {at} setup       # save your record's location + signing key")
    print(f"  {at} dashboard   # the visual view (read-only)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
