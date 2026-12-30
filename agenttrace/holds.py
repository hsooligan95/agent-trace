"""Legal holds: a named, chained freeze on erasure (backlog 58).

No vendor in the 2026-12-29 competitor gap scan ships a named legal
hold for agent traces; regulated buyers hand-roll one. A hold here is
two ordinary chained event types, so the hold itself is part of the
tamper-evident record:

- ``legal_hold_placed`` -- payload: ``matter`` (the matter reference),
  ``by`` (who placed it), and an optional scope: ``trace_id``,
  ``seq_from``, ``seq_to`` (absent fields = widest scope; all absent =
  the whole store).
- ``legal_hold_lifted`` -- payload: ``hold_seq`` (the seq of the
  placed event it lifts), ``by``, optional ``reason``.

Erasure (erasure.erase_subject) refuses when an ACTIVE hold covers any
event in the requested erasure, and the refusal names the hold. A hold
that has been lifted no longer blocks. Holds never alter or remove
events; they only gate erasure.
"""

from __future__ import annotations

from datetime import datetime, timezone

from . import store as store_mod
from .schema import new_event

TYPE_PLACED = "legal_hold_placed"
TYPE_LIFTED = "legal_hold_lifted"
HOLD_TYPES = frozenset({TYPE_PLACED, TYPE_LIFTED})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def place_hold(store_path, *, matter: str, by: str, trace_id: str = "legal",
               scope_trace_id: str | None = None,
               seq_from: int | None = None, seq_to: int | None = None,
               source: str = "agenttrace") -> dict:
    """Append a legal_hold_placed event; returns it as stored."""
    if not matter or not by:
        raise ValueError("a legal hold needs a matter reference and a placer")
    payload: dict = {"matter": matter, "by": by}
    if scope_trace_id is not None:
        payload["trace_id"] = scope_trace_id
    if seq_from is not None:
        payload["seq_from"] = seq_from
    if seq_to is not None:
        payload["seq_to"] = seq_to
    event = new_event(trace_id=trace_id, ts=_now(), source=source,
                      agent="agenttrace-cli", type=TYPE_PLACED,
                      payload=payload)
    store_mod.append_events(store_path, [event])
    return store_mod.load_events(store_path)[-1]


def lift_hold(store_path, *, hold_seq: int, by: str,
              reason: str | None = None, trace_id: str = "legal",
              source: str = "agenttrace") -> dict:
    """Append a legal_hold_lifted event for an ACTIVE hold."""
    if not by:
        raise ValueError("lifting a legal hold needs who lifted it")
    events = store_mod.load_events(store_path)
    active = {h["seq"]: h for h in active_holds(events)}
    if hold_seq not in active:
        raise ValueError(
            f"no active legal hold at seq {hold_seq} to lift")
    payload: dict = {"hold_seq": hold_seq, "by": by}
    if reason is not None:
        payload["reason"] = reason
    event = new_event(trace_id=trace_id, ts=_now(), source=source,
                      agent="agenttrace-cli", type=TYPE_LIFTED,
                      payload=payload)
    store_mod.append_events(store_path, [event])
    return store_mod.load_events(store_path)[-1]


def active_holds(events: list[dict]) -> list[dict]:
    """Placed events not lifted by any later legal_hold_lifted event."""
    lifted = {e["payload"].get("hold_seq") for e in events
              if e.get("type") == TYPE_LIFTED}
    return [e for e in events
            if e.get("type") == TYPE_PLACED and e["seq"] not in lifted]


def covers(hold_event: dict, event: dict) -> bool:
    """Does this hold's scope cover ``event``?"""
    scope = hold_event["payload"]
    if "trace_id" in scope and event.get("trace_id") != scope["trace_id"]:
        return False
    if "seq_from" in scope and event["seq"] < scope["seq_from"]:
        return False
    if "seq_to" in scope and event["seq"] > scope["seq_to"]:
        return False
    return True


def holds_covering(events: list[dict], targets: list[dict]) -> list[dict]:
    """Active holds covering at least one of ``targets``."""
    return [h for h in active_holds(events)
            if any(covers(h, t) for t in targets)]
