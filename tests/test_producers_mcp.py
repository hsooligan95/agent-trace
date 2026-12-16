"""Contract tests for the MCP producer (agenttrace.producers.mcp).

The fixture (tests/fixtures/mcp-transcript.jsonl) is shaped from the
official MCP specification's example message shapes: an initialize
handshake carrying serverInfo, a tools/list exchange, two tools/call
request/response pairs (one success, one JSON-RPC error), and one
tools/call that is never answered. No MCP SDK is installed in the
test environment, which is itself part of the contract: the producer
is pure dict processing and must import and work without one.

Assertions mirror tests/test_producers_frameworks.py: events validate
against the store schema, the hash chain verifies, producer-emitted
correlation (the SEP-414 ``_meta`` traceparent) is preserved, and an
unanswered call lands as a ``no_response`` event on close.
"""

import json
from pathlib import Path

from agenttrace import store
from agenttrace.producers.mcp import MCPRecorder, ingest_mcp_transcript
from agenttrace.schema import validate_event

FIXTURES = Path(__file__).resolve().parent / "fixtures"
TRANSCRIPT = FIXTURES / "mcp-transcript.jsonl"

TRACEPARENT = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"


def _assert_all_valid(events):
    assert events, "producer produced no events"
    for event in events:
        validate_event(event, stored=True)


def test_fixture_ingest_yields_tool_call_events(tmp_path):
    path = tmp_path / "store.jsonl"
    appended = ingest_mcp_transcript(path, TRANSCRIPT)
    events = store.load_events(path)
    _assert_all_valid(events)
    # Two answered calls + one flushed on close; initialize and
    # tools/list produce no events.
    assert len(events) == len(appended) == 3
    assert all(e["type"] == "tool_call" for e in events)
    assert all(e["kind"] == "event" for e in events)
    assert all(e["source"] == "mcp" for e in events)
    assert all(e["agent"] == "mcp-client" for e in events)
    assert [e["payload"]["name"] for e in events] == [
        "get_weather", "get_weather", "slow_lookup"]
    result = store.verify(path)
    assert result.ok and result.count == len(events)


def test_success_call_carries_arguments_and_result(tmp_path):
    path = tmp_path / "store.jsonl"
    ingest_mcp_transcript(path, TRANSCRIPT)
    event = store.load_events(path)[0]
    payload = event["payload"]
    assert payload["arguments"] == {"location": "New York"}
    assert payload["outcome"] == "success"
    assert payload["is_error"] is False
    content = payload["result"]["content"]
    assert content[0]["type"] == "text"
    assert "New York" in content[0]["text"]
    # Server/client identity from the initialize handshake.
    assert payload["server"] == {"name": "ExampleServer",
                                  "version": "1.0.0"}
    assert payload["client"] == {"name": "ExampleClient",
                                  "version": "1.0.0"}
    assert payload["protocol_version"] == "2025-06-18"


def test_jsonrpc_error_is_captured(tmp_path):
    path = tmp_path / "store.jsonl"
    ingest_mcp_transcript(path, TRANSCRIPT)
    event = store.load_events(path)[1]
    payload = event["payload"]
    assert payload["arguments"] == {"location": "Atlantis"}
    assert payload["outcome"] == "error"
    assert payload["is_error"] is True
    assert payload["error"]["code"] == -32602
    assert "unknown location" in payload["error"]["message"]
    assert "result" not in payload
    assert store.verify(path).ok


def test_unanswered_call_flushes_as_no_response_on_close(tmp_path):
    path = tmp_path / "store.jsonl"
    appended = ingest_mcp_transcript(path, TRANSCRIPT)
    event = store.load_events(path)[2]
    assert event["payload"]["name"] == "slow_lookup"
    assert event["payload"]["arguments"] == {"key": "record-1234"}
    assert event["payload"]["outcome"] == "no_response"
    assert "result" not in event["payload"]
    assert "error" not in event["payload"]
    assert appended[2]["payload"]["outcome"] == "no_response"


