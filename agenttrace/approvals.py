"""Hash-bound human-approval evidence (backlog 59).

Gap-scan wish #4: the OpenTelemetry GenAI conventions have NO
approval attribute at all, and a bare ``approved: true`` flag proves
nothing about WHAT was approved. Here an approval is bound to the
exact action that was presented to the approver:

- A GATED ACTION is an event whose payload carries
  ``approval_required: true`` and an ``action`` object -- the exact
  action payload as presented for approval.
- A ``human_approval`` event's payload carries ``approver``,
  ``action_hash`` (SHA-256 over the canonical JSON of the action
  object), ``decision`` (``approved`` / ``rejected``), and
  ``action_type`` (the gated event's type, for readability).

Assessment re-derives the hash from the stored gated event: if the
action payload was altered after approval, its hash no longer matches
any approval and the run is flagged. An approval in a DIFFERENT trace
never binds. Assessment is reported alongside capture completeness
(completeness.completeness_for_store) and by `agenttrace verify`.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone

from . import store as store_mod
from .schema import new_event

TYPE_APPROVAL = "human_approval"
DECISIONS = frozenset({"approved", "rejected"})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def action_hash(action: dict) -> str:
    """SHA-256 over the canonical JSON of an action payload."""
    return hashlib.sha256(store_mod.canonical(action).encode()).hexdigest()


def is_gated(event: dict) -> bool:
    payload = event.get("payload") or {}
    return payload.get("approval_required") is True \
        and isinstance(payload.get("action"), dict)


def approval_event(*, trace_id: str, source: str, approver: str,
                   action: dict, decision: str,
                   action_type: str = "", agent: str | None = None,
                   ts: str | None = None) -> dict:
    """Build a pre-store human_approval event bound to ``action``."""
    if decision not in DECISIONS:
        raise ValueError(f"decision must be one of {sorted(DECISIONS)}")
    if not approver:
        raise ValueError("an approval needs an approver identity")
    payload = {"approver": approver, "action_hash": action_hash(action),
               "decision": decision}
    if action_type:
        payload["action_type"] = action_type
    return new_event(trace_id=trace_id, ts=ts or _now(), source=source,
                     agent=agent or source, type=TYPE_APPROVAL,
                     payload=payload)


def record_approval(store_path, **kwargs) -> dict:
    """Append a human_approval event; returns it as stored."""
    store_mod.append_events(store_path, [approval_event(**kwargs)])
    return store_mod.load_events(store_path)[-1]


def assess_approvals(events: list[dict]) -> dict:
    """Flag gated actions with no matching bound approval.

    Returns {"gated": int, "approved": int, "problems": [str]}.
    A problem names the gated event's seq and trace: no approval at
    all, only a rejection, or -- when the stored action's hash matches
    no approval -- an action that differs from what was approved.
    """
    approvals = [e for e in events if e.get("type") == TYPE_APPROVAL]
    problems: list[str] = []
    gated = approved = 0
    for event in events:
        if not is_gated(event):
            continue
        gated += 1
        digest = action_hash(event["payload"]["action"])
        bound = [a for a in approvals
                 if a["trace_id"] == event["trace_id"]
                 and (a.get("payload") or {}).get("action_hash") == digest]
        ok = [a for a in bound
              if (a.get("payload") or {}).get("decision") == "approved"]
        if ok:
            approved += 1
        elif bound:
            problems.append(
                f"gated action at seq {event['seq']} (trace "
                f"{event['trace_id']!r}) was rejected by "
                f"{bound[0]['payload'].get('approver')!r} and has no "
                f"approval")
        else:
            problems.append(
                f"gated action at seq {event['seq']} (trace "
                f"{event['trace_id']!r}) has no approval bound to its "
                f"exact action payload (hash {digest[:16]}...) -- it "
                f"was never approved, or the action changed after "
                f"approval")
    return {"gated": gated, "approved": approved, "problems": problems}


def render_lines(report: dict) -> list[str]:
    """Verify-report lines; empty when the record has no gated actions."""
    if not report["gated"]:
        return []
    if not report["problems"]:
        return [f"Approvals: OK -- {report['approved']} gated action(s), "
                f"each bound by hash to a recorded human approval."]
    lines = [f"Approvals: PROBLEMS -- {len(report['problems'])} of "
             f"{report['gated']} gated action(s) lack a bound approval:"]
    lines += [f"  {p}" for p in report["problems"]]
    return lines
