#!/usr/bin/env python3
"""Read-only dashboard server for the AgentTrace store.

Stdlib only. Serves one static page and a read-only JSON API whose
entire payload is built from the store file through the same query
layer the CLI uses (agenttrace.query) plus the store's own verifier
(agenttrace.store) and replay engine (agenttrace.replay). The
incident endpoints (/api/incidents, /api/incident?seq=N) are derived
the same way: incidents from the query layer, per-step hash
consistency recomputed from the chain, state before/after from
TraceReplay. The slice-1 tier endpoints (/api/overview, /api/agent,
/api/agent-events, /api/walk) are the same pattern -- query-layer
derivations over the store, nothing else. Slice 2 adds the
generalized replay (/api/replay: a step-through over any scope of a
trace, per-step state from TraceReplay, anomaly classes from the
query layer) and trace compare (/api/compare: TraceReplay's
diff_traces over two traces of the store). The server holds no state
of its own and rejects every non-GET request with 405: there is no
approve / pause / kill / config-write surface here, by design.

Slice 3 amends one clause of the original invariant -- deliberately,
and documented here rather than slipped in: the server originally
"opened no producer artifact." The config VIEW (/api/agent-config)
now reads producer config files, under all of these constraints:
only the exact files on the CONFIG_ARTIFACTS allowlist below, only
under the fleet root named by the AGENTTRACE_FLEET_ROOT environment
variable (a directory of sibling producer checkouts, e.g. the
Platform-in-a-Box fleet/ layout), read-only, GET-only, with
secret-shaped values redacted before anything is served. When the
fleet root is unset or a file is absent, the endpoint says so
plainly; it never fabricates a config. Proposing a change is a
client-side patch download generated in the browser -- the server
never receives, stores, or applies it.

Slice 5 adds the two Datadog/Splunk-shaped views the gap scan found
missing: a trace waterfall (/api/waterfall -- one trace as a Gantt,
bars placed by stored timestamps or, where timestamps cannot carry
an axis, in sequence order with the substitution stated, never
silently) and a session-context review queue (/api/review +
/api/review-item -- pending approvals and incidents, each opening
onto its whole trace with TraceReplay state before/after). Review
is display only, like everything here: it shows the context a
decision needs; it cannot take the decision. The 405 rejection
below is the enforcement, and the view says so on its face.

Usage:
    python -m dashboard.server --store drill/output/<trace>/store.jsonl
    python -m dashboard.server --store /path/to/any-store.jsonl --port 8765
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import time
from collections import Counter
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agenttrace import anchor as anchor_mod  # noqa: E402
from agenttrace import approvals as approvals_mod  # noqa: E402
from agenttrace import completeness as completeness_mod  # noqa: E402
from agenttrace import costing as costing_mod  # noqa: E402
from agenttrace import query as query_mod  # noqa: E402
from agenttrace import replay as replay_mod  # noqa: E402
from agenttrace import seams as seams_mod  # noqa: E402
from agenttrace import store as store_mod  # noqa: E402
from agenttrace import witness as witness_mod  # noqa: E402
from agenttrace.schema import validate_event  # noqa: E402

HERE = Path(__file__).resolve().parent
STREAM_CAP = 150
TREE_CAP_PER_BRANCH = 400


def load_store_events(path: Path) -> list[dict]:
    """Load stored events, tolerating one incomplete trailing line.

    The dashboard tails a store that a live run is appending to; a
    final line caught mid-write is dropped for this read and picked up
    complete on the next poll. Any other malformed line raises --
    loudly, like everywhere else in AgentTrace.
    """
    if not path.exists():
        return []
    lines = [l for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    events = []
    for i, line in enumerate(lines):
        try:
            events.append(validate_event(json.loads(line), stored=True))
        except json.JSONDecodeError:
            if i == len(lines) - 1:
                break
            raise
    return events


def chain_status(path: Path) -> dict:
    if not path.exists():
        # A wrong path is a configuration error, not a healthy empty
        # record: the two must never read the same on a
        # verify-adjacent surface.
        return {"status": "missing", "count": 0, "broken_seq": None,
                "detail": "store not found"}
    if not path.read_text(encoding="utf-8").strip():
        return {"status": "empty", "count": 0, "broken_seq": None, "detail": "store is empty"}
    try:
        result = store_mod.verify(path)
    except Exception as exc:  # mid-append read or schema error: report, don't crash
        return {"status": "error", "count": 0, "broken_seq": None, "detail": str(exc)}
    if result.ok:
        return {"status": "ok", "count": result.count, "broken_seq": None,
                "detail": "every hash verified"}
    return {"status": "broken", "count": result.count,
            "broken_seq": result.broken_seq, "detail": result.detail}


def anchor_status(store_path: Path, anchors_path: Path | None) -> dict | None:
    """Signed-anchor status for the header pill, or None when the
    server was not given an anchor log. With the signing key in the
    environment the head match is fully verified; without it the
    latest recorded anchor is shown, labelled unverified — the
    dashboard never claims a signature it did not check."""
    if anchors_path is None:
        return None
    if not anchors_path.exists():
        return {"status": "none", "entries": 0,
                "detail": "anchor log not found"}
    try:
        entries = [e for e in anchor_mod.load_anchor_entries(anchors_path)
                   if e.get("kind") == "anchor"]
    except Exception as exc:  # unreadable log: report, don't crash
        return {"status": "error", "entries": 0, "detail": str(exc)}
    if not entries:
        return {"status": "none", "entries": 0,
                "detail": "no anchors recorded yet"}
    latest = entries[-1]
    info = {"entries": len(entries),
            "anchored_events": latest.get("event_count"),
            "anchored_at": latest.get("anchored_at"),
            "environment": latest.get("environment"),
            "version": latest.get("version", 1)}
    try:
        key = anchor_mod.key_from_env()
    except ValueError:
        key = None  # Ed25519 anchors verify with no secret at all
    try:
        required = anchor_mod.required_signers_from_env()
    except ValueError as exc:
        return {**info, "status": "error", "detail": str(exc)}
    try:
        result = anchor_mod.verify_against_anchors(store_path, anchors_path, key,
                                                   require_key=required)
    except ValueError as exc:
        # A missing optional dependency (the `cryptography` package,
        # needed only to check Ed25519 anchor signatures) must degrade
        # the anchor pill to UNVERIFIABLE, never take down the whole
        # read-only state payload (backlog 67).
        if "cryptography" in str(exc):
            return {**info, "status": "unverifiable",
                    "detail": "anchors cannot be verified on this machine: "
                              "the 'cryptography' package is missing — "
                              "install it with: pip install cryptography "
                              "(the record itself is unaffected)"}
        return {**info, "status": "error", "detail": str(exc)}
    except Exception as exc:  # unreadable inputs: report, don't crash
        return {**info, "status": "error", "detail": str(exc)}
    if result.ok:
        status = "verified"
    elif result.state == "needs_key":
        return {**info, "status": "recorded",
                "detail": "latest anchor recorded; signature not checked "
                          "(HMAC anchor, no signing key available)"}
    elif result.state == "extension":
        status = "extended"
    else:
        status = "failed"
    detail = result.detail
    if result.signers:
        detail += f". Signer {anchor_mod.signer_status(result, required)}"
    return {**info, "status": status, "detail": detail}


def sealed_costs(events: list[dict]) -> dict:
    """Sealed per-customer cost totals for the dashboard.

    Absence is explicit: with no cost_seal event, ``present`` is
    False, ``verified`` is None (nothing was claimed, so nothing is
    marked failed), and ``verification`` says so. When a seal is
    present, the totals shown are the seal's own committed totals
    (strings, exactly as sealed -- money never re-derived into a
    float here), the per-customer event counts are recomputed from
    the sealed prefix via costing.customer_totals, and
    ``verified`` / ``verification`` come straight from
    costing.verify_seal: a seal that no longer re-derives surfaces
    as verified False with verify_seal's drift message, never as
    silently fine.
    """
    seals = [e for e in events if e.get("type") == "cost_seal"]
    if not seals:
        return {"present": False, "customers": [], "seal_seq": None,
                "sealed_through_seq": None, "cost_events": 0,
                "verified": None,
                "verification": "no cost seal in this record"}
    seal = max(seals, key=lambda e: e.get("seq", 0))
    payload = seal.get("payload", {})
    through = payload.get("sealed_through_seq")
    try:
        verified, verification = costing_mod.verify_seal(events)
    except Exception as exc:  # malformed seal/cost data: report, don't crash
        verified, verification = False, f"seal verification error: {exc}"
    try:
        recomputed = costing_mod.customer_totals(events, upto_seq=through)
    except Exception:
        recomputed = {}
    customers = [{
        "customer": customer,
        "total_usd": total_usd,
        "events": recomputed.get(customer, {}).get("events", 0),
    } for customer, total_usd in sorted(
        payload.get("totals", {}).items())]
    return {"present": True, "customers": customers,
            "seal_seq": seal.get("seq"),
            "sealed_through_seq": through,
            "cost_events": payload.get("cost_events", 0),
            "verified": verified,
            "verification": verification}


def build_state(path: Path, anchors_path: Path | None = None) -> dict:
    """The full dashboard payload, from the store alone."""
    events = load_store_events(path)
    chain = chain_status(path)
    traces = sorted({e["trace_id"] for e in events})
    active_trace = events[-1]["trace_id"] if events else None
    tree = []
    if active_trace:
        tree = query_mod.trace_tree(events, active_trace)
        for branch in tree:
            branch["truncated"] = len(branch["events"]) > TREE_CAP_PER_BRANCH
            branch["events"] = branch["events"][-TREE_CAP_PER_BRANCH:]
    stream = [{
        "seq": e["seq"], "ts": e["ts"], "source": e["source"],
        "agent": e["agent"], "type": e["type"], "kind": e["kind"],
        "summary": query_mod.summarize_event(e),
    } for e in events[-STREAM_CAP:]][::-1]
    return {
        "store": path.name,
        "server_time": time.time(),
        "events": len(events),
        "chain": chain,
        "anchors": anchor_status(path, anchors_path),
        "traces": traces,
        "active_trace": active_trace,
        "fleet": query_mod.fleet_status(events, now=time.time()),
        "pending_approvals": query_mod.pending_approvals(events),
        "cost": query_mod.cost_summary(events),
        "sealed_costs": sealed_costs(events),
        "tree": tree,
        "stream": stream,
        # Hybrid page view-models (fleet graph + beat ribbon + cards):
        # same query layer, same store, nothing server-side.
        "nodes": query_mod.graph_nodes(events, active_trace, now=time.time())
                 if active_trace else [],
        "beats": query_mod.drill_progress(events, active_trace)
                 if active_trace else {"beats": [], "complete": False},
        "decisions": query_mod.decision_records(events, active_trace)
                     if active_trace else [],
        "incidents": query_mod.incidents(events, active_trace)
                     if active_trace else [],
        "cost_steps": query_mod.cost_breakdown(events),
    }


def build_events_after(path: Path, after_seq: int) -> dict:
    """Incremental poll payload: events newer than after_seq + chain."""
    events = load_store_events(path)
    fresh = query_mod.query_events(events)
    fresh = [e for e in fresh if e["seq"] > after_seq]
    return {
        "events": [{
            "seq": e["seq"], "ts": e["ts"], "source": e["source"],
            "agent": e["agent"], "type": e["type"], "kind": e["kind"],
            "summary": query_mod.summarize_event(e),
        } for e in fresh],
        "count": len(events),
        "chain": chain_status(path),
    }


def chain_flags(events: list[dict]) -> dict[int, bool]:
    """Per-seq hash-consistency flags, recomputed from genesis.

    An event is flagged True only if its seq position, prev_hash
    linkage, and recomputed hash all check out *and* every earlier
    event did too: past the first break, nothing is trusted. This is
    an internal-consistency check on the store copy being served --
    it proves the record was not altered relative to itself, not who
    wrote it.
    """
    flags: dict[int, bool] = {}
    prev = store_mod.GENESIS
    ok = True
    for pos, e in enumerate(events, start=1):
        if ok:
            body = {k: v for k, v in e.items() if k != "hash"}
            ok = (e.get("seq") == pos and e.get("prev_hash") == prev
                  and store_mod.event_hash(body) == e.get("hash"))
        flags[e["seq"]] = ok
        prev = e.get("hash")
    return flags


def _short(value, limit: int = 300) -> str:
    try:
        text = json.dumps(value, sort_keys=True, default=str)
    except (TypeError, ValueError):
        text = str(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def payload_diff(prev: dict | None, cur: dict) -> list[dict] | None:
    """Field-level diff of two payloads: added / removed / changed
    keys with before/after values. None for the first step of a
    window (nothing before it to diff against)."""
    if prev is None:
        return None
    out = []
    for key in sorted(set(prev) | set(cur)):
        if key not in prev:
            out.append({"key": key, "change": "added",
                        "before": None, "after": _short(cur[key])})
        elif key not in cur:
            out.append({"key": key, "change": "removed",
                        "before": _short(prev[key]), "after": None})
        elif prev[key] != cur[key]:
            out.append({"key": key, "change": "changed",
                        "before": _short(prev[key]),
                        "after": _short(cur[key])})
    return out


def _compact_state(state: dict) -> dict:
    """The incident view's state summary: counts, decisions so far,
    cost so far, per-source counts -- from TraceReplay's state_at."""
    return {
        "events": state["events"],
        "last_seq": state["last_seq"],
        "cost_usd": state["cost"]["total_usd"],
        "decisions": [{"seq": d["seq"],
                       "decision_point": d["decision_point"],
                       "choice": d["choice"]} for d in state["decisions"]],
        "sources": state["sources"],
    }


