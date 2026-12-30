"""CrewAI producer: AgentTraceCrewListener.

CrewAI's documented extension points are plain callables, not a
handler class:

- ``Crew(step_callback=...)`` -- called after every agent step with
  the step's output (an AgentAction / AgentFinish-shaped object, or a
  plain value).
- ``Crew(task_callback=...)`` / ``Task(callback=...)`` -- called when
  a task completes with a ``TaskOutput`` (description, expected_output,
  summary, raw, agent, output_format, ...).

``AgentTraceCrewListener`` fits both: pass ``listener.step_callback``
as a crew's step_callback and ``listener.task_callback`` as its
task_callback (or pass the listener itself -- it is callable and
routes to step_callback). Each invocation becomes a schema-v1
AgentTrace event appended to a configured store path.

Defensive import: this module imports cleanly WITHOUT crewai
installed -- nothing from crewai is imported at all. CrewAI passes
plain objects/dicts to its callbacks, and this listener reads fields
by attribute-or-key, so it works with the real TaskOutput /
AgentAction objects, with dicts, and with test doubles alike.

Identity / correlation (producer conventions, see ingest.py):
CrewAI's step/task callbacks do NOT emit run IDs or parent linkage,
so this listener invents none: every event from one listener instance
carries one trace_id -- an explicit ``trace_id=`` argument when given,
otherwise a single ID generated at listener construction (one
listener per crew run is the intended use). Any identity the callback
argument itself carries (e.g. an ``id`` attribute) is preserved in the
payload verbatim; no parent/child correlation is inferred.
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .. import seams as seams_mod
from ..schema import new_event
from ..store import append_events

SOURCE = "crewai"

MAX_TEXT = 2000
MAX_ITEMS = 50

# Fields read off a step output (AgentAction / AgentFinish shapes) and
# a task output (TaskOutput shape), when present.
_STEP_FIELDS = ("text", "result", "thought", "tool", "tool_input",
                "log", "return_values", "output")
_TASK_FIELDS = ("description", "expected_output", "summary", "raw",
                "agent", "output_format", "task_id", "id", "name")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _truncate_text(text: str) -> str:
    if len(text) <= MAX_TEXT:
        return text
    return text[:MAX_TEXT] + f"...[truncated {len(text) - MAX_TEXT} chars]"


def _serialize(value: Any, _depth: int = 0) -> Any:
    """Convert a CrewAI callback argument to a JSON-safe value."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return _truncate_text(value)
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if _depth > 6:
        return _truncate_text(repr(value))
    if isinstance(value, dict):
        return {str(k): _serialize(v, _depth + 1)
                for k, v in list(value.items())[:MAX_ITEMS]}
    if isinstance(value, (list, tuple)):
        items = [_serialize(v, _depth + 1) for v in list(value)[:MAX_ITEMS]]
        if len(value) > MAX_ITEMS:
            items.append(f"...[truncated {len(value) - MAX_ITEMS} items]")
        return items
    for attr in ("model_dump", "dict"):
        method = getattr(value, attr, None)
        if callable(method):
            try:
                return _serialize(method(), _depth + 1)
            except Exception:
                pass
    if isinstance(value, BaseException):
        return {"error_type": type(value).__name__,
                "message": _truncate_text(str(value))}
    if hasattr(value, "__dict__"):
        return _serialize(vars(value), _depth + 1)
    return _truncate_text(repr(value))


def _extract(obj: Any, fields: tuple[str, ...]) -> dict:
    """Read the known fields off a dict or object; missing -> omitted."""
    out: dict[str, Any] = {}
    for field in fields:
        if isinstance(obj, dict):
            if field in obj and obj[field] is not None:
                out[field] = obj[field]
        else:
            value = getattr(obj, field, None)
            if value is not None:
                out[field] = value
    return out