def test_traceparent_preserved_and_drives_trace_id(tmp_path):
    path = tmp_path / "store.jsonl"
    ingest_mcp_transcript(path, TRANSCRIPT)
    events = store.load_events(path)
    traced = events[0]
    assert traced["payload"]["traceparent"] == TRACEPARENT
    assert traced["trace_id"] == TRACE_ID
    # Calls without a traceparent share the recorder's own trace.
    assert events[1]["trace_id"] == events[2]["trace_id"]
    assert events[1]["trace_id"] != TRACE_ID


def test_handle_returns_none_for_non_tool_call_messages():
    recorder = MCPRecorder()  # no store: in-memory only
    assert recorder.handle({"jsonrpc": "2.0", "id": 1,
                            "method": "initialize",
                            "params": {"clientInfo": {"name": "C"}}}) is None
    assert recorder.handle({"jsonrpc": "2.0", "id": 1,
                            "result": {"serverInfo": {"name": "S"}}}) is None
    assert recorder.handle({"jsonrpc": "2.0", "id": 2,
                            "method": "tools/list", "params": {}}) is None
    assert recorder.handle({"jsonrpc": "2.0", "id": 2,
                            "result": {"tools": []}}) is None
    assert recorder.handle({"jsonrpc": "2.0",
                            "method": "notifications/initialized"}) is None
    assert recorder.events == []
    request = {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
               "params": {"name": "ping_tool", "arguments": {}}}
    assert recorder.handle(request) is None  # buffered, not yet a fact
    event = recorder.handle({"jsonrpc": "2.0", "id": 3,
                             "result": {"content": [], "isError": False}})
    assert event is not None
    assert event["type"] == "tool_call"
    assert event["payload"]["server"] == {"name": "S"}
    assert recorder.close() == []  # nothing left unanswered


def test_close_is_idempotent():
    recorder = MCPRecorder()
    recorder.handle({"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                     "params": {"name": "orphan", "arguments": {"a": 1}}})
    first = recorder.close()
    assert len(first) == 1
    assert first[0]["payload"]["outcome"] == "no_response"
    assert recorder.close() == []


def test_malformed_messages_and_lines_do_not_crash(tmp_path):
    recorder = MCPRecorder()
    for junk in (None, "text", 42, [], {}, {"method": 5},
                 {"id": [1, 2], "result": {}},
                 {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                  "params": {"arguments": {}}},  # no tool name
                 {"jsonrpc": "2.0", "id": 99, "result": {}}):  # orphan
        assert recorder.handle(junk) is None
    assert recorder.close() == []

    transcript = tmp_path / "messy.jsonl"
    transcript.write_text(
        "this is not json\n"
        "\n"
        '{"jsonrpc": "2.0", "id": 1, "method": "tools/call", '
        '"params": {"name": "echo", "arguments": {"text": "hi"}}}\n'
        '{"broken": \n'
        "42\n"
        '{"jsonrpc": "2.0", "id": 1, "result": '
        '{"content": [{"type": "text", "text": "hi"}], '
        '"isError": false}}\n',
        encoding="utf-8")
    path = tmp_path / "store.jsonl"
    appended = ingest_mcp_transcript(path, transcript)
    assert len(appended) == 1
    assert appended[0]["payload"]["name"] == "echo"
    assert store.verify(path).ok


def test_json_array_transcript(tmp_path):
    messages = [json.loads(line) for line in
                TRANSCRIPT.read_text(encoding="utf-8").splitlines()
                if line.strip()]
    transcript = tmp_path / "transcript.json"
    transcript.write_text(json.dumps(messages), encoding="utf-8")
    path = tmp_path / "store.jsonl"
    appended = ingest_mcp_transcript(path, transcript)
    assert len(appended) == 3
    assert [e["payload"]["outcome"] for e in appended] == [
        "success", "error", "no_response"]
    assert store.verify(path).ok


def test_tool_level_is_error_result_is_an_error_outcome(tmp_path):
    path = tmp_path / "store.jsonl"
    recorder = MCPRecorder(path)
    recorder.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                     "params": {"name": "divide",
                                "arguments": {"a": 1, "b": 0}}})
    event = recorder.handle(
        {"jsonrpc": "2.0", "id": 1,
         "result": {"content": [{"type": "text",
                                 "text": "division by zero"}],
                    "isError": True}})
    assert event["payload"]["outcome"] == "error"
    assert event["payload"]["is_error"] is True
    assert store.verify(path).ok