def build_incidents(path: Path) -> dict:
    """Incident list for the store's active trace."""
    events = load_store_events(path)
    active_trace = events[-1]["trace_id"] if events else None
    return {
        "trace_id": active_trace,
        "incidents": query_mod.incidents(events, active_trace)
                     if active_trace else [],
    }


def build_incident_detail(path: Path, anchor_seq: int,
                          trace_id: str | None = None) -> dict | None:
    """One incident, in full: the anchor record, its causal window as
    a step-through (payload + diff vs the previous step + per-event
    hash consistency per step), and the TraceReplay state immediately
    before and after the anchor event. None if no incident in the
    trace is anchored at anchor_seq."""
    events = load_store_events(path)
    if not events:
        return None
    trace_id = trace_id or events[-1]["trace_id"]
    incident = next((i for i in query_mod.incidents(events, trace_id)
                     if i["seq"] == anchor_seq), None)
    if incident is None:
        return None
    lo, hi = incident["window"]["from_seq"], incident["window"]["to_seq"]
    window = [e for e in query_mod.query_events(events, trace_id=trace_id)
              if lo <= e["seq"] <= hi]
    flags = chain_flags(events)
    steps = []
    prev_payload = None
    for e in window:
        steps.append({
            "seq": e["seq"], "ts": e["ts"], "source": e["source"],
            "agent": e["agent"], "type": e["type"], "kind": e["kind"],
            "summary": query_mod.summarize_event(e),
            "payload": e["payload"],
            "diff": payload_diff(prev_payload, e["payload"]),
            "verified": flags.get(e["seq"], False),
            "is_anchor": e["seq"] == anchor_seq,
        })
        prev_payload = e["payload"]
    anchor = next(e for e in window if e["seq"] == anchor_seq)
    return {
        "incident": incident,
        "trace_id": trace_id,
        "anchor": {
            "seq": anchor["seq"], "ts": anchor["ts"],
            "source": anchor["source"], "agent": anchor["agent"],
            "type": anchor["type"], "kind": anchor["kind"],
            "payload": anchor["payload"],
        },
        "steps": steps,
        "first_unverified_seq": next(
            (s["seq"] for s in steps if not s["verified"]), None),
        "state_before": _compact_state(replay_mod.state_at(
            events, trace_id, upto_seq=anchor_seq - 1)),
        "state_after": _compact_state(replay_mod.state_at(
            events, trace_id, upto_seq=anchor_seq)),
    }


