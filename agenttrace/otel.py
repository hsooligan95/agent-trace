"""OpenTelemetry GenAI exporter: AgentTrace store -> OTLP/JSON traces.

The span model follows the OpenTelemetry GenAI semantic conventions
v0.1.0 (``gen_ai.*`` attributes, ``invoke_agent`` / ``execute_tool``
operation names). Those conventions are still in Development status
upstream -- attribute names may change in a future release, and this
module will need a matching update when they stabilise.

The export is verification-first, mirroring evidence.py: the hash
chain is verified BEFORE any span is built, and every root span
carries the verdict as ``agenttrace.verified``. A broken chain still
exports (an assessor may want the graph precisely because it broke),
but it exports with ``agenttrace.verified=false`` -- never true.

Input convention (the choice, documented per the brief): like
``evidence.gather``, ``export_otel`` takes a store PATH (str/Path) as
its primary form and runs ``store.verify`` on it. As a convenience it
also accepts an already-loaded list of stored event dicts (the return
value of ``store.load_events``); for that form the same chain checks
(seq order, prev_hash linkage, recomputed hashes) are re-run in
memory, so the verdict means the same thing either way.

Span model:

* One root span per ``trace_id``, named ``invoke_agent <agent>``
  (agent = the agent of the trace's first event), with
  ``gen_ai.operation.name="invoke_agent"`` and ``gen_ai.agent.name``.
  Its timestamps span the trace's first..last event timestamps, and
  its chain attributes (seq/hash/prev_hash) describe the trace's LAST
  event -- the trace head -- duplicated as ``agenttrace.head_hash``.
  When ``anchors`` are supplied and an anchor covers this record (its
  ``head`` equals the stored hash at its ``event_count`` and its
  scope names this trace), the root also carries
  ``agenttrace.anchor.head`` / ``agenttrace.anchor.key_id`` /
  ``agenttrace.anchor.event_count`` for the latest such anchor.
* One child span per event, parented to the trace root. Event types
  that denote a tool call -- ``tool_call`` and ``tool_start`` /
  ``tool_end`` / ``tool_error`` (the names the repo's producers
  actually emit: setup.py's starter and the gate/dashboard fixtures
  use ``tool_call`` with ``payload.tool``; the LangChain producer uses
  ``tool_*`` with ``payload.name``) -- become
  ``execute_tool <tool name>`` spans with
  ``gen_ai.operation.name="execute_tool"`` and ``gen_ai.tool.name``
  (tool name resolved from ``payload.tool``, then ``payload.name``,
  then ``payload.serialized.name``, else ``"unknown"``). Every other
  event becomes a span named by its event type.
* EVERY span carries ``agenttrace.seq``, ``agenttrace.hash`` and
  ``agenttrace.prev_hash``, so the exported graph is itself checkable
  against the chain without reopening the store.

IDs are deterministic (same store -> byte-identical export):
``traceId`` = first 32 hex chars of sha256(trace_id string);
``spanId`` = first 16 hex chars of sha256(trace_id + str(seq)) for
event spans; the root span uses seq 0 in the same formula (no event
carries seq 0 -- store seqs are 1-based -- so it cannot collide).

Failure rule for span status (STATUS_CODE_ERROR): an event is failed
when (a) it is a ``run_finished`` whose ``payload.exit_code`` is not
0/None -- the same rule evidence.py's inventory uses -- or (b) its
type ends in ``_error`` (e.g. the LangChain producer's ``tool_error``
/ ``llm_error``), or (c) its payload carries a truthy ``error`` key.

``anchors`` may be a path to an anchor log, a list of anchor entry
dicts (``anchor.load_anchor_entries`` output), or None.

Stdlib only.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from . import anchor as anchor_mod
from . import store as store_mod

GEN_AI_SEMCONV_VERSION = "0.1.0"

TOOL_TYPES = frozenset({"tool_call", "tool_start", "tool_end", "tool_error"})

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _trace_id(trace_id: str) -> str:
    return _sha(trace_id)[:32]


def _span_id(trace_id: str, seq: int) -> str:
    return _sha(trace_id + str(seq))[:16]


def _ts_nanos(ts: str) -> int:
    """ISO-8601 timestamp -> unix nanoseconds (exact integer math)."""
    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    delta = dt - _EPOCH
    return ((delta.days * 86400 + delta.seconds) * 1_000_000_000
            + delta.microseconds * 1000)


def _attr_str(value: str) -> dict:
    return {"stringValue": value}


def _attr_bool(value: bool) -> dict:
    return {"boolValue": bool(value)}


def _attr_int(value: int) -> dict:
    # OTLP/JSON encodes intValue as a string.
    return {"intValue": str(int(value))}


def _attrs(pairs: list[tuple[str, dict]]) -> list[dict]:
    return [{"key": k, "value": v} for k, v in pairs]


def _chain_attrs(event: dict) -> list[tuple[str, dict]]:
    return [
        ("agenttrace.seq", _attr_int(event["seq"])),
        ("agenttrace.hash", _attr_str(event["hash"])),
        ("agenttrace.prev_hash", _attr_str(event["prev_hash"])),
    ]


def _verify_loaded(events: list[dict]) -> bool:
    """In-memory equivalent of store.verify for a loaded event list."""
    prev = store_mod.GENESIS
    for i, entry in enumerate(events, start=1):
        if entry.get("seq") != i or entry.get("prev_hash") != prev:
            return False
        body = {k: v for k, v in entry.items() if k != "hash"}
        if store_mod.event_hash(body) != entry.get("hash"):
            return False
        prev = entry["hash"]
    return True


def _load(store) -> tuple[list[dict], bool]:
    """Resolve the store argument to (events, chain_ok)."""
    if isinstance(store, (str, Path)):
        result = store_mod.verify(store)
        return store_mod.load_events(store), result.ok
    events = list(store)
    return events, _verify_loaded(events)


def _load_anchors(anchors) -> list[dict]:
    if anchors is None:
        return []
    if isinstance(anchors, (str, Path)):
        return anchor_mod.load_anchor_entries(anchors)
    return [a for a in anchors if isinstance(a, dict)]


def _covering_anchor(entries: list[dict], trace_id: str,
                     hash_at_seq: dict[int, str],
                     total: int) -> dict | None:
    """Latest anchor whose head matches the stored hash at its
    event_count and whose scope (when declared) names this trace."""
    best = None
    for entry in entries:
        if entry.get("kind") != "anchor":
            continue
        count = entry.get("event_count")
        if not isinstance(count, int) or count < 1 or count > total:
            continue
        if hash_at_seq.get(count) != entry.get("head"):
            continue
        scope = anchor_mod._anchor_scope(entry)
        if scope is not None and trace_id not in scope:
            continue
        if best is None or count > best["event_count"]:
            best = entry
    return best


def _tool_name(event: dict) -> str:
    payload = event.get("payload") or {}
    if payload.get("tool"):
        return str(payload["tool"])
    if payload.get("name"):
        return str(payload["name"])
    serialized = payload.get("serialized")
    if isinstance(serialized, dict) and serialized.get("name"):
        return str(serialized["name"])
    return "unknown"


def _is_failed(event: dict) -> bool:
    payload = event.get("payload") or {}
    if event.get("type") == "run_finished":
        if payload.get("exit_code") not in (0, None):
            return True
    if str(event.get("type", "")).endswith("_error"):
        return True
    return bool(payload.get("error"))


def export_otel(store, *, service_name: str = "agenttrace",
                anchors=None) -> dict:
    """Export a store as an OTLP/JSON ExportTraceServiceRequest dict.

    ``store`` is a store path (str/Path) or a loaded list of stored
    events; see the module docstring for the convention. The chain is
    verified first and the verdict rides on every root span as
    ``agenttrace.verified``. ``anchors`` is an anchor-log path, a list
    of anchor entries, or None.
    """
    events, chain_ok = _load(store)
    anchor_entries = _load_anchors(anchors)
    hash_at_seq = {e["seq"]: e["hash"] for e in events}

    # Group by trace, first-appearance order; events stay in seq order.
    traces: dict[str, list[dict]] = {}
    for event in sorted(events, key=lambda e: e["seq"]):
        traces.setdefault(event["trace_id"], []).append(event)

    spans: list[dict] = []
    for trace_id, trace_events in traces.items():
        otlp_trace = _trace_id(trace_id)
        root_id = _span_id(trace_id, 0)
        first, last = trace_events[0], trace_events[-1]
        agent = first.get("agent", "unknown")
        root_pairs = [
            ("gen_ai.operation.name", _attr_str("invoke_agent")),
            ("gen_ai.agent.name", _attr_str(agent)),
            ("agenttrace.verified", _attr_bool(chain_ok)),
            ("agenttrace.trace_id", _attr_str(trace_id)),
            ("agenttrace.head_hash", _attr_str(last["hash"])),
        ] + _chain_attrs(last)
        anchor = _covering_anchor(anchor_entries, trace_id,
                                  hash_at_seq, len(events))
        if anchor is not None:
            root_pairs += [
                ("agenttrace.anchor.head", _attr_str(anchor["head"])),
                ("agenttrace.anchor.key_id",
                 _attr_str(str(anchor.get("key_id", "")))),
                ("agenttrace.anchor.event_count",
                 _attr_int(anchor["event_count"])),
            ]
        root = {
            "traceId": otlp_trace,
            "spanId": root_id,
            "name": f"invoke_agent {agent}",
            "kind": 1,
            "startTimeUnixNano": str(_ts_nanos(first["ts"])),
            "endTimeUnixNano": str(_ts_nanos(last["ts"])),
            "attributes": _attrs(root_pairs),
        }
        if any(_is_failed(e) for e in trace_events):
            root["status"] = {"code": 2,
                              "message": "trace contains failed events"}
        spans.append(root)
        for event in trace_events:
            pairs = _chain_attrs(event) + [
                ("agenttrace.event.type", _attr_str(event["type"])),
                ("agenttrace.source", _attr_str(event.get("source", ""))),
            ]
            if event["type"] in TOOL_TYPES:
                tool = _tool_name(event)
                name = f"execute_tool {tool}"
                pairs += [
                    ("gen_ai.operation.name", _attr_str("execute_tool")),
                    ("gen_ai.tool.name", _attr_str(tool)),
                    ("gen_ai.agent.name", _attr_str(agent)),
                ]
            else:
                name = event["type"]
                pairs.append(("gen_ai.agent.name", _attr_str(agent)))
            nanos = str(_ts_nanos(event["ts"]))
            span = {
                "traceId": otlp_trace,
                "spanId": _span_id(trace_id, event["seq"]),
                "parentSpanId": root_id,
                "name": name,
                "kind": 1,
                "startTimeUnixNano": nanos,
                "endTimeUnixNano": nanos,
                "attributes": _attrs(pairs),
            }
            if _is_failed(event):
                span["status"] = {"code": 2, "message": "event failed"}
            spans.append(span)

    return {
        "resourceSpans": [{
            "resource": {"attributes": _attrs([
                ("service.name", _attr_str(service_name)),
            ])},
            "scopeSpans": [{
                "scope": {"name": "agenttrace.otel",
                          "version": GEN_AI_SEMCONV_VERSION},
                "spans": spans,
            }],
        }],
    }


def write_otel(store, out_path, **kw) -> dict:
    """Export and write the OTLP/JSON document; return a summary dict
    ``{traces, spans, verified}``. Output is deterministic: sorted
    keys, fixed indentation, no wall-clock fields anywhere."""
    doc = export_otel(store, **kw)
    spans = doc["resourceSpans"][0]["scopeSpans"][0]["spans"]
    verified = False
    traces = 0
    for span in spans:
        if "parentSpanId" not in span:
            traces += 1
            for attr in span["attributes"]:
                if attr["key"] == "agenttrace.verified":
                    verified = bool(attr["value"].get("boolValue"))
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, sort_keys=True, indent=2) + "\n",
                   encoding="utf-8")
    return {"traces": traces, "spans": len(spans), "verified": verified}
