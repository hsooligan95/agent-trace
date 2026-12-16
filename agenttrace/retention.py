"""Retention configurator: the one derivation of a record's
effective retention, plus the guarded way to change it.

Retention is data that already lives in the record — `attest.set_policy`
records it as an ordinary chained `policy_change` event. This module
is the layer around that data (spec: ci/RETENTION_SPEC.md):

- `effective_retention` folds every policy_change event into the
  current state. It is the SINGLE source of truth: `get_retention`
  (CLI) and the evidence bundle's RETENTION.md both consume it, so
  no two surfaces can disagree about the same record.
- `set_retention` records a new value through the existing attest
  mechanism and returns warnings — never blocks. Two warnings exist
  because two distinct mistakes are easy to make silently: setting
  a value below the EU AI Act Art. 19 six-month floor, and shrinking
  a value that a signed anchor already declared (the anchored
  declaration stays in the record either way; the new value must be
  a conscious, visible act, not a quiet edit).
"""

from __future__ import annotations

from pathlib import Path

from . import anchor as anchor_mod
from . import attest
from . import store as store_mod

# EU AI Act Art. 19: logs of high-risk systems are kept "at least
# six months". 180 days is the working constant for that floor (the
# evidence bundle's historical default declaration is 183).
EU_FLOOR_DAYS = 180


def _anchored_through(anchors_path) -> int:
    """Highest event_count any anchor entry covers (0 = none)."""
    if not anchors_path:
        return 0
    covered = 0
    for entry in anchor_mod.load_anchor_entries(anchors_path):
        if entry.get("kind") == "anchor":
            covered = max(covered, int(entry.get("event_count", 0)))
    return covered


def effective_retention(events: list[dict], anchors_path=None) -> dict:
    """Fold a record's policy_change events into the effective
    retention state. Per-field fold: a later event overrides only
    the fields it carries, so a legal-hold-only change never clears
    a previously set retention (attest.set_policy omits unset
    fields)."""
    days = None
    source_seq = None
    effective_from = None
    legal_hold = False
    legal_hold_seq = None
    for e in events:
        if e.get("type") != "policy_change":
            continue
        payload = e.get("payload") or {}
        if payload.get("retention_days") is not None:
            days = int(payload["retention_days"])
            source_seq = e.get("seq")
            effective_from = payload.get("effective_from") or e.get("ts")
        if payload.get("legal_hold") is not None:
            legal_hold = bool(payload["legal_hold"])
            legal_hold_seq = e.get("seq")
    anchored = None
    if anchors_path is not None and source_seq is not None:
        anchored = _anchored_through(anchors_path) >= source_seq
    return {
        "configured": days is not None,
        "retention_days": days,
        "source_seq": source_seq,
        "effective_from": effective_from,
        "legal_hold": legal_hold,
        "legal_hold_seq": legal_hold_seq,
        "anchored": anchored,
    }


def get_retention(store_path, anchors_path=None) -> dict:
    """The effective retention for a store on disk. A missing or
    empty store is an unconfigured record, not an error."""
    events = []
    path = Path(store_path)
    if path.exists() and path.read_text(encoding="utf-8").strip():
        events = store_mod.load_events(path)
    return effective_retention(events, anchors_path)


def floor_comparison(days: int) -> str:
    """One-line comparison of a configured value against the EU AI
    Act Art. 19 six-month floor — the wording RETENTION.md prints."""
    relation = "above" if days >= EU_FLOOR_DAYS else "below"
    return (f"configured {days} days — {relation} the EU AI Act "
            f"Art. 19 six-month floor")


def _warnings(events: list[dict], days: int, anchors_path) -> list[str]:
    warnings = []
    if days < EU_FLOOR_DAYS:
        warnings.append(
            f"retention of {days} days is below the EU AI Act "
            f"Art. 19 floor of ~6 months ({EU_FLOOR_DAYS} days) for "
            f"high-risk-system logs")
    if anchors_path is not None:
        covered = _anchored_through(anchors_path)
        for e in events:
            if e.get("type") != "policy_change":
                continue
            payload = e.get("payload") or {}
            prior = payload.get("retention_days")
            if (prior is not None and int(prior) > days
                    and e.get("seq") is not None
                    and e["seq"] <= covered):
                warnings.append(
                    f"retention of {days} days shrinks the anchored "
                    f"(signed) declaration at seq {e['seq']}, which "
                    f"set {int(prior)} days — that declaration stays "
                    f"on the record; the lower value is recorded as a "
                    f"new event, not an edit")
    return warnings


def set_retention(store_path, days, anchors_path=None) -> dict:
    """Record a new retention value via the existing attest policy
    mechanism. Returns the stored event, the warnings computed from
    the state BEFORE recording, and the effective state after.
    Warnings never block."""
    if isinstance(days, bool) or int(days) != days or int(days) <= 0:
        raise ValueError("retention days must be a positive integer")
    days = int(days)
    prior_events = []
    path = Path(store_path)
    if path.exists() and path.read_text(encoding="utf-8").strip():
        prior_events = store_mod.load_events(path)
    warnings = _warnings(prior_events, days, anchors_path)
    event = attest.set_policy(store_path, retention_days=days)
    return {
        "event": event,
        "warnings": warnings,
        "retention": get_retention(store_path, anchors_path),
    }