def build_overview(path: Path, anchors_path: Path | None = None) -> dict:
    """Tier 1 (admin overview) payload: needs-attention incidents
    across all traces, chain consistency + head, system tiles with
    visible components, the fleet table, the decision feed. Derived
    from the store alone, like everything here."""
    events = load_store_events(path)
    head = events[-1] if events else None
    return {
        "store": path.name,
        "server_time": time.time(),
        "chain": chain_status(path),
        "anchors": anchor_status(path, anchors_path),
        "head": {"seq": head["seq"], "hash": head["hash"]} if head else None,
        "sealed_costs": sealed_costs(events),
        "incidents": query_mod.all_incidents(events),
        **query_mod.overview(events, now=time.time()),
    }


def build_agent(path: Path, source: str,
                anchors_path: Path | None = None) -> dict | None:
    """Tier 2 (per-agent-type) payload, or None for an unknown source."""
    events = load_store_events(path)
    summary = query_mod.source_summary(events, source, now=time.time())
    if summary is None:
        return None
    summary["chain"] = chain_status(path)
    summary["anchors"] = anchor_status(path, anchors_path)
    return summary


# ---------------------------------------------------------------------
# Config view (slice 3): the ONE documented exception to this
# server's original "opens no producer artifact" invariant -- see the
# module docstring. Producer config files are read only when they are
# on this allowlist, only under the AGENTTRACE_FLEET_ROOT directory,
# and secret-shaped values are redacted before anything is served.
# ---------------------------------------------------------------------

CONFIG_ARTIFACTS: dict[str, list[str]] = {
    "agent-gate": ["agent-gate/policy.json"],
    "agent-canary": ["agent-canary/baselines/*.baseline.json"],
}

# A config key is secret-shaped when its name carries one of these
# markers. Redaction is by this allowlist-of-key-shapes: the key is
# shown, the value never is.
_SECRET_KEY_MARKERS = (
    "token", "secret", "password", "passwd", "credential",
    "api_key", "apikey", "api-key", "private_key", "access_key",
    "secret_key",
)


def _is_secret_key(key: str) -> bool:
    lowered = key.lower()
    return any(marker in lowered for marker in _SECRET_KEY_MARKERS)


def redact_config(value, path: str = "$",
                  redacted: list[str] | None = None):
    """Copy a parsed config with secret-shaped values masked.

    Returns (masked_copy, redacted_paths). A secret-shaped key's
    value becomes "set (redacted)" when one is set, "NOT SET" when
    it is empty/null -- the dashboard shows that a credential exists,
    never what it is. Non-secret structure passes through unchanged.
    """
    if redacted is None:
        redacted = []
    if isinstance(value, dict):
        out = {}
        for key, val in value.items():
            child = f"{path}.{key}"
            if _is_secret_key(key):
                redacted.append(child)
                out[key] = "set (redacted)" if val not in (None, "") \
                    else "NOT SET"
            else:
                out[key] = redact_config(val, child, redacted)[0]
        return out, redacted
    if isinstance(value, list):
        return [redact_config(v, f"{path}[{i}]", redacted)[0]
                for i, v in enumerate(value)], redacted
    return value, redacted


def build_agent_config(source: str, fleet_root: str | None) -> dict:
    """Tier 2 config view for one agent type: its effective config
    from the allowlisted artifact(s) in the fleet checkout.

    Honest absence: when the fleet root is unset, the type has no
    allowlisted artifact, or the file is not there, ``available`` is
    False and ``reason`` says exactly which -- never a fabricated or
    partial config presented as real.
    """
    base = {"source": source, "documents": []}
    patterns = CONFIG_ARTIFACTS.get(source)
    if not patterns:
        return {**base, "available": False,
                "reason": "no config artifacts are allowlisted for "
                          "this agent type"}
    if not fleet_root:
        return {**base, "available": False,
                "reason": "config not available in this deployment — "
                          "AGENTTRACE_FLEET_ROOT is not set on the "
                          "dashboard server"}
    root = Path(fleet_root).resolve()
    documents = []
    for pattern in patterns:
        for file_path in sorted(root.glob(pattern)):
            resolved = file_path.resolve()
            if root not in resolved.parents:
                continue  # allowlist globs stay inside the fleet root
            raw = resolved.read_bytes()
            rel = str(resolved.relative_to(root))
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError) as exc:
                documents.append({
                    "name": resolved.name, "rel_path": rel,
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "error": f"config file is not valid JSON: {exc}",
                    "config": None, "redacted_paths": [], "text": None,
                })
                continue
            masked, redacted_paths = redact_config(parsed)
            documents.append({
                "name": resolved.name, "rel_path": rel,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "config": masked,
                "redacted_paths": redacted_paths,
                # The patch base for propose-only: the redacted
                # rendering, never the raw file -- raw secret values
                # are not sent to the browser at all.
                "text": json.dumps(masked, indent=2) + "\n",
            })
    if not documents:
        return {**base, "available": False,
                "reason": "config not available in this deployment — "
                          "no allowlisted config file found under "
                          "the fleet root"}
    return {**base, "available": True, "reason": None,
            "documents": documents}


