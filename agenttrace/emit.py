"""Drop-in AgentTrace emitter -- the plug-and-play entry point.

Copy this ONE file into any project (or import it from an installed
agenttrace package) and call ``emit(...)`` at the points worth
recording. No other integration is required.

Configuration is by environment variable only -- the wrapper
(``agenttrace.run``) sets these for you, so a wrapped project needs
zero code changes at all:

  AGENTTRACE_TRACE_ID   trace this run belongs to (one per run/job)
  AGENTTRACE_SOURCE     producer name, e.g. "music-maker"
  AGENTTRACE_AGENT      actor name (defaults to the source)
  AGENTTRACE_INSTANCE   optional process-instance name
  AGENTTRACE_STORE      path of the hash-chained store JSONL --
                        events are appended (chained + redacted)
                        immediately, when the full package is importable
  AGENTTRACE_DROP       path of a plain JSONL drop file -- events are
                        appended as raw pre-store lines and chained
                        later by ``agenttrace ingest --drop <file>``

With neither STORE nor DROP set, emit() is a no-op returning False:
instrumented code runs identically inside and outside a traced run.
Standalone copies (no agenttrace package importable) always use the
drop file -- AGENTTRACE_DROP, defaulting to ./agenttrace-drop.jsonl
when AGENTTRACE_STORE is set -- because chaining is the store's job,
not the producer's.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def make_event(type: str, payload: dict | None = None, *,
               source: str | None = None, agent: str | None = None,
               kind: str = "event", trace_id: str | None = None,
               instance: str | None = None) -> dict:
    """Build one schema-v1 pre-store event from the environment."""
    source = source or os.environ.get("AGENTTRACE_SOURCE", "unknown")
    event = {
        "schema_version": "1",
        "trace_id": trace_id or os.environ.get("AGENTTRACE_TRACE_ID")
        or f"trace-{uuid.uuid4().hex[:8]}",
        "ts": _now(),
        "source": source,
        "agent": agent or os.environ.get("AGENTTRACE_AGENT") or source,
        "type": type,
        "kind": kind,
        "payload": payload or {},
    }
    instance = instance or os.environ.get("AGENTTRACE_INSTANCE")
    if instance:
        event["instance"] = instance
    return event


def emit(type: str, payload: dict | None = None, **kwargs) -> bool:
    """Record one event. Returns True if it was written somewhere."""
    return _write_event(make_event(type, payload, **kwargs))


def _write_event(event: dict) -> bool:
    store_path = os.environ.get("AGENTTRACE_STORE")
    if store_path:
        try:
            from .store import append_events
        except ImportError:
            try:
                from agenttrace.store import append_events
            except ImportError:
                append_events = None
        if append_events is not None:
            append_events(store_path, [event])
            return True
        # Standalone copy: fall through to the drop file; the store
        # chains the event at ingest time.
    drop_path = os.environ.get("AGENTTRACE_DROP")
    if not drop_path and store_path:
        drop_path = str(Path(store_path).with_suffix(".drop.jsonl"))
    if drop_path:
        path = Path(drop_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="") as fh:
            fh.write(json.dumps(event) + "\n")
        return True
    return False


# ---------------------------------------------------------------------------
# Capture-completeness helpers (ci/CAPTURE_COMPLETENESS_SPEC.md).
#
# Optional: a producer that never calls these simply leaves its runs
# unattested (verify reports NOT ATTESTED, never COMPLETE). A
# producer that does call them declares, in the record itself, where
# capture opened, where it closed and how many events it emitted --
# and, on a restart, that capture was interrupted. The event shapes
# are built by agenttrace.completeness when the full package is
# importable; standalone copies of this file build the identical
# payload inline (drop files carry plain JSON either way).
# ---------------------------------------------------------------------------

def _completeness_event(type_: str, payload: dict, **kwargs) -> bool:
    return _write_event(make_event(type_, payload, **kwargs))


def _run_payload(run_id, expected_event_count=None):
    payload = {"producer": os.environ.get("AGENTTRACE_SOURCE", "unknown"),
               "scope": "run"}
    # run_id defaults to the trace ID at verification time; only a
    # producer running several runs under one trace needs to set it.
    if run_id:
        payload["run_id"] = run_id
    if expected_event_count is not None:
        payload["expected_event_count"] = expected_event_count
    return payload


def emit_run_started(run_id: str | None = None,
                     expected_event_count: int | None = None,
                     **kwargs) -> bool:
    """Declare that capture for this run is opening."""
    try:
        from .completeness import started_event
    except ImportError:
        try:
            from agenttrace.completeness import started_event
        except ImportError:
            started_event = None
    if started_event is not None:
        base = make_event("capture_run_started", {}, **kwargs)
        event = started_event(
            trace_id=base["trace_id"], source=base["source"],
            agent=base["agent"], run_id=run_id,
            expected_event_count=expected_event_count,
            instance=base.get("instance"), ts=base["ts"])
        return _write_event(event)
    return _completeness_event(
        "capture_run_started",
        _run_payload(run_id, expected_event_count), **kwargs)


def emit_run_finished(run_id: str | None = None,
                      expected_event_count: int | None = None,
                      **kwargs) -> bool:
    """Declare that capture for this run closed, with the number of
    events the producer emitted for it (when it knows)."""
    try:
        from .completeness import finished_event
    except ImportError:
        try:
            from agenttrace.completeness import finished_event
        except ImportError:
            finished_event = None
    if finished_event is not None:
        base = make_event("capture_run_finished", {}, **kwargs)
        event = finished_event(
            trace_id=base["trace_id"], source=base["source"],
            agent=base["agent"], run_id=run_id,
            expected_event_count=expected_event_count,
            instance=base.get("instance"), ts=base["ts"])
        return _write_event(event)
    return _completeness_event(
        "capture_run_finished",
        _run_payload(run_id, expected_event_count), **kwargs)


def emit_gap(run_id: str | None = None, last_seq_before=None,
             first_seq_after=None, reason: str = "unknown",
             **kwargs) -> bool:
    """Declare that capture was interrupted (restart / resume).

    ``last_seq_before`` / ``first_seq_after`` are the producer's own
    sequence positions within the run; ``reason`` is "unknown" when
    the producer does not know why capture stopped.
    """
    payload = _run_payload(run_id)
    payload.update({"last_seq_before": last_seq_before,
                    "first_seq_after": first_seq_after,
                    "reason": reason or "unknown"})
    try:
        from .completeness import gap_event
    except ImportError:
        try:
            from agenttrace.completeness import gap_event
        except ImportError:
            gap_event = None
    if gap_event is not None:
        base = make_event("capture_gap", {}, **kwargs)
        event = gap_event(
            trace_id=base["trace_id"], source=base["source"],
            agent=base["agent"], run_id=run_id,
            last_seq_before=last_seq_before,
            first_seq_after=first_seq_after, reason=reason,
            instance=base.get("instance"), ts=base["ts"])
        return _write_event(event)
    return _completeness_event("capture_gap", payload, **kwargs)
