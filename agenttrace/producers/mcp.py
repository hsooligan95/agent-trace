"""MCP producer: MCPRecorder.

Converts a Model Context Protocol (MCP) JSON-RPC transcript into
schema-v1 AgentTrace events appended to a configured store, so an MCP
client session lands in the same tamper-evident, hash-chained record
as every other AgentTrace producer.

The producer is pure dict processing: a transcript is a sequence of
JSON-RPC messages (requests, notifications, responses) between an MCP
client and server, and this module imports NO MCP SDK -- it works on
the message dicts directly and imports cleanly in environments with
no MCP packages installed.

Pairing model: a ``tools/call`` is only a completed fact when its
response arrives, so requests are buffered by JSON-RPC ``id`` and ONE
event (type ``tool_call``) is appended per call when the matching
response lands, carrying the tool name, the (scrubbed) arguments, the
result content or the JSON-RPC error, and the ``isError`` flag.
Requests still unanswered when the recorder is closed are appended by
``close()`` with outcome ``"no_response"`` -- a call the client made
and never heard back on is itself audit-relevant. Every other method
(``tools/list``, ``ping``, notifications, ...) is ignored, except
``initialize``: the client identity from the request params and the
server identity (``serverInfo``) from the response result are
remembered and stamped onto later events from the same session.

Correlation (MCP SEP-414): when a request's ``params._meta`` carries
a W3C ``traceparent``, it is preserved verbatim in the payload and
its trace-id portion becomes the event's ``trace_id`` -- the
producer-emitted correlation, never an invented one. Calls without a
traceparent share one trace_id per recorder instance (generated at
construction, or an explicit ``trace_id=`` argument), mirroring the
CrewAI producer's one-listener-one-trace convention.

Redaction: the capture scrubber (``agenttrace.redact``) operates on
whole events, which fits this producer cleanly -- tool arguments and
results live in the event payload, so each event is passed through
``redact_event`` before it is appended (``store.append_events`` then
re-applies it idempotently, as for every producer).
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..redact import redact_event
from ..schema import new_event
from ..store import append_events

SOURCE = "mcp"

# Truncation bounds, matching the other producers: long enough to
# identify the content in an audit, short enough that a pathological
# tool result cannot bloat the store.
MAX_TEXT = 2000
MAX_ITEMS = 50


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _truncate_text(text: str) -> str:
    if len(text) <= MAX_TEXT:
        return text
    return text[:MAX_TEXT] + f"...[truncated {len(text) - MAX_TEXT} chars]"


def _serialize(value: Any, _depth: int = 0) -> Any:
    """Convert a JSON-RPC message fragment to a JSON-safe value."""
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
    if isinstance(value, BaseException):
        return {"error_type": type(value).__name__,
                "message": _truncate_text(str(value))}
    return _truncate_text(repr(value))


def _traceparent_trace_id(traceparent: Any) -> str | None:
    """Trace-id portion of a W3C traceparent, or None if malformed.

    Format: ``<version>-<32-hex trace-id>-<16-hex parent-id>-<flags>``.
    """
    if not isinstance(traceparent, str):
        return None
    parts = traceparent.split("-")
    if len(parts) != 4 or len(parts[1]) != 32:
        return None
    try:
        int(parts[1], 16)
    except ValueError:
        return None
    return parts[1]


class MCPRecorder:
    """Record MCP ``tools/call`` exchanges from a JSON-RPC transcript.

    Parameters:
        store: path of the hash-chained store JSONL (the other
            producers' ``store_path``). Falls back to the
            ``AGENTTRACE_STORE`` environment variable. With neither
            set, events are collected in ``self.events`` only.
        source / agent: producer / actor names on every event.
        trace_id: trace for calls carrying no ``_meta`` traceparent;
            generated once at construction when not given.
        instance: optional producing-process instance name.

    Feed messages with :meth:`handle` (returns the appended event for
    a completed call, else None), then call :meth:`close` to flush
    unanswered calls as ``no_response`` events.
    """

    def __init__(self, store: str | Path | None = None, *,
                 source: str = SOURCE, agent: str = "mcp-client",
                 trace_id: str | None = None,
                 instance: str | None = None,
                 store_path: str | Path | None = None) -> None:
        chosen = store if store is not None else store_path
        self.store_path = (str(chosen) if chosen is not None
                           else os.environ.get("AGENTTRACE_STORE"))
        self.source = source
        self.agent = agent
        self.trace_id = trace_id or f"trace-{uuid.uuid4().hex}"
        self.instance = instance
        self.events: list[dict] = []
        # JSON-RPC id -> buffered tools/call request facts.
        self._pending: dict[Any, dict] = {}
        # JSON-RPC ids of initialize requests awaiting their response.
        self._init_ids: set[Any] = set()
        self._client_info: dict | None = None
        self._server_info: dict | None = None
        self._protocol_version: str | None = None
        self._closed = False

    # -- recording ---------------------------------------------------

    def _record(self, call: dict, *, outcome: str,
                result: Any = None, error: Any = None,
                is_error: bool | None = None,
                response_meta: Any = None) -> dict:
        payload: dict[str, Any] = {
            "name": call["name"],
            "tool": call["name"],
            "arguments": call["arguments"],
            "request_id": call["request_id"],
            "outcome": outcome,
        }
        if is_error is not None:
            payload["is_error"] = is_error
        if result is not None:
            payload["result"] = result
        if error is not None:
            payload["error"] = error
        traceparent = call.get("traceparent")
        if traceparent is None and isinstance(response_meta, dict):
            traceparent = response_meta.get("traceparent")
        if traceparent is not None:
            payload["traceparent"] = traceparent
        if self._server_info is not None:
            payload["server"] = self._server_info
        if self._client_info is not None:
            payload["client"] = self._client_info
        if self._protocol_version is not None:
            payload["protocol_version"] = self._protocol_version
        event = new_event(
            trace_id=(_traceparent_trace_id(traceparent)
                      or self.trace_id),
            ts=_now(),
            source=self.source,
            agent=self.agent,
            type="tool_call",
            payload=_serialize(payload),
            instance=self.instance,
        )
        # Capture scrubber: arguments/results sit in the payload, so
        # the whole-event redactor covers them (see module docstring).
        event = redact_event(event)
        self.events.append(event)
        if self.store_path:
            append_events(self.store_path, [event])
        return event

    # -- message handling ---------------------------------------------

    def handle(self, message: dict) -> dict | None:
        """Feed one JSON-RPC message.

        Returns the appended event when a ``tools/call`` response
        completes a buffered request; None for everything else
        (requests, notifications, other methods, responses to other
        methods, and malformed messages, which are skipped).
        """
        if not isinstance(message, dict):
            return None
        method = message.get("method")
        if isinstance(method, str):
            # Request or notification.
            if method == "initialize":
                self._note_initialize_request(message)
            elif method == "tools/call" and "id" in message:
                self._buffer_tool_call(message)
            return None
        # Response: carries an id and a result or an error, no method.
        if "id" not in message or ("result" not in message
                                   and "error" not in message):
            return None
        msg_id = message.get("id")
        if not isinstance(msg_id, (str, int, float, bool, type(None))):
            return None  # unhashable id: cannot pair it, skip
        if msg_id in self._init_ids:
            self._init_ids.discard(msg_id)
            self._note_initialize_response(message)
            return None
        call = self._pending.pop(msg_id, None)
        if call is None:
            return None
        return self._complete(call, message)

    def _note_initialize_request(self, message: dict) -> None:
        if isinstance(message.get("id"), (str, int, float, bool,
                                          type(None))):
            self._init_ids.add(message["id"])
        params = message.get("params")
        if not isinstance(params, dict):
            return
        client_info = params.get("clientInfo")
        if isinstance(client_info, dict):
            self._client_info = _serialize(client_info)
        version = params.get("protocolVersion")
        if isinstance(version, str):
            self._protocol_version = version

    def _note_initialize_response(self, message: dict) -> None:
        result = message.get("result")
        if not isinstance(result, dict):
            return
        server_info = result.get("serverInfo")
        if isinstance(server_info, dict):
            self._server_info = _serialize(server_info)
        version = result.get("protocolVersion")
        if isinstance(version, str):
            self._protocol_version = version

    def _buffer_tool_call(self, message: dict) -> None:
        if not isinstance(message["id"], (str, int, float, bool,
                                          type(None))):
            return  # unhashable id: cannot pair a response, skip
        params = message.get("params")
        if not isinstance(params, dict):
            return
        name = params.get("name")
        if not isinstance(name, str) or not name:
            return
        meta = params.get("_meta")
        traceparent = (meta.get("traceparent")
                       if isinstance(meta, dict) else None)
        self._pending[message["id"]] = {
            "name": name,
            "arguments": params.get("arguments") or {},
            "request_id": message["id"],
            "traceparent": traceparent,
        }

    def _complete(self, call: dict, message: dict) -> dict:
        error = message.get("error")
        if isinstance(error, dict):
            return self._record(call, outcome="error", error=error,
                                is_error=True)
        result = message.get("result")
        is_error = bool(result.get("isError")) if isinstance(result, dict) else False
        response_meta = (result.get("_meta")
                         if isinstance(result, dict) else None)
        return self._record(
            call,
            outcome="error" if is_error else "success",
            result=result,
            is_error=is_error,
            response_meta=response_meta,
        )

    def close(self) -> list[dict]:
        """Append ``no_response`` events for unanswered calls.

        Returns the events this call appended (empty on a second
        close, or when every request was answered).
        """
        if self._closed:
            return []
        self._closed = True
        appended = []
        for call in self._pending.values():
            appended.append(self._record(call, outcome="no_response"))
        self._pending.clear()
        return appended


def _load_transcript_messages(path: str | Path) -> list:
    """Parse a transcript file into a list of raw messages.

    Accepts a single JSON array, a single JSON object, or JSONL (one
    JSON value per line). Malformed JSONL lines are skipped.
    """
    text = Path(path).read_text(encoding="utf-8")
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = None
    if isinstance(parsed, list):
        return parsed
    if isinstance(parsed, dict):
        return [parsed]
    messages = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            messages.append(json.loads(line))
        except ValueError:
            continue  # malformed line: skip, never crash the ingest
    return messages


def ingest_mcp_transcript(store: str | Path | None, path: str | Path, *,
                          source: str = SOURCE,
                          agent: str = "mcp-client") -> list[dict]:
    """Ingest an MCP transcript file into a store.

    Feeds every message in ``path`` (JSONL or a single JSON array)
    through an :class:`MCPRecorder` bound to ``store``, closes it
    (flushing unanswered calls as ``no_response`` events), and
    returns the appended events.
    """
    recorder = MCPRecorder(store, source=source, agent=agent)
    for message in _load_transcript_messages(path):
        recorder.handle(message)
    recorder.close()
    return recorder.events