def build_agent_events(path: Path, source: str, *, kind: str | None = None,
                       type: str | None = None, trace_id: str | None = None,
                       instance: str | None = None,
                       decisions_only: bool = False,
                       limit: int = 150) -> dict:
    """Tier 2 faceted event stream for one source: newest first,
    capped, with the matched total so the cap is never silent."""
    events = load_store_events(path)
    mine = query_mod.query_events(events, source=source, kind=kind,
                                  type=type, trace_id=trace_id,
                                  instance=instance)
    if decisions_only:
        mine = [e for e in mine if e["kind"] == "decision_record"]
    total = len(mine)
    rows = [{
        "seq": e["seq"], "ts": e["ts"], "trace_id": e["trace_id"],
        "agent": e["agent"], "instance": query_mod.event_instance(e),
        "type": e["type"], "kind": e["kind"],
        "summary": query_mod.summarize_event(e),
    } for e in mine[-limit:]][::-1]
    return {"source": source, "total": total, "shown": len(rows),
            "events": rows}


# Event types that close out a producer's run -- the walk's anchor
# when present, else the run's last event.
_WALK_TERMINAL_TYPES = ("run_finished", "compare_verdict", "chaos_report",
                        "outcome", "run_end")


def build_walk(path: Path, source: str,
               trace_id: str | None = None) -> dict | None:
    """A step-through over one run of one source in one trace -- the
    incident view's machinery, scoped to a run (slice 1's reuse;
    slice 2 generalizes replay). Same shape as build_incident_detail:
    steps with payload + diff + per-step hash consistency, and the
    TraceReplay state before/after the anchor. None when the source
    has no events in the trace."""
    events = load_store_events(path)
    if not events:
        return None
    trace_id = trace_id or events[-1]["trace_id"]
    mine = query_mod.query_events(events, trace_id=trace_id, source=source)
    if not mine:
        return None
    anchor = next((e for e in reversed(mine)
                   if e["type"] in _WALK_TERMINAL_TYPES), mine[-1])
    flags = chain_flags(events)
    steps = []
    prev_payload = None
    for e in mine:
        steps.append({
            "seq": e["seq"], "ts": e["ts"], "source": e["source"],
            "agent": e["agent"], "type": e["type"], "kind": e["kind"],
            "summary": query_mod.summarize_event(e),
            "payload": e["payload"],
            "diff": payload_diff(prev_payload, e["payload"]),
            "verified": flags.get(e["seq"], False),
            "is_anchor": e["seq"] == anchor["seq"],
        })
        prev_payload = e["payload"]
    tallies = query_mod.decision_tallies(mine)
    b = tallies["buckets"]
    why = [{"seq": mine[0]["seq"], "text":
            f"{source} in {trace_id}: {len(mine)} events, "
            f"#{mine[0]['seq']}–#{mine[-1]['seq']}."}]
    if tallies["total"] or b["rollback"]:
        why.append({"seq": anchor["seq"], "text":
                    f"Decisions in this run: {tallies['total']} computed "
                    f"record(s) — allow {b['allow']} · block {b['block']} · "
                    f"rollback {b['rollback']} · other {b['other']}."})
    for r in query_mod.decision_reasons(mine, limit=4):
        why.append({"seq": anchor["seq"],
                    "text": f"{r['label']} (×{r['count']})"})
    incident = {
        "id": f"walk-{source}-{anchor['seq']}",
        "kind": "run",
        "trace_id": trace_id,
        "source": source,
        "agent": anchor["agent"],
        "seq": anchor["seq"],
        "ts": anchor["ts"],
        "title": f"{source} — run in {trace_id}",
        "summary": query_mod.summarize_event(anchor),
        "window": {"from_seq": mine[0]["seq"], "to_seq": mine[-1]["seq"]},
        "why": why,
        "cost_usd": (query_mod.cost_summary(mine)["total_usd"]
                     if source == "agent-ledger"
                     and query_mod.cost_summary(mine)["spans"] else None),
    }
    return {
        "incident": incident,
        "trace_id": trace_id,
        "anchor": {
            "seq": anchor["seq"], "ts": anchor["ts"],
            "source": anchor["source"], "agent": anchor["agent"],
            "type": anchor["type"], "kind": anchor["kind"],
            "payload": anchor["payload"],
        },
        "steps": steps,
        "first_unverified_seq": next(
            (s["seq"] for s in steps if not s["verified"]), None),
        "state_before": _compact_state(replay_mod.state_at(
            events, trace_id, upto_seq=anchor["seq"] - 1)),
        "state_after": _compact_state(replay_mod.state_at(
            events, trace_id, upto_seq=anchor["seq"])),
    }


def build_replay(path: Path, trace_id: str | None = None, *,
                 from_seq: int | None = None,
                 to_seq: int | None = None) -> dict | None:
    """Generalized replay (slice 2): a step-through over any scope of
    one trace -- the whole trace, or a seq window inside it. Every
    step carries its payload, its diff vs the previous step *in
    scope*, its per-event hash consistency, its anomaly class (query
    layer), and the TraceReplay state immediately after it. Source
    and decisions-only filtering are display concerns the client
    applies over these steps -- the counts it needs ride along -- so
    diffs and states never depend on what is filtered out of view.
    None for an unknown trace; a window outside the trace is a
    valid, empty replay."""
    events = load_store_events(path)
    if not events:
        return None
    traces = sorted({e["trace_id"] for e in events})
    trace_id = trace_id or events[-1]["trace_id"]
    mine = query_mod.query_events(events, trace_id=trace_id)
    if not mine:
        return None
    lo = from_seq if from_seq is not None else mine[0]["seq"]
    hi = to_seq if to_seq is not None else mine[-1]["seq"]
    window = [e for e in mine if lo <= e["seq"] <= hi]
    flags = chain_flags(events)
    steps = []
    prev_payload = None
    for e in window:
        steps.append({
            "seq": e["seq"], "ts": e["ts"], "source": e["source"],
            "agent": e["agent"], "type": e["type"], "kind": e["kind"],
            "summary": query_mod.summarize_event(e),
            "payload": e["payload"],
            "diff": payload_diff(prev_payload, e["payload"]),
            "verified": flags.get(e["seq"], False),
            "anomaly": query_mod.anomaly_kind(e),
            "state": _compact_state(replay_mod.state_at(
                events, trace_id, upto_seq=e["seq"])),
        })
        prev_payload = e["payload"]
    anomalies: dict[str, int] = {}
    for s in steps:
        if s["anomaly"]:
            anomalies[s["anomaly"]] = anomalies.get(s["anomaly"], 0) + 1
    return {
        "trace_id": trace_id,
        "traces": traces,
        "scope": {"from_seq": lo, "to_seq": hi,
                  "trace_from_seq": mine[0]["seq"],
                  "trace_to_seq": mine[-1]["seq"],
                  "trace_events": len(mine)},
        "sources": dict(Counter(e["source"] for e in window)),
        "anomalies": anomalies,
        "steps": steps,
        "first_unverified_seq": next(
            (s["seq"] for s in steps if not s["verified"]), None),
    }


def build_compare(path: Path, trace_a: str, trace_b: str) -> dict | None:
    """Trace compare (slice 2): TraceReplay's diff_traces over two
    traces of the served store -- event classes, decision choices,
    and cost. Timestamps, seq numbers, and hashes are identity, not
    behavior, and the engine excludes them, so two honest re-runs of
    the same drill diff clean. None when either trace is absent."""
    events = load_store_events(path)
    present = {e["trace_id"] for e in events}
    if trace_a not in present or trace_b not in present:
        return None
    return replay_mod.diff_traces(events, trace_a, events, trace_b)


