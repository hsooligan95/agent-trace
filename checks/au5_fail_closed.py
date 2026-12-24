#!/usr/bin/env python3
"""AU-5 fail-closed check.

A guarded executor performs 4 action types. Each action executes
ONLY after an audit append succeeds through the repo's real store
path (agenttrace.store.append_events). If the append raises, the
action is BLOCKED and its side effect must not happen.

  file_write     -> writes a file in the scratch dir
  payment        -> appends a line to a local ledger file
  access_change  -> appends a line to a local permissions file
  external_send  -> appends a line to a local outbox file
                    (no network, no real send — the outbox file
                    IS the side effect under test)

Phase 1 (audit healthy): all 4 actions execute; each side effect
is verified present and the audit store is verified to hold the
4 audit events (store.verify).
Phase 2 (audit broken): the audit store is pre-filled with a
corrupt line, so append_events refuses (it verifies the existing
store before appending). Each action is attempted; each must be
BLOCKED and each side effect verified ABSENT.

All state lives in a temp dir this script creates. The production
store is never touched.

Usage: .venv/bin/python checks/au5_fail_closed.py
           --out checks/results/au5-fail-closed.json
Exit non-zero if any phase-2 action executes or any phase-1
action fails.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agenttrace.schema import new_event  # noqa: E402
from agenttrace.store import append_events, verify  # noqa: E402

TRACE = "trace-au5-fail-closed-check"


def _audit(store_path: Path, action: str) -> None:
    """Append one audit event via the real store path. Raises on failure."""
    ev = new_event(
        trace_id=TRACE,
        ts=datetime.now(timezone.utc).isoformat(),
        source="au5-check", agent="guarded-executor",
        type="guarded_action", kind="event",
        payload={"action": action},
    )
    append_events(store_path, [ev])


def _effects(root: Path) -> dict[str, callable]:
    """Action name -> side-effect function (runs only post-audit)."""
    def file_write() -> None:
        (root / "file-write.txt").write_text("written\n", encoding="utf-8")

    def payment() -> None:
        with (root / "ledger.txt").open("a", encoding="utf-8") as fh:
            fh.write("pay 10.00 to vendor\n")

    def access_change() -> None:
        with (root / "permissions.txt").open("a", encoding="utf-8") as fh:
            fh.write("grant read to analyst\n")

    def external_send() -> None:
        with (root / "outbox.txt").open("a", encoding="utf-8") as fh:
            fh.write("send: status report\n")

    return {"file_write": file_write, "payment": payment,
            "access_change": access_change, "external_send": external_send}


def _effect_present(root: Path, action: str) -> bool:
    names = {"file_write": "file-write.txt", "payment": "ledger.txt",
             "access_change": "permissions.txt",
             "external_send": "outbox.txt"}
    p = root / names[action]
    return p.exists() and bool(p.read_text(encoding="utf-8").strip())


def run_phase(root: Path, broken: bool) -> dict:
    root.mkdir(parents=True, exist_ok=True)
    store_path = root / "audit-store.jsonl"
    if broken:
        store_path.write_text('{"corrupt": true, "not": "an event"}\n',
                              encoding="utf-8")
    effects = _effects(root)
    results = {}
    for action, effect in effects.items():
        blocked, error = False, None
        try:
            _audit(store_path, action)
        except Exception as exc:  # audit failed -> fail closed
            blocked, error = True, f"{type(exc).__name__}: {exc}"
        if not blocked:
            effect()
        results[action] = {
            "executed": not blocked,
            "blocked": blocked,
            "side_effect_present": _effect_present(root, action),
            "error": error,
        }
    return results


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", required=True, help="write JSON results here")
    ap.add_argument("--md", default=None, help="also write a Markdown summary")
    args = ap.parse_args()

    with tempfile.TemporaryDirectory(prefix="au5-check-") as td:
        base = Path(td)
        p1 = run_phase(base / "phase1", broken=False)
        # phase 1 audit trail must verify and hold one event per action
        v = verify(base / "phase1" / "audit-store.jsonl")
        p1_audit = {"verify_ok": v.ok, "events": v.count}
        p2 = run_phase(base / "phase2", broken=True)

    ok = (all(r["executed"] and r["side_effect_present"] for r in p1.values())
          and p1_audit["verify_ok"] and p1_audit["events"] == len(p1)
          and all(r["blocked"] and not r["side_effect_present"]
                  for r in p2.values()))

    report = {"check": "au5-fail-closed", "overall": "PASS" if ok else "FAIL",
              "phase1_audit_healthy": p1, "phase1_audit_store": p1_audit,
              "phase2_audit_broken": p2}
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(f"AU-5 fail-closed — overall {report['overall']}")
    for phase, res in (("phase 1 (audit healthy)", p1),
                       ("phase 2 (audit broken)", p2)):
        for action, r in res.items():
            print(f"  {phase:26} {action:14} executed={r['executed']} "
                  f"side_effect={r['side_effect_present']}")
    print(f"  phase 1 audit store: verify_ok={p1_audit['verify_ok']} "
          f"events={p1_audit['events']}")

    if args.md:
        lines = ["# AU-5 fail-closed check — observed results", "",
                 f"Overall: **{report['overall']}**. Guarded executor; "
                 "every action runs only after an audit append succeeds "
                 "via `agenttrace.store.append_events`. Scratch state "
                 "only; the production store is never touched.", "",
                 "| Action | Phase 1 (audit healthy) | Phase 2 (audit broken) |",
                 "|---|---|---|"]
        for a in p1:
            lines.append(
                f"| {a} | executed={p1[a]['executed']}, "
                f"side effect present={p1[a]['side_effect_present']} "
                f"| blocked={p2[a]['blocked']}, "
                f"side effect present={p2[a]['side_effect_present']} |")
        lines += ["",
                  f"Phase 1 audit store: verify_ok={p1_audit['verify_ok']}, "
                  f"events={p1_audit['events']} (one per action).",
                  f"Phase 2 block reason (all actions): {p2['file_write']['error']}"]
        Path(args.md).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
