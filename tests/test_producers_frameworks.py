"""Contract tests for the framework integration producers.

The LangChain and CrewAI producers are replayed from captured-shape
fixtures (tests/fixtures/*-runs.json: the frameworks' documented
callback argument shapes -- serialized dicts, run_id UUIDs,
inputs/outputs). Neither framework is installed in the test
environment, which is itself part of the contract: both producer
modules must import and work without their framework present.

Assertions mirror tests/test_ingest.py: events validate against the
store schema, the hash chain verifies, producer-emitted correlation
(parent_run_id -> parent linkage) is preserved, and an error callback
produces an error event.
"""

import json
import uuid
from pathlib import Path

from agenttrace import store
from agenttrace.producers.crewai import AgentTraceCrewListener
from agenttrace.producers.langchain import MAX_TEXT, AgentTraceCallbackHandler
from agenttrace.schema import validate_event

FIXTURES = Path(__file__).resolve().parent / "fixtures"

ROOT_RUN = "11111111-1111-4111-8111-111111111111"
LLM_RUN = "22222222-2222-4222-8222-222222222222"
TOOL_RUN = "33333333-3333-4333-8333-333333333333"


def _load(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _replay_langchain(handler):
    """Drive the handler with the fixture's documented callback shapes.

    run_id / parent_run_id arrive as UUID objects in the real
    framework, and error callbacks receive real exception objects;
    the fixture stores strings / plain dicts, so convert both here.
    """
    fixture = _load("langchain-runs.json")
    for call in fixture["callbacks"]:
        kwargs = {k: v for k, v in call.items() if k != "method"}
        for key in ("run_id", "parent_run_id"):
            if kwargs.get(key) is not None:
                kwargs[key] = uuid.UUID(kwargs[key])
        if "error" in kwargs:
            err = kwargs["error"]
            kwargs["error"] = ValueError(err["message"])
        getattr(handler, call["method"])(**kwargs)
    return fixture


def _replay_crewai(listener):
    fixture = _load("crewai-runs.json")
    for call in fixture["callbacks"]:
        if call["kind"] == "step_callback":
            listener.step_callback(call["step"])
        elif call["kind"] == "task_callback":
            listener.task_callback(call["task_output"])
        else:  # pragma: no cover - fixture shape guard
            raise AssertionError(f"unknown crewai callback kind {call['kind']}")
    return fixture


def _assert_all_valid(events):
    assert events, "producer produced no events"
    for event in events:
        validate_event(event, stored=True)


# -------------------------------------------------------------------
# LangChain
# -------------------------------------------------------------------

def test_langchain_fixture_replay_validates_and_verifies(tmp_path):
    path = tmp_path / "store.jsonl"
    handler = AgentTraceCallbackHandler(path)
    _replay_langchain(handler)
    events = store.load_events(path)
    _assert_all_valid(events)
    assert len(events) == len(handler.events) == 8
    assert all(e["source"] == "langchain" for e in events)
    types = [e["type"] for e in events]
    assert types == ["chain_start", "llm_start", "llm_end", "agent_action",
                     "tool_start", "tool_error", "agent_finish", "chain_end"]
    result = store.verify(path)
    assert result.ok and result.count == len(events)


def test_langchain_correlation_preserved(tmp_path):
    path = tmp_path / "store.jsonl"
    handler = AgentTraceCallbackHandler(path)
    _replay_langchain(handler)
    events = store.load_events(path)
    # Every span joins the ROOT run's trace -- the producer-emitted
    # ancestor -- not its own run_id.
    assert {e["trace_id"] for e in events} == {ROOT_RUN}
    by_type = {}
    for event in events:
        by_type.setdefault(event["type"], []).append(event)
    llm_start = by_type["llm_start"][0]
    assert llm_start["payload"]["run_id"] == LLM_RUN
    assert llm_start["payload"]["parent_run_id"] == ROOT_RUN
    tool_start = by_type["tool_start"][0]
    assert tool_start["payload"]["run_id"] == TOOL_RUN
    assert tool_start["payload"]["parent_run_id"] == ROOT_RUN
    chain_start = by_type["chain_start"][0]
    assert chain_start["payload"]["run_id"] == ROOT_RUN
    assert chain_start["payload"]["parent_run_id"] is None
    # Serialized content lands in the payload.
    assert llm_start["payload"]["prompts"]
    llm_end = by_type["llm_end"][0]
    generations = llm_end["payload"]["response"]["generations"]
    assert "calculator" in generations[0][0]["text"]


def test_langchain_error_callback_produces_error_event(tmp_path):
    path = tmp_path / "store.jsonl"
    handler = AgentTraceCallbackHandler(path)
    _replay_langchain(handler)
    events = store.load_events(path)
    errors = [e for e in events if e["type"] == "tool_error"]
    assert len(errors) == 1
    error = errors[0]["payload"]["error"]
    assert error["error_type"] == "ValueError"
    assert "connection refused" in error["message"]
    assert errors[0]["payload"]["run_id"] == TOOL_RUN
    assert errors[0]["payload"]["parent_run_id"] == ROOT_RUN
    assert store.verify(path).ok


def test_langchain_llm_error_direct(tmp_path):
    path = tmp_path / "store.jsonl"
    handler = AgentTraceCallbackHandler(path)
    handler.on_llm_error(RuntimeError("provider 429"),
                         run_id=uuid.uuid4(), parent_run_id=None)
    events = store.load_events(path)
    assert events[0]["type"] == "llm_error"
    assert events[0]["payload"]["error"]["error_type"] == "RuntimeError"
    assert "429" in events[0]["payload"]["error"]["message"]


def test_langchain_prompts_truncated_sensibly():
    handler = AgentTraceCallbackHandler()  # no store: in-memory only
    handler.on_llm_start({"id": ["fake"]}, ["x" * (MAX_TEXT * 3)],
                         run_id=uuid.uuid4(), parent_run_id=None)
    prompt = handler.events[0]["payload"]["prompts"][0]
    assert len(prompt) < MAX_TEXT + 100
    assert "truncated" in prompt


def test_langchain_imports_without_langchain_installed():
    # This test module itself only runs because the producer imported
    # cleanly in an environment with no langchain_core installed.
    handler = AgentTraceCallbackHandler()
    for method in ("on_llm_start", "on_llm_end", "on_llm_error",
                   "on_tool_start", "on_tool_end", "on_tool_error",
                   "on_chain_start", "on_chain_end",
                   "on_agent_action", "on_agent_finish"):
        assert callable(getattr(handler, method))


# -------------------------------------------------------------------
# CrewAI
# -------------------------------------------------------------------

def test_crewai_fixture_replay_validates_and_verifies(tmp_path):
    path = tmp_path / "store.jsonl"
    fixture = _load("crewai-runs.json")
    listener = AgentTraceCrewListener(path, trace_id=fixture["trace_id"])
    _replay_crewai(listener)
    events = store.load_events(path)
    _assert_all_valid(events)
    assert len(events) == 5
    assert all(e["source"] == "crewai" for e in events)
    # CrewAI callbacks emit no trace identity: one listener, one trace,
    # and no parent linkage is invented.
    assert {e["trace_id"] for e in events} == {fixture["trace_id"]}
    assert all("parent_run_id" not in e["payload"] for e in events)
    types = [e["type"] for e in events]
    assert types == ["agent_step", "agent_step", "task_complete",
                     "agent_step", "task_complete"]
    result = store.verify(path)
    assert result.ok and result.count == len(events)


def test_crewai_task_payload_preserves_producer_fields(tmp_path):
    path = tmp_path / "store.jsonl"
    fixture = _load("crewai-runs.json")
    listener = AgentTraceCrewListener(path, trace_id=fixture["trace_id"])
    _replay_crewai(listener)
    events = store.load_events(path)
    tasks = [e for e in events if e["type"] == "task_complete"]
    # The agent name the producer emitted is preserved in the payload.
    assert {t["payload"]["agent"] for t in tasks} == {"researcher", "writer"}
    assert all(t["payload"]["raw"] for t in tasks)
    steps = [e for e in events if e["type"] == "agent_step"]
    assert steps[0]["payload"]["tool"] == "search_tool"


def test_crewai_listener_is_callable_and_records_errors(tmp_path):
    path = tmp_path / "store.jsonl"
    listener = AgentTraceCrewListener(path, trace_id="trace-crew-test")
    listener({"text": "step via __call__"})  # usable as step_callback itself
    listener.on_error(RuntimeError("crew kickoff failed"))
    events = store.load_events(path)
    assert [e["type"] for e in events] == ["agent_step", "crew_error"]
    assert events[1]["payload"]["error"]["error_type"] == "RuntimeError"
    assert store.verify(path).ok


def test_crewai_accepts_plain_objects(tmp_path):
    class FakeTaskOutput:
        description = "object-shaped task"
        raw = "done"
        agent = "researcher"
        output_format = "raw"

    path = tmp_path / "store.jsonl"
    listener = AgentTraceCrewListener(path, trace_id="trace-crew-obj")
    listener.task_callback(FakeTaskOutput())
    events = store.load_events(path)
    assert events[0]["payload"]["description"] == "object-shaped task"
    assert events[0]["payload"]["agent"] == "researcher"


# -------------------------------------------------------------------
# Both producers, one store
# -------------------------------------------------------------------

def test_both_framework_producers_in_one_store(tmp_path):
    path = tmp_path / "store.jsonl"
    _replay_langchain(AgentTraceCallbackHandler(path))
    fixture = _load("crewai-runs.json")
    _replay_crewai(AgentTraceCrewListener(path,
                                          trace_id=fixture["trace_id"]))
    events = store.load_events(path)
    _assert_all_valid(events)
    assert {e["source"] for e in events} == {"langchain", "crewai"}
    result = store.verify(path)
    assert result.ok and result.count == len(events) == 13