class AgentTraceCrewListener:
    """CrewAI step/task callback listener writing AgentTrace events.

    Parameters:
        store_path: path of the hash-chained store JSONL. Falls back
            to the ``AGENTTRACE_STORE`` environment variable. With
            neither set, events are collected in ``self.events`` only.
        source / agent: producer / actor names on every event.
        trace_id: trace for this listener's run; generated once at
            construction when not given (CrewAI callbacks emit no
            trace identity of their own -- see module docstring).
        instance: optional producing-process instance name.
        context: a seams.RunContext when this listener continues a
            run recorded elsewhere (backlog 62). The first event
            recorded is then a run_continued declaration of the
            joint, and the context's trace_id becomes the run's.
            When not given, an AGENTTRACE_CONTEXT token in the
            environment is picked up instead -- the subprocess
            carrier.
    """

    def __init__(self, store_path: str | Path | None = None, *,
                 source: str = SOURCE, agent: str | None = None,
                 trace_id: str | None = None,
                 instance: str | None = None,
                 context: "seams_mod.RunContext | None" = None) -> None:
        self.store_path = (str(store_path) if store_path is not None
                           else os.environ.get("AGENTTRACE_STORE"))
        self.source = source
        self.agent = agent or source
        self.context = context
        if self.context is None:
            self.context = seams_mod.context_from_env()
            self._seam_kind = "subprocess"
        else:
            self._seam_kind = "framework"
        self.trace_id = trace_id or (
            self.context.trace_id if self.context is not None
            else f"trace-{uuid.uuid4().hex}")
        self.instance = instance
        self.events: list[dict] = []
        self._seam_begun = False

    # -- recording ---------------------------------------------------

    def _begin_seam(self) -> None:
        """Declare the continuation joint before the first event."""
        if self.context is None or self._seam_begun:
            return
        self._seam_begun = True
        event = seams_mod.continuation_event(
            context=self.context, source=self.source, agent=self.agent,
            seam=self._seam_kind, instance=self.instance)
        self.events.append(event)
        if self.store_path:
            append_events(self.store_path, [event])

    def _record(self, type: str, payload: dict) -> dict:
        self._begin_seam()
        event = new_event(
            trace_id=self.trace_id,
            ts=_now(),
            source=self.source,
            agent=self.agent,
            type=type,
            payload=_serialize(payload),
            instance=self.instance,
        )
        self.events.append(event)
        if self.store_path:
            append_events(self.store_path, [event])
        return event

    # -- CrewAI extension points --------------------------------------

    def step_callback(self, step: Any) -> dict:
        """Pass as ``Crew(step_callback=listener.step_callback)``.

        CrewAI calls this after each agent step with the step output
        (AgentAction / AgentFinish-shaped). The full argument is kept
        under ``step`` alongside the extracted known fields.
        """
        payload = _extract(step, _STEP_FIELDS)
        payload["callback"] = "step_callback"
        payload["step"] = step
        return self._record("agent_step", payload)

    def task_callback(self, task_output: Any) -> dict:
        """Pass as ``Crew(task_callback=...)`` or ``Task(callback=...)``.

        CrewAI calls this when a task completes, with a TaskOutput.
        The agent name the producer emitted, when present, is also
        preserved in the payload (the event's ``agent`` field stays
        the configured listener agent).
        """
        payload = _extract(task_output, _TASK_FIELDS)
        payload["callback"] = "task_callback"
        payload["task_output"] = task_output
        return self._record("task_complete", payload)

    def on_error(self, error: BaseException, *,
                 context: Any = None) -> dict:
        """Record a crew/task/agent failure as an error event.

        CrewAI has no documented error callback; crews that wrap
        kickoff in their own error handling can call this so the
        failure lands in the same record instead of being lost.
        """
        payload: dict[str, Any] = {"callback": "on_error", "error": error}
        if context is not None:
            payload["context"] = context
        return self._record("crew_error", payload)

    # A listener instance is itself usable as a step_callback.
    __call__ = step_callback