# ---------------------------------------------------------------------
# Slice 4: event explorer, integrity timeline, completeness matrix.
# Same pattern as every slice above -- query-layer derivations over
# the store (plus the anchor/witness logs the server was given),
# GET-only, no server state.
# ---------------------------------------------------------------------

EXPLORE_CAP = 200


def _tool_of(event: dict) -> str | None:
    p = event.get("payload") or {}
    return p.get("tool") or p.get("tool_name") or None


def build_explore(path: Path, *, q: str = "", actor: str | None = None,
                  tool: str | None = None, type: str | None = None,
                  from_ts: str | None = None, to_ts: str | None = None,
                  trace_id: str | None = None) -> dict:
    """Event explorer (Splunk pattern): faceted filter + full-text
    search over the whole stored event (payload included). Actor
    matches source, agent, or effective instance. Time range is an
    ISO-ts string range (stored ts are ISO, so lexicographic order
    is chronological). Rows are capped; the matched total is always
    reported so the cap is never silent."""
    events = load_store_events(path)
    facets = {
        "actor": dict(Counter(e["source"] for e in events)),
        "agent": dict(Counter(e["agent"] for e in events)),
        "type": dict(Counter(e["type"] for e in events)),
        "tool": dict(Counter(t for e in events if (t := _tool_of(e)))),
        "trace": dict(Counter(e["trace_id"] for e in events)),
    }
    mine = query_mod.query_events(events, trace_id=trace_id, type=type)
    if actor:
        mine = [e for e in mine if actor in
                (e["source"], e["agent"], query_mod.event_instance(e))]
    if tool:
        mine = [e for e in mine if _tool_of(e) == tool]
    if from_ts:
        mine = [e for e in mine if e["ts"] >= from_ts]
    if to_ts:
        mine = [e for e in mine if e["ts"] <= to_ts]
    if q:
        needle = q.lower()
        mine = [e for e in mine if needle in
                json.dumps(e, sort_keys=True, default=str).lower()]
    rows = [{
        "seq": e["seq"], "ts": e["ts"], "trace_id": e["trace_id"],
        "source": e["source"], "agent": e["agent"],
        "instance": query_mod.event_instance(e),
        "type": e["type"], "kind": e["kind"], "tool": _tool_of(e),
        "summary": query_mod.summarize_event(e),
        "payload_text": _short(e["payload"], 600),
    } for e in mine[-EXPLORE_CAP:]][::-1]
    return {"total": len(mine), "shown": len(rows), "events": rows,
            "facets": facets}


def _witness_default(anchors_path: Path | None) -> Path | None:
    """The witness log belonging to an anchor log, mirroring the
    CLI's discovery: `<anchors>.witness.jsonl`, then the sibling
    with 'anchors' swapped for 'witness'."""
    if anchors_path is None:
        return None
    candidates = [Path(str(anchors_path) + ".witness.jsonl"),
                  anchors_path.with_suffix(".witness.jsonl"),
                  anchors_path.with_name(
                      anchors_path.name.replace("anchors", "witness"))]
    for cand in candidates:
        if cand.exists():
            return cand
    return None


def build_integrity(path: Path, anchors_path: Path | None = None,
                    witness_path: Path | None = None) -> dict:
    """Integrity timeline: the chain's seq progression, the anchor
    points, and the witness entries, on one seq axis. Anchor and
    witness absence is stated, never faked: no anchor log served ->
    ``anchors`` is None; no witness log found -> empty list plus
    the paths that were looked for."""
    events = load_store_events(path)
    flags = chain_flags(events)
    anchors = None
    if anchors_path is not None and anchors_path.exists():
        try:
            anchors = [{
                "event_count": e.get("event_count"),
                "anchored_at": e.get("anchored_at"),
                "head": e.get("head"), "environment": e.get("environment"),
                "key_id": e.get("key_id"), "sig_alg": e.get("sig_alg"),
                "trace_id": e.get("trace_id"),
            } for e in anchor_mod.load_anchor_entries(anchors_path)
                if e.get("kind") == "anchor"]
        except Exception as exc:  # unreadable log: report, don't crash
            anchors = {"error": str(exc)}
    wpath = witness_path or _witness_default(anchors_path)
    witnesses = []
    if wpath is not None and wpath.exists():
        try:
            witnesses = [{
                "witnessed_at": e.get("witnessed_at"),
                "anchor_digest": e.get("anchor_digest"),
                "event_count": e.get("event_count"), "head": e.get("head"),
                "witness_hash": e.get("witness_hash"),
                "key_id": e.get("key_id"),
            } for e in witness_mod.load_witness_entries(wpath)]
        except Exception as exc:
            witnesses = {"error": str(exc)}
    return {
        "chain": chain_status(path),
        "anchor_status": anchor_status(path, anchors_path),
        "events": [{"seq": e["seq"], "ts": e["ts"], "type": e["type"],
                    "source": e["source"], "hash": e.get("hash"),
                    "verified": flags.get(e["seq"], False)}
                   for e in events],
        "anchors": anchors,
        "witnesses": witnesses,
        "witness_path": str(wpath) if wpath else None,
    }


def build_completeness_view(path: Path) -> dict:
    """Completeness matrix: per run (trace), presence/absence of the
    required capture event types from agenttrace.completeness
    (capture_run_started / capture_run_finished / capture_gap),
    with each run's state taken from assess_completeness itself --
    NOT ATTESTED is a distinct state, never silently COMPLETE. The
    payload also carries the seam assessment (backlog 62): every
    run_continued joint re-checked, verdicts VERIFIED / BROKEN /
    UNPROVEN / NONE, so a continued run's joints are as visible as
    its capture state."""
    events = load_store_events(path)
    report = completeness_mod.assess_completeness(events)
    required = sorted(completeness_mod.COMPLETENESS_TYPES)
    by_trace: dict[str, Counter] = {}
    for e in events:
        by_trace.setdefault(e["trace_id"], Counter())[e["type"]] += 1
    state_by_run = {r["run_id"]: r for r in report["runs"]}
    rows = []
    for trace_id in sorted(by_trace):
        counts = by_trace[trace_id]
        run = state_by_run.get(trace_id)
        rows.append({
            "run_id": trace_id, "trace_id": trace_id,
            "events": sum(counts.values()),
            "present": {t: counts.get(t, 0) for t in required},
            "state": run["state"] if run else completeness_mod.NOT_ATTESTED,
            "problems": run["problems"] if run else [],
            "producer": run["producer"] if run else None,
        })
    return {"state": report["state"], "required_types": required,
            "attested_runs": report["attested_runs"],
            "unattested_traces": report["unattested_traces"],
            "runs": rows,
            "attested": [{**r} for r in report["runs"]],
            "seams": seams_mod.assess_seams(events)}


# ---------------------------------------------------------------------
# Slice 5: trace waterfall + session-context review queue. Same
# pattern as every slice above -- query-layer derivations over the
# store, GET-only, no server state. The waterfall never invents a
# duration: a bar's width is the event's own recorded duration, the
# interval to the next event, or -- when timestamps cannot carry an
# axis at all -- an equal sequence slot, with the substitution
# stated in the payload's notes. The review queue is display only:
# it assembles the context around a pending approval or an incident;
# the decision itself is taken at the producer, never here.
# ---------------------------------------------------------------------


