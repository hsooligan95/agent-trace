"""LangChain producer: AgentTraceCallbackHandler.

A LangChain callback handler that converts every callback into a
schema-v1 AgentTrace event appended to a configured store path, so a
LangChain / LangGraph run lands in the same tamper-evident,
hash-chained record as every other AgentTrace producer.

Defensive import: this module imports cleanly WITHOUT langchain
installed. ``BaseCallbackHandler`` is imported in a try/except and a
plain-object base is used as fallback; type hints are lazy (string
annotations / ``from __future__ import annotations``). With the
fallback base the handler is still fully usable -- LangChain only
requires the callback *methods* to exist, and tests / other hosts can
drive those methods directly.

Identity / correlation (producer conventions, see ingest.py):
LangChain itself emits the correlation -- every callback carries a
``run_id`` (this span) and a ``parent_run_id`` (its parent span, or
None at the root). This handler preserves exactly that and nothing
more:

- ``trace_id`` is the run_id of the ROOT run (the ancestor whose
  parent_run_id is None), propagated to descendants through a
  run_id -> trace_id map the handler maintains as callbacks arrive.
  If a callback arrives for a parent this handler never saw (e.g. it
  was attached mid-run), the trace_id falls back to that unseen
  parent_run_id -- still producer-emitted identity, never an invented
  correlation. An explicit ``trace_id=`` constructor argument, when
  given, overrides all of this (the caller declares the trace).
- Every payload carries ``run_id`` and ``parent_run_id`` verbatim
  (as strings), so the span tree is recoverable from the record.

Serialized prompts / inputs / outputs go in the payload, converted to
JSON-safe values and truncated (see MAX_TEXT): an audit record needs
the shape and the head of the content, not an unbounded copy of every
prompt ever sent.
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:  # Real base class when LangChain is installed.
    from langchain_core.callbacks import BaseCallbackHandler
except Exception:  # pragma: no cover - exercised when langchain absent
    class BaseCallbackHandler:  # type: ignore[no-redef]
        """Plain-object fallback base (langchain_core not installed)."""

        raise_error = False


from .. import seams as seams_mod
from ..schema import new_event
from ..store import append_events

SOURCE = "langchain"

# Truncation bounds: long enough to identify the content in an audit,
# short enough that a pathological prompt cannot bloat the store.
MAX_TEXT = 2000
MAX_ITEMS = 50


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _truncate_text(text: str) -> str:
    if len(text) <= MAX_TEXT:
        return text
    return text[:MAX_TEXT] + f"...[truncated {len(text) - MAX_TEXT} chars]"


def _serialize(value: Any, _depth: int = 0) -> Any:
    """Convert a LangChain callback argument to a JSON-safe value.

    Handles the shapes LangChain actually passes: UUIDs, datetimes,
    pydantic models (LLMResult, Generation, AgentAction, ...),
    dataclass-like objects, and plain dict/list/scalars. Unknown
    objects fall back to their repr, truncated.
    """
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
    # Pydantic v2 / v1 and dataclass-ish objects.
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


class AgentTraceCallbackHandler(BaseCallbackHandler):
    """LangChain callback handler writing AgentTrace events to a store.

    Parameters:
        store_path: path of the hash-chained store JSONL. Falls back
            to the ``AGENTTRACE_STORE`` environment variable. With
            neither set, events are collected in ``self.events`` only
            (no-op persistence, mirroring agenttrace.emit).
        source: producer name recorded on every event.
        agent: actor name recorded on every event.
        trace_id: explicit trace ID overriding the root-run mapping.
        instance: optional producing-process instance name.
        context: a seams.RunContext when this handler continues a
            run recorded elsewhere (backlog 62). The first event
            recorded is then a run_continued declaration of the
            joint, and the context's trace_id wins over the run
            mapping. When not given, an AGENTTRACE_CONTEXT token in
            the environment is picked up instead -- the subprocess
            carrier.
    """

    def __init__(self, store_path: str | Path | None = None, *,
                 source: str = SOURCE, agent: str | None = None,
                 trace_id: str | None = None,
                 instance: str | None = None,
                 context: "seams_mod.RunContext | None" = None) -> None:
        super().__init__()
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
        self.trace_id_override = trace_id or (
            self.context.trace_id if self.context is not None else None)
        self.instance = instance
        self.events: list[dict] = []
        self._seam_begun = False
        # run_id (str) -> trace_id, built as start callbacks arrive.
        self._trace_by_run: dict[str, str] = {}

    # -- identity ----------------------------------------------------

    def _resolve_trace(self, run_id: Any, parent_run_id: Any) -> str:
        run_key = str(run_id) if run_id is not None else None
        parent_key = str(parent_run_id) if parent_run_id is not None else None
        if self.trace_id_override:
            trace_id = self.trace_id_override
        elif parent_key is None:
            trace_id = run_key or f"trace-{uuid.uuid4().hex[:8]}"
        elif parent_key in self._trace_by_run:
            trace_id = self._trace_by_run[parent_key]
        else:
            # Parent never seen by this handler: the parent_run_id is
            # the closest producer-emitted ancestor identity available.
            trace_id = parent_key
        if run_key is not None:
            self._trace_by_run[run_key] = trace_id
        return trace_id

    # -- recording ---------------------------------------------------

    def _begin_seam(self) -> None:
        """Declare the continuation joint before the first event.

        With a run context, the first recorded event is a
        run_continued naming the exact event this segment continues
        (backlog 62); without one this is a no-op.
        """
        if self.context is None or self._seam_begun:
            return
        self._seam_begun = True
        event = seams_mod.continuation_event(
            context=self.context, source=self.source, agent=self.agent,
            seam=self._seam_kind, instance=self.instance)
        self.events.append(event)
        if self.store_path:
            append_events(self.store_path, [event])

    def _record(self, type: str, run_id: Any, parent_run_id: Any,
                payload: dict) -> dict:
        self._begin_seam()
        payload = {
            "run_id": str(run_id) if run_id is not None else None,
            "parent_run_id": (str(parent_run_id)
                              if parent_run_id is not None else None),
            **payload,
        }
        event = new_event(
            trace_id=self._resolve_trace(run_id, parent_run_id),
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

    @staticmethod
    def _base_payload(serialized: Any = None, *, name: str | None = None,
                      tags: Any = None, metadata: Any = None,
                      extra: dict | None = None) -> dict:
        payload: dict[str, Any] = {}
        if serialized is not None:
            payload["serialized"] = serialized
        if name is not None:
            payload["name"] = name
        if tags:
            payload["tags"] = tags
        if metadata:
            payload["metadata"] = metadata
        if extra:
            payload.update(extra)
        return payload

    # -- LLM callbacks -----------------------------------------------

    def on_llm_start(self, serialized: dict, prompts: list, *,
                     run_id: Any = None, parent_run_id: Any = None,
                     tags: Any = None, metadata: Any = None,
                     **kwargs: Any) -> None:
        self._record("llm_start", run_id, parent_run_id,
                     self._base_payload(serialized, tags=tags,
                                        metadata=metadata,
                                        extra={"prompts": prompts}))

    def on_llm_end(self, response: Any, *, run_id: Any = None,
                   parent_run_id: Any = None, **kwargs: Any) -> None:
        self._record("llm_end", run_id, parent_run_id,
                     {"response": response})

    def on_llm_error(self, error: BaseException, *, run_id: Any = None,
                     parent_run_id: Any = None, **kwargs: Any) -> None:
        self._record("llm_error", run_id, parent_run_id,
                     {"error": error})

    # -- Chat model callbacks (same record shape as LLM) --------------

    def on_chat_model_start(self, serialized: dict, messages: list, *,
                            run_id: Any = None, parent_run_id: Any = None,
                            tags: Any = None, metadata: Any = None,
                            **kwargs: Any) -> None:
        self._record("llm_start", run_id, parent_run_id,
                     self._base_payload(serialized, tags=tags,
                                        metadata=metadata,
                                        extra={"messages": messages}))

    # -- Tool callbacks ------------------------------------------------

    def on_tool_start(self, serialized: dict, input_str: str, *,
                      run_id: Any = None, parent_run_id: Any = None,
                      tags: Any = None, metadata: Any = None,
                      inputs: Any = None, **kwargs: Any) -> None:
        extra: dict[str, Any] = {"input": input_str}
        if inputs is not None:
            extra["inputs"] = inputs
        name = serialized.get("name") if isinstance(serialized, dict) else None
        self._record("tool_start", run_id, parent_run_id,
                     self._base_payload(serialized, name=name, tags=tags,
                                        metadata=metadata, extra=extra))

    def on_tool_end(self, output: Any, *, run_id: Any = None,
                    parent_run_id: Any = None, **kwargs: Any) -> None:
        self._record("tool_end", run_id, parent_run_id,
                     {"output": output})

    def on_tool_error(self, error: BaseException, *, run_id: Any = None,
                      parent_run_id: Any = None, **kwargs: Any) -> None:
        self._record("tool_error", run_id, parent_run_id,
                     {"error": error})

    # -- Chain callbacks -----------------------------------------------

    def on_chain_start(self, serialized: dict, inputs: Any, *,
                       run_id: Any = None, parent_run_id: Any = None,
                       tags: Any = None, metadata: Any = None,
                       **kwargs: Any) -> None:
        name = serialized.get("name") if isinstance(serialized, dict) else None
        self._record("chain_start", run_id, parent_run_id,
                     self._base_payload(serialized, name=name, tags=tags,
                                        metadata=metadata,
                                        extra={"inputs": inputs}))

    def on_chain_end(self, outputs: Any, *, run_id: Any = None,
                     parent_run_id: Any = None, **kwargs: Any) -> None:
        self._record("chain_end", run_id, parent_run_id,
                     {"outputs": outputs})

    def on_chain_error(self, error: BaseException, *, run_id: Any = None,
                       parent_run_id: Any = None, **kwargs: Any) -> None:
        self._record("chain_error", run_id, parent_run_id,
                     {"error": error})

    # -- Agent callbacks -------------------------------------------------

    def on_agent_action(self, action: Any, *, run_id: Any = None,
                        parent_run_id: Any = None, **kwargs: Any) -> None:
        self._record("agent_action", run_id, parent_run_id,
                     {"action": action})

    def on_agent_finish(self, finish: Any, *, run_id: Any = None,
                        parent_run_id: Any = None, **kwargs: Any) -> None:
        self._record("agent_finish", run_id, parent_run_id,
                     {"finish": finish})
