#!/usr/bin/env python3
"""Ecosystem smoke phase for the nightly drill.

Checks the nine ecosystem repos the drill does not exercise end to
end, one honest check each (see ci/ECOSYSTEM_SMOKE_SPEC.md):

  Python repos  -> fresh venv, install, run the repo's own pytest suite
  mcp-cloud-explorer      -> npm ci, npm run build, npm run smoke
  pulumi-serverless-stack -> npm ci, npm run typecheck (offline check;
                             a deploy needs AWS credentials)

Every outcome is recorded as data in the results JSON; this script
never raises on a repo failure. Exit code is 0 when every repo
passed, 1 otherwise -- ci/run_drill_ci.sh deliberately does not let
that abort the run before ci/make_status.py has recorded the result
into ci/last-drill.json (make_status owns the red/green decision).

Run:  python3 ci/ecosystem_smoke.py --portfolio-dir <dir> --out <json>
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

OWNER = "hsooligan95"
TIMEOUT_S = 300
TAIL_LINES = 15

PYTHON_REPOS = [
    "cred-broker",
    "context-vault",
    "mission-control",
    "rag-evaluation-harness",
    "agent-flightsim",
    "ato-in-a-box",
    "agentcore-port",
]

NODE_CHECKS = {
    "mcp-cloud-explorer": (
        "npm ci + build + the repo's own smoke script",
        [["npm", "ci", "--no-audit", "--no-fund"],
         ["npm", "run", "build"],
         ["npm", "run", "smoke"]],
    ),
    "pulumi-serverless-stack": (
        "npm ci + tsc --noEmit typecheck (offline check; deploy needs AWS)",
        [["npm", "ci", "--no-audit", "--no-fund"],
         ["npm", "run", "typecheck"]],
    ),
}


def run(cmd: list[str], cwd: Path, timeout: int = TIMEOUT_S,
        env_extra: dict | None = None) -> tuple[int, str]:
    env = None
    if env_extra:
        import os
        env = {**os.environ, **env_extra}
    try:
        proc = subprocess.run(
            cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,
            env=env,
        )
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or b"").decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        return 124, out + f"\nTIMEOUT after {timeout}s: {' '.join(cmd)}"
    except FileNotFoundError:
        return 127, f"command not found: {cmd[0]}"


def tail(text: str) -> str:
    lines = [ln for ln in text.strip().splitlines() if ln.strip()]
    return "\n".join(lines[-TAIL_LINES:])


def ensure_clone(portfolio: Path, repo: str) -> Path | None:
    dest = portfolio / repo
    if dest.is_dir():
        return dest
    code, out = run(
        ["git", "clone", "--depth", "1", "--branch", "main",
         f"https://github.com/{OWNER}/{repo}.git", str(dest)],
        cwd=portfolio,
    )
    if code != 0:
        print(f"[{repo}] clone FAILED\n{tail(out)}", flush=True)
        return None
    return dest


def check_python(portfolio: Path, repo: str) -> dict:
    started = time.monotonic()
    result = {"repo": repo, "kind": "python",
              "check": "venv + install + the repo's own pytest suite"}
    dest = ensure_clone(portfolio, repo)
    if dest is None:
        result.update(status="error", detail="git clone failed",
                      duration_s=round(time.monotonic() - started, 1))
        return result
    venv = dest / ".venv"
    if not (venv / "bin" / "python").exists():
        code, out = run([sys.executable, "-m", "venv", str(venv)], cwd=dest)
        if code != 0:
            result.update(status="error", detail=tail(out),
                          duration_s=round(time.monotonic() - started, 1))
            return result
    pip = str(venv / "bin" / "pip")
    py = str(venv / "bin" / "python")
    steps: list[list[str]] = [[pip, "install", "--quiet", "--upgrade", "pip"]]
    if (dest / "requirements.txt").exists():
        steps.append([pip, "install", "--quiet", "-r", "requirements.txt"])
    if (dest / "pyproject.toml").exists():
        steps.append([pip, "install", "--quiet", "-e", ".", "--no-deps"])
    steps.append([pip, "install", "--quiet", "pytest"])
    for cmd in steps:
        code, out = run(cmd, cwd=dest)
        if code != 0:
            result.update(status="error",
                          detail=f"install step failed: {' '.join(cmd[1:3])}\n{tail(out)}",
                          duration_s=round(time.monotonic() - started, 1))
            print(f"[{repo}] INSTALL ERROR", flush=True)
            return result
    # Several ecosystem repos import `agenttrace` (they are built to
    # live beside the agent-trace checkout); put the support checkout
    # on PYTHONPATH, the same way the drill itself wires siblings.
    code, out = run([py, "-m", "pytest", "-q", "--no-header",
                     "-p", "no:cacheprovider"], cwd=dest,
                    env_extra={"PYTHONPATH": str(portfolio / "agent-trace")})
    result.update(status="pass" if code == 0 else "fail",
                  detail=tail(out),
                  duration_s=round(time.monotonic() - started, 1))
    print(f"[{repo}] {result['status'].upper()} ({result['duration_s']}s)",
          flush=True)
    return result


def check_node(portfolio: Path, repo: str) -> dict:
    started = time.monotonic()
    label, commands = NODE_CHECKS[repo]
    result = {"repo": repo, "kind": "node", "check": label}
    dest = ensure_clone(portfolio, repo)
    if dest is None:
        result.update(status="error", detail="git clone failed",
                      duration_s=round(time.monotonic() - started, 1))
        return result
    for cmd in commands:
        code, out = run(cmd, cwd=dest)
        if code != 0:
            result.update(status="fail",
                          detail=f"step failed: {' '.join(cmd)}\n{tail(out)}",
                          duration_s=round(time.monotonic() - started, 1))
            print(f"[{repo}] FAIL at {' '.join(cmd)}", flush=True)
            return result
    result.update(status="pass", detail="all steps ok",
                  duration_s=round(time.monotonic() - started, 1))
    print(f"[{repo}] PASS ({result['duration_s']}s)", flush=True)
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--portfolio-dir", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--environment", default="local")
    args = parser.parse_args()

    portfolio = Path(args.portfolio_dir).resolve()
    portfolio.mkdir(parents=True, exist_ok=True)

    # Support checkouts (not smoke subjects): ecosystem repos import
    # `agenttrace`, and agentcore-port resolves factory-floor-agent as
    # a sibling checkout. In CI both already exist in the portfolio
    # dir (the workflow checks them out); locally they are cloned.
    for support in ("agent-trace", "factory-floor-agent"):
        ensure_clone(portfolio, support)

    results = [check_python(portfolio, r) for r in PYTHON_REPOS]
    results += [check_node(portfolio, r) for r in NODE_CHECKS]

    passed = sum(1 for r in results if r["status"] == "pass")
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "environment": args.environment,
        "repos": results,
        "passed": passed,
        "failed": len(results) - passed,
        "all_pass": passed == len(results),
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"ecosystem smoke: {passed}/{len(results)} passed -> {out_path}")
    return 0 if payload["all_pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