def _parse_ts(ts) -> float | None:
    """Epoch seconds for a stored ISO ts, or None when unparseable."""
    if not isinstance(ts, str):
        return None
    try:
        return datetime.fromisoformat(ts).timestamp()
    except ValueError:
        return None


def _own_duration_s(event: dict) -> float | None:
    """The event's OWN recorded duration in seconds, where a
    producer wrote one -- a top-level duration field, or the OTel
    latency attribute agent-ledger spans carry. run_finished's
    duration_s is the RUN's duration (agenttrace/run.py), not the
    event's, so it is deliberately not read here; waterfall
    segments surface it as the segment's recorded duration."""
    p = event.get("payload") or {}
    if event["type"] != "run_finished":
        v = p.get("duration_s")
        if isinstance(v, (int, float)) and not isinstance(v, bool) \
                and v >= 0:
            return float(v)
        for key in ("duration_ms", "elapsed_ms", "latency_ms"):
            v = p.get(key)
            if isinstance(v, (int, float)) and not isinstance(v, bool) \
                    and v >= 0:
                return float(v) / 1000.0
    attrs = p.get("attributes") or {}
    if isinstance(attrs, dict):
        for key in ("agentledger.latency_ms", "latency_ms",
                    "duration_ms"):
            v = attrs.get(key)
            if isinstance(v, (int, float)) and not isinstance(v, bool) \
                    and v >= 0:
                return float(v) / 1000.0
    return None


def _waterfall_segments(mine: list[dict]) -> tuple[list[dict], list[int]]:
    """Group a trace's events (store order) into run segments.

    A run_started opens a segment for its source and the matching
    run_finished closes it; events outside any open run form loose
    stretches between them. Returns (segments, per-event segment
    index). No pair in the trace -> one loose segment: grouping is
    only ever what the record itself delimits."""
    segments: list[dict] = []
    assignment: list[int] = []
    open_by_source: dict[str, int] = {}
    loose: int | None = None

    def _new(kind: str, source: str | None, e: dict) -> int:
        segments.append({
            "kind": kind, "source": source, "sources": [],
            "from_seq": e["seq"], "to_seq": e["seq"], "events": 0,
            "recorded_duration_s": None,
        })
        return len(segments) - 1

    for e in mine:
        if e["type"] == "run_started":
            idx = _new("run", e["source"], e)
            open_by_source[e["source"]] = idx
            loose = None
        elif e["type"] == "run_finished" \
                and e["source"] in open_by_source:
            idx = open_by_source.pop(e["source"])
            dur = (e.get("payload") or {}).get("duration_s")
            if isinstance(dur, (int, float)) \
                    and not isinstance(dur, bool):
                segments[idx]["recorded_duration_s"] = float(dur)
            loose = None
        elif e["source"] in open_by_source:
            idx = open_by_source[e["source"]]
        else:
            if loose is None:
                loose = _new("loose", None, e)
            idx = loose
        seg = segments[idx]
        seg["to_seq"] = e["seq"]
        seg["events"] += 1
        if e["source"] not in seg["sources"]:
            seg["sources"].append(e["source"])
        assignment.append(idx)
    for seg in segments:
        seg["label"] = (f"{seg['source']} — run" if seg["kind"] == "run"
                        else "outside a recorded run")
    return segments, assignment


def _span_depths(mine: list[dict]) -> list[int]:
    """Nesting depth from OTel span parentage, where the trace
    carries it: a ledger span whose parent_span_id names another
    span in the same trace nests under it. Everything else is 0 --
    depth is read off the record, never assigned for looks."""
    by_span: dict[str, int] = {}
    for i, e in enumerate(mine):
        sid = (e.get("payload") or {}).get("span_id")
        if isinstance(sid, str) and sid:
            by_span[sid] = i
    depths = [0] * len(mine)

    def depth(i: int, seen: frozenset) -> int:
        if i in seen:
            return 0
        parent = (mine[i].get("payload") or {}).get("parent_span_id")
        if isinstance(parent, str) and parent in by_span:
            return depth(by_span[parent], seen | {i}) + 1
        return 0

    for i in range(len(mine)):
        depths[i] = depth(i, frozenset())
    return depths


def build_waterfall(path: Path, trace_id: str | None = None) -> dict | None:
    """Trace waterfall (the Datadog/Splunk Gantt): one trace's
    events as bars on a time axis. A bar runs from its event's
    stored ts to the next event's ts, unless the event records its
    own duration, which wins. When any ts is unparseable, or the
    trace's timestamps span no time at all, the axis falls back to
    sequence order -- equal slots, widths explicitly NOT durations.
    None for an unknown trace."""
    events = load_store_events(path)
    if not events:
        return None
    traces = sorted({e["trace_id"] for e in events})
    trace_id = trace_id or events[-1]["trace_id"]
    mine = query_mod.query_events(events, trace_id=trace_id)
    if not mine:
        return None
    flags = chain_flags(events)
    stamps = [_parse_ts(e["ts"]) for e in mine]
    timed = all(t is not None for t in stamps) \
        and max(stamps) > min(stamps)
    segments, seg_of = _waterfall_segments(mine)
    depths = _span_depths(mine)
    notes: list[str] = []
    bars = []
    if timed:
        t0 = min(stamps)
        zero = dur_bars = 0
        for i, e in enumerate(mine):
            start = stamps[i] - t0
            dur = _own_duration_s(e)
            if dur is not None:
                width, basis = dur, "duration"
                dur_bars += 1
            elif i + 1 < len(mine):
                width = max(0.0, stamps[i + 1] - stamps[i])
                basis = "next" if width > 0 else "point"
            else:
                width, basis = 0.0, "point"
            if width == 0:
                zero += 1
            bars.append({
                "seq": e["seq"], "ts": e["ts"], "source": e["source"],
                "agent": e["agent"], "type": e["type"],
                "kind": e["kind"],
                "summary": query_mod.summarize_event(e),
                "payload": e["payload"],
                "verified": flags.get(e["seq"], False),
                "anomaly": query_mod.anomaly_kind(e),
                "decision": e["kind"] == "decision_record",
                "depth": depths[i], "segment": seg_of[i],
                "start": round(start, 6), "width": round(width, 6),
                "basis": basis,
                "duration_s": dur,
            })
        span = max(b["start"] + b["width"] for b in bars)
        notes.append(
            "Bars are placed by stored timestamps. A bar's width is "
            "the event's own recorded duration where it carries one "
            f"({dur_bars} here), otherwise the interval to the next "
            "event.")
        if zero:
            notes.append(
                f"{zero} bar(s) have zero width — consecutive events "
                "share a timestamp, so their position is exact but "
                "no duration is recorded between them.")
        if any(stamps[i + 1] < stamps[i] for i in range(len(stamps) - 1)):
            notes.append(
                "Timestamps are not monotonic in store order in this "
                "trace; bars are placed by timestamp, rows stay in "
                "store order.")
    else:
        span = float(len(mine))
        for i, e in enumerate(mine):
            bars.append({
                "seq": e["seq"], "ts": e["ts"], "source": e["source"],
                "agent": e["agent"], "type": e["type"],
                "kind": e["kind"],
                "summary": query_mod.summarize_event(e),
                "payload": e["payload"],
                "verified": flags.get(e["seq"], False),
                "anomaly": query_mod.anomaly_kind(e),
                "decision": e["kind"] == "decision_record",
                "depth": depths[i], "segment": seg_of[i],
                "start": float(i), "width": 1.0, "basis": "sequence",
                "duration_s": None,
            })
        notes.append(
            "Timestamps in this trace are missing or span no time, "
            "so bars are laid out in sequence order — widths are "
            "NOT durations.")
    anomalies: dict[str, int] = {}
    for b in bars:
        if b["anomaly"]:
            anomalies[b["anomaly"]] = anomalies.get(b["anomaly"], 0) + 1
    return {
        "trace_id": trace_id,
        "traces": traces,
        "timing": "timestamps" if timed else "sequence",
        "span": round(span, 6),
        "segments": segments,
        "bars": bars,
        "anomalies": anomalies,
        "notes": notes,
        "first_unverified_seq": next(
            (b["seq"] for b in bars if not b["verified"]), None),
    }


