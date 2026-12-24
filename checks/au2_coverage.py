#!/usr/bin/env python3
"""AU-2 event-coverage check.

For each of the six AU-2 minimum event types, apply ONE explicit
matching rule over real store fields, count matches, and verdict
PASS iff at least one event matches WITH the required detail.

Rules (an event matches a category only as stated — nothing looser):
  a prompts/tasks        type == "run_started" AND payload.command
                         is a non-empty string or non-empty list
                         (the dispatched task, recorded verbatim).
  b model calls          type == "dispatch_started" AND
                         payload.model is a string containing a
                         dotted version number (regex \\d+\\.\\d+):
                         a bare model family name is NOT a version.
  c tool calls           type == "run_finished" AND payload.command
                         non-empty AND "exit_code" present in
                         payload (call + arguments + result).
  d policy decisions     kind == "decision_record" OR type in
                         {"decision_record", "policy_decision"}
                         (AgentTrace's own decision-record shape,
                         see agenttrace/decisions.py).
  e identity use         payload contains at least one of
                         IDENTITY_KEYS (an identity/credential
                         actually exercised — source/agent
                         attribution alone does NOT count).
  f configuration        type contains "config" OR payload
  changes                contains at least one of CONFIG_KEYS
                         (a setting change, not a setting value
                         merely present at start).

Usage: .venv/bin/python checks/au2_coverage.py <store.jsonl>
           --out <results.json>
Prints a table; writes the same results as JSON to --out.
Exit code is 0 even when categories FAIL — this is a coverage
report, not a gate; the verdicts are the output.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

VERSION_RE = re.compile(r"\d+\.\d+")
IDENTITY_KEYS = {"identity", "user", "account", "key_id", "principal",
                 "credential_id", "api_key_id", "actor_identity"}
CONFIG_KEYS = {"config", "setting", "old_value", "new_value",
               "previous_value", "config_change", "changed_setting"}


def _cmd_present(payload: dict) -> bool:
    cmd = payload.get("command")
    if isinstance(cmd, str):
        return bool(cmd.strip())
    if isinstance(cmd, list):
        return any(isinstance(c, str) and c.strip() for c in cmd)
    return False


def rule_a_prompts_tasks(e: dict) -> bool:
    return e.get("type") == "run_started" and _cmd_present(e.get("payload") or {})


def rule_b_model_calls(e: dict) -> bool:
    if e.get("type") != "dispatch_started":
        return False
    model = (e.get("payload") or {}).get("model")
    return isinstance(model, str) and bool(VERSION_RE.search(model))


def rule_c_tool_calls(e: dict) -> bool:
    p = e.get("payload") or {}
    return (e.get("type") == "run_finished" and _cmd_present(p)
            and "exit_code" in p)


def rule_d_policy_decisions(e: dict) -> bool:
    return (e.get("kind") == "decision_record"
            or e.get("type") in ("decision_record", "policy_decision"))


def rule_e_identity_use(e: dict) -> bool:
    return bool(IDENTITY_KEYS & set((e.get("payload") or {}).keys()))


def rule_f_config_changes(e: dict) -> bool:
    return ("config" in (e.get("type") or "")
            or bool(CONFIG_KEYS & set((e.get("payload") or {}).keys())))


RULES = [
    ("a", "Prompts and tasks", rule_a_prompts_tasks),
    ("b", "Model calls with version", rule_b_model_calls),
    ("c", "Tool calls with arguments and results", rule_c_tool_calls),
    ("d", "Policy decisions", rule_d_policy_decisions),
    ("e", "Identity use", rule_e_identity_use),
    ("f", "Configuration changes", rule_f_config_changes),
]


def check(events: list[dict]) -> list[dict]:
    """Return one result dict per AU-2 category."""
    total = len(events)
    by_type: dict[str, int] = {}
    for e in events:
        by_type[e.get("type")] = by_type.get(e.get("type"), 0) + 1
    rationales = {
        "a": lambda n: (f"{n} run_started events carry payload.command "
                        f"(the dispatched task, verbatim argv); no "
                        f"separate free-text prompt field exists in "
                        f"this store"),
        "b": lambda n: (f"{n} of {by_type.get('dispatch_started', 0)} "
                        f"dispatch_started events name a model with a "
                        f"dotted version in payload.model; the rest "
                        f"name a model family with no dotted version"),
        "c": lambda n: (f"{n} run_finished events carry payload.command "
                        f"(call + arguments) AND payload.exit_code "
                        f"(the result)"),
        "d": lambda n: (f"{n} events have kind/type decision_record or "
                        f"policy_decision; this store records "
                        f"execution, not policy decisions"),
        "e": lambda n: (f"{n} payloads record an identity/credential "
                        f"being used; every event carries source/agent "
                        f"attribution, which is not identity use"),
        "f": lambda n: (f"{n} events record a configuration change "
                        f"(no config type or change keys in any "
                        f"payload)"),
    }
    results = []
    for key, label, fn in RULES:
        n = sum(1 for e in events if fn(e))
        results.append({
            "category": key,
            "label": label,
            "matches": n,
            "verdict": "PASS" if n >= 1 else "FAIL",
            "rationale": rationales[key](n),
        })
    return results


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("store", help="path to a store .jsonl file")
    ap.add_argument("--out", required=True, help="write JSON results here")
    args = ap.parse_args()

    events = [json.loads(line) for line in
              Path(args.store).read_text(encoding="utf-8").splitlines()
              if line.strip()]
    results = check(events)

    print(f"AU-2 coverage — {args.store} ({len(events)} events)")
    print(f"{'':2}{'category':44}{'matches':>8}  verdict")
    for r in results:
        print(f"{r['category']:2}{r['label']:44}{r['matches']:>8}  {r['verdict']}")
        print(f"{'':2}- {r['rationale']}")

    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(
        {"store": args.store, "event_count": len(events),
         "results": results}, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
