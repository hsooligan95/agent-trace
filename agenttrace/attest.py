"""Attestations: statements ABOUT the record, recorded IN the record.

Three kinds, all ordinary chained events (so they inherit the chain,
the anchors, and the witness log — no new machinery):

- coverage_attestation: which expected sources reported in a window
  and which did not. Auditors ask "how do you know nothing is
  missing?" — a signed statement of what was NOT captured, generated
  from a declared expectation, is the honest answer a log can give.
- policy_snapshot / policy_change: the digest of the policy or
  tool-registry file in force, and retention / legal-hold settings —
  recorded as events, so "which rules governed this run?" has a
  chained answer, and changing the rules is itself on the record.
- approval_receipt: a named human's decision about one specific
  action, bound to the action's hash (sha256 of the canonical JSON of
  the action description — the producer computes it before dispatch).
  The receipt proves who approved exactly what; it cannot be quietly
  re-pointed at a different action.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import store as store_mod
from .schema import new_event


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _record(store_path, type_, payload, source="agenttrace"):
    event = new_event(trace_id="attest", ts=_now().isoformat(),
                      source=source, agent="agenttrace-cli",
                      type=type_, payload=payload)
    store_mod.append_events(store_path, [event])
    # Return the event AS STORED (with seq/hash): callers print the
    # seq, and a pre-store event has none.
    return store_mod.load_events(store_path)[-1]


def load_expectations(path) -> list[str]:
    text = Path(path).read_text(encoding="utf-8")
    try:
        doc = json.loads(text)
        if isinstance(doc, dict):
            return [str(s) for s in doc.get("sources", [])]
        return [str(s) for s in doc]
    except json.JSONDecodeError:
        return [ln.strip() for ln in text.splitlines()
                if ln.strip() and not ln.startswith("#")]


def coverage_report(store_path, expected: list[str],
                    window_hours: float = 24.0, now=None) -> dict:
    now = now or _now()
    since = now - timedelta(hours=window_hours)
    events = store_mod.load_events(store_path)
    present: dict[str, dict] = {}
    for e in events:
        src = e.get("source", "?")
        ts = e.get("ts", "")
        slot = present.setdefault(src, {"events": 0, "last_seen": ""})
        slot["last_seen"] = max(slot["last_seen"], ts)
        try:
            when = datetime.fromisoformat(ts)
        except ValueError:
            continue
        if when >= since:
            slot["events"] += 1
    missing = [s for s in expected
               if present.get(s, {}).get("events", 0) == 0]
    return {
        "window_hours": window_hours,
        "window_start": since.isoformat(),
        "window_end": now.isoformat(),
        "expected": list(expected),
        "present": {s: present[s] for s in expected if s in present},
        "unexpected_sources": sorted(set(present) - set(expected)),
        "missing": missing,
    }


def record_coverage(store_path, report: dict) -> dict:
    statement = (
        f"In the {report['window_hours']}h window ending "
        f"{report['window_end']}: {len(report['expected']) - len(report['missing'])} "
        f"of {len(report['expected'])} expected sources reported; "
        + (f"missing: {', '.join(report['missing'])}."
           if report["missing"] else "none missing."))
    return _record(store_path, "coverage_attestation",
                   {**report, "statement": statement})


def snapshot_policy(store_path, file_path, name: str = "") -> dict:
    data = Path(file_path).read_bytes()
    return _record(store_path, "policy_snapshot", {
        "name": name or Path(file_path).name,
        "file": str(file_path),
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
    })


def set_policy(store_path, retention_days=None, legal_hold=None) -> dict:
    payload = {"effective_from": _now().isoformat()}
    if retention_days is not None:
        payload["retention_days"] = retention_days
    if legal_hold is not None:
        payload["legal_hold"] = legal_hold
    return _record(store_path, "policy_change", payload)


def record_approval(store_path, action_hash: str, approver: str,
                    decision: str, note: str = "") -> dict:
    if decision not in ("approved", "denied"):
        raise ValueError("decision must be 'approved' or 'denied'")
    if len(action_hash) < 16:
        raise ValueError("action hash looks too short to bind a receipt to")
    return _record(store_path, "approval_receipt", {
        "action_hash": action_hash, "approver": approver,
        "decision": decision, "note": note,
    })