def _review_items(events: list[dict], full: bool = False) -> list[dict]:
    """The review queue over the whole store: gated actions with no
    bound approval (the #59 assessment, per item) and every trace's
    incidents (blocks / rollbacks, the query layer's derivation).

    An approved gated action is NOT an item -- it is counted, so the
    queue's emptiness is a claim with its evidence attached. A bound
    rejection makes the item "rejected", not pending; an approval in
    the same trace bound to a DIFFERENT payload of the same action
    type flags the action as changed after approval."""
    items: list[dict] = []
    approvals = [e for e in events
                 if e.get("type") == approvals_mod.TYPE_APPROVAL]
    for e in events:
        if not approvals_mod.is_gated(e):
            continue
        digest = approvals_mod.action_hash(e["payload"]["action"])
        same_trace = [a for a in approvals
                      if a["trace_id"] == e["trace_id"]]
        bound = [a for a in same_trace
                 if (a.get("payload") or {}).get("action_hash") == digest]
        if any((a.get("payload") or {}).get("decision") == "approved"
               for a in bound):
            continue
        rejected = [a for a in bound
                    if (a.get("payload") or {}).get("decision")
                    == "rejected"]
        changed = [a for a in same_trace
                   if (a.get("payload") or {}).get("action_type")
                   == e["type"]
                   and (a.get("payload") or {}).get("action_hash")
                   != digest]
        item = {
            "id": f"approval-{e['seq']}",
            "kind": "approval",
            "status": "rejected" if rejected else "pending",
            "changed_after_approval": bool(changed),
            "seq": e["seq"], "trace_id": e["trace_id"], "ts": e["ts"],
            "source": e["source"], "agent": e["agent"],
            "type": e["type"],
            "title": f"{e['type']} — approval "
                     f"{'rejected' if rejected else 'pending'}",
            "summary": query_mod.summarize_event(e),
            "action_hash": digest,
        }
        if full:
            item["action"] = e["payload"]["action"]
            item["approvals"] = [{
                "seq": a["seq"], "ts": a["ts"],
                "approver": (a.get("payload") or {}).get("approver"),
                "decision": (a.get("payload") or {}).get("decision"),
                "action_hash": (a.get("payload") or {}).get(
                    "action_hash"),
                "bound": a in bound,
            } for a in same_trace]
        items.append(item)
    for trace_id in sorted({e["trace_id"] for e in events}):
        for inc in query_mod.incidents(events, trace_id):
            items.append({
                "id": f"incident-{inc['seq']}",
                "kind": "incident",
                "status": inc["kind"],
                "changed_after_approval": False,
                "seq": inc["seq"], "trace_id": trace_id,
                "ts": inc["ts"], "source": inc["source"],
                "agent": inc["agent"], "type": inc.get("type"),
                "title": inc["title"], "summary": inc["summary"],
                "window": inc["window"],
            })
    items.sort(key=lambda i: i["seq"])
    return items


def build_review(path: Path) -> dict:
    """Review queue: every pending/rejected approval and every
    incident in the store, with the counts that make an empty queue
    a verified claim (gated actions seen, approvals bound, traces
    scanned) rather than a blank page."""
    events = load_store_events(path)
    items = _review_items(events)
    report = approvals_mod.assess_approvals(events)
    return {
        "items": items,
        "counts": {
            "items": len(items),
            "pending": sum(1 for i in items
                           if i["kind"] == "approval"
                           and i["status"] == "pending"),
            "rejected": sum(1 for i in items
                            if i["kind"] == "approval"
                            and i["status"] == "rejected"),
            "incidents": sum(1 for i in items
                             if i["kind"] == "incident"),
            "gated": report["gated"],
            "approved": report["approved"],
            "traces": len({e["trace_id"] for e in events}),
            "events": len(events),
        },
        "traces": sorted({e["trace_id"] for e in events}),
    }


def build_review_item(path: Path, seq: int) -> dict | None:
    """One review item in its full session context: the item, the
    WHOLE trace it sits in (every event, item flagged, payload +
    diff + hash consistency per step), and the TraceReplay state
    immediately before and after the item's event. This is the
    context Langfuse's annotation queue was found not to give
    (gap scan, Langfuse discussion #11926). None when no review
    item is anchored at seq."""
    events = load_store_events(path)
    if not events:
        return None
    item = next((i for i in _review_items(events, full=True)
                 if i["seq"] == seq), None)
    if item is None:
        return None
    trace_id = item["trace_id"]
    mine = query_mod.query_events(events, trace_id=trace_id)
    flags = chain_flags(events)
    steps = []
    prev_payload = None
    for e in mine:
        steps.append({
            "seq": e["seq"], "ts": e["ts"], "source": e["source"],
            "agent": e["agent"], "type": e["type"], "kind": e["kind"],
            "summary": query_mod.summarize_event(e),
            "payload": e["payload"],
            "diff": payload_diff(prev_payload, e["payload"]),
            "verified": flags.get(e["seq"], False),
            "anomaly": query_mod.anomaly_kind(e),
            "is_item": e["seq"] == seq,
        })
        prev_payload = e["payload"]
    return {
        "item": item,
        "trace_id": trace_id,
        "steps": steps,
        "first_unverified_seq": next(
            (s["seq"] for s in steps if not s["verified"]), None),
        "state_before": _compact_state(replay_mod.state_at(
            events, trace_id, upto_seq=seq - 1)),
        "state_after": _compact_state(replay_mod.state_at(
            events, trace_id, upto_seq=seq)),
    }


class DashboardHandler(BaseHTTPRequestHandler):
    store_path: Path = Path("store.jsonl")
    anchors_path: Path | None = None
    witness_path: Path | None = None
    fleet_root: str | None = None
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # keep the console quiet
        pass

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code: int, payload: dict) -> None:
        self._send(code, json.dumps(payload).encode(), "application/json")

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        try:
            if parsed.path == "/":
                self._send(200, (HERE / "index.html").read_bytes(),
                           "text/html; charset=utf-8")
            elif parsed.path == "/api/state":
                self._json(200, build_state(self.store_path, self.anchors_path))
            elif parsed.path == "/api/events":
                qs = parse_qs(parsed.query)
                after = int(qs.get("after_seq", ["0"])[0])
                self._json(200, build_events_after(self.store_path, after))
            elif parsed.path == "/api/overview":
                self._json(200, build_overview(self.store_path, self.anchors_path))
            elif parsed.path == "/api/agent":
                qs = parse_qs(parsed.query)
                source = qs.get("source", [""])[0]
                payload = build_agent(self.store_path, source, self.anchors_path) if source else None
                if payload is None:
                    self._json(404, {"error": "no such agent type"})
                else:
                    self._json(200, payload)
            elif parsed.path == "/api/agent-config":
                qs = parse_qs(parsed.query)
                source = qs.get("source", [""])[0]
                if not source:
                    self._json(400, {"error": "source is required"})
                else:
                    self._json(200, build_agent_config(
                        source, self.fleet_root))
            elif parsed.path == "/api/agent-events":
                qs = parse_qs(parsed.query)
                source = qs.get("source", [""])[0]
                if not source:
                    self._json(400, {"error": "source is required"})
                else:
                    try:
                        limit = max(1, min(500, int(
                            qs.get("limit", ["150"])[0])))
                    except ValueError:
                        limit = 150
                    self._json(200, build_agent_events(
                        self.store_path, source,
                        kind=qs.get("kind", [None])[0] or None,
                        type=qs.get("type", [None])[0] or None,
                        trace_id=qs.get("trace", [None])[0] or None,
                        instance=qs.get("instance", [None])[0] or None,
                        decisions_only=qs.get("decisions", ["0"])[0] == "1",
                        limit=limit))
            elif parsed.path == "/api/walk":
                qs = parse_qs(parsed.query)
                source = qs.get("source", [""])[0]
                walk = build_walk(self.store_path, source,
                                  qs.get("trace", [None])[0]) if source else None
                if walk is None:
                    self._json(404, {"error": "no such run"})
                else:
                    self._json(200, walk)
            elif parsed.path == "/api/replay":
                qs = parse_qs(parsed.query)

                def _int_or_none(name):
                    raw = qs.get(name, [None])[0]
                    try:
                        return int(raw) if raw is not None else None
                    except ValueError:
                        return None

                payload = build_replay(
                    self.store_path, qs.get("trace", [None])[0],
                    from_seq=_int_or_none("from"),
                    to_seq=_int_or_none("to"))
                if payload is None:
                    self._json(404, {"error": "no such trace"})
                else:
                    self._json(200, payload)
            elif parsed.path == "/api/compare":
                qs = parse_qs(parsed.query)
                trace_a = qs.get("trace_a", [""])[0]
                trace_b = qs.get("trace_b", [""])[0]
                payload = build_compare(self.store_path, trace_a, trace_b) \
                    if trace_a and trace_b else None
                if payload is None:
                    self._json(404, {"error": "no such trace pair"})
                else:
                    self._json(200, payload)
            elif parsed.path == "/api/explore":
                qs = parse_qs(parsed.query)
                g = lambda name: qs.get(name, [None])[0] or None  # noqa: E731
                self._json(200, build_explore(
                    self.store_path, q=qs.get("q", [""])[0],
                    actor=g("actor"), tool=g("tool"), type=g("type"),
                    from_ts=g("from"), to_ts=g("to"), trace_id=g("trace")))
            elif parsed.path == "/api/integrity":
                self._json(200, build_integrity(
                    self.store_path, self.anchors_path, self.witness_path))
            elif parsed.path == "/api/completeness":
                self._json(200, build_completeness_view(self.store_path))
            elif parsed.path == "/api/waterfall":
                qs = parse_qs(parsed.query)
                payload = build_waterfall(
                    self.store_path, qs.get("trace", [None])[0])
                if payload is None:
                    self._json(404, {"error": "no such trace"})
                else:
                    self._json(200, payload)
            elif parsed.path == "/api/review":
                self._json(200, build_review(self.store_path))
            elif parsed.path == "/api/review-item":
                qs = parse_qs(parsed.query)
                try:
                    seq = int(qs.get("seq", [""])[0])
                except ValueError:
                    seq = -1
                detail = build_review_item(self.store_path, seq) \
                    if seq >= 0 else None
                if detail is None:
                    self._json(404, {"error": "no such review item"})
                else:
                    self._json(200, detail)
            elif parsed.path == "/api/incidents":
                self._json(200, build_incidents(self.store_path))
            elif parsed.path == "/api/incident":
                qs = parse_qs(parsed.query)
                try:
                    seq = int(qs.get("seq", [""])[0])
                except ValueError:
                    seq = -1
                detail = build_incident_detail(
                    self.store_path, seq,
                    qs.get("trace", [None])[0]) if seq >= 0 else None
                if detail is None:
                    self._json(404, {"error": "no such incident"})
                else:
                    self._json(200, detail)
            elif parsed.path == "/favicon.ico":
                self._send(204, b"", "image/x-icon")
            else:
                self._json(404, {"error": "not found"})
        except Exception as exc:
            self._json(500, {"error": f"{type(exc).__name__}: {exc}"})

    def _reject(self) -> None:
        self._json(405, {"error": "read-only dashboard: only GET is supported; "
                                  "approvals are resolved at the producer, never here"})

    do_POST = _reject
    do_PUT = _reject
    do_DELETE = _reject
    do_PATCH = _reject
    do_OPTIONS = _reject
    do_HEAD = _reject


def make_server(store_path: str | Path, host: str = "127.0.0.1",
                port: int = 8765,
                fleet_root: str | None = None,
                anchors_path: str | Path | None = None,
                witness_path: str | Path | None = None) -> ThreadingHTTPServer:
    if fleet_root is None:
        fleet_root = os.environ.get("AGENTTRACE_FLEET_ROOT") or None
    handler = type("BoundDashboardHandler", (DashboardHandler,),
                   {"store_path": Path(store_path),
                    "anchors_path": Path(anchors_path) if anchors_path else None,
                    "witness_path": Path(witness_path) if witness_path else None,
                    "fleet_root": fleet_root})
    return ThreadingHTTPServer((host, port), handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dashboard.server", description=__doc__)
    parser.add_argument("--store", help="AgentTrace store JSONL to view "
                                        "(default: the path saved by `agenttrace setup`)")
    parser.add_argument("--anchors", help="anchor log JSONL: shows signed-anchor "
                                          "status in the header (verified when a "
                                          "signing key is available; default: the "
                                          "path saved by `agenttrace setup`)")
    parser.add_argument("--witness", help="witness log JSONL for the integrity "
                                          "timeline (default: discovered beside "
                                          "the anchor log, as the CLI does)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)
    if not args.store or not args.anchors:
        from agenttrace import config as config_mod
        if not args.store:
            args.store = config_mod.default_store()
        if not args.anchors:
            args.anchors = config_mod.default_anchors()
    if not args.store:
        parser.error("no store given and none saved — run "
                     "`agenttrace setup` first, or pass --store")
    server = make_server(args.store, args.host, args.port,
                         anchors_path=args.anchors, witness_path=args.witness)
    fleet = server.RequestHandlerClass.fleet_root
    print(f"AgentTrace dashboard (read-only) -> http://{args.host}:{args.port}/ "
          f"store={args.store} fleet_root={fleet or '(unset)'}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
