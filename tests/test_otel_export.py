import hashlib
import json
import re

from agenttrace import otel, store
from agenttrace.schema import new_event

TRACE = "trace-otel"


def _events():
    return [
        new_event(trace_id=TRACE, ts="2026-11-21T00:00:00Z",
                  source="starter", agent="starter", type="run_started",
                  payload={"command": "starter run"}),
        new_event(trace_id=TRACE, ts="2026-11-21T00:00:01Z",
                  source="starter", agent="starter", type="tool_call",
                  payload={"tool": "get_status", "args": {}}),
        new_event(trace_id=TRACE, ts="2026-11-21T00:00:02Z",
                  source="starter", agent="starter", type="run_finished",
                  payload={"exit_code": 1, "duration_s": 2.0}),
        new_event(trace_id="trace-otel-b", ts="2026-11-21T00:01:00Z",
                  source="starter", agent="other-agent", type="run_started",
                  payload={"command": "second run"}),
    ]


def _build(tmp_path):
    path = tmp_path / "store.jsonl"
    store.append_events(path, _events())
    return path


def _spans(doc):
    return doc["resourceSpans"][0]["scopeSpans"][0]["spans"]


def _attrs(span):
    out = {}
    for item in span["attributes"]:
        value = item["value"]
        out[item["key"]] = next(iter(value.values()))
    return out


def test_otlp_structure_and_genai_model(tmp_path):
    doc = otel.export_otel(_build(tmp_path))
    resource = doc["resourceSpans"][0]["resource"]
    assert _attrs({"attributes": resource["attributes"]})["service.name"] \
        == "agenttrace"
    spans = _spans(doc)
    assert len(spans) == 6  # 4 events + 2 roots
    roots = [s for s in spans if "parentSpanId" not in s]
    assert len(roots) == 2
    root = roots[0]
    assert root["name"] == "invoke_agent starter"
    attrs = _attrs(root)
    assert attrs["gen_ai.operation.name"] == "invoke_agent"
    assert attrs["gen_ai.agent.name"] == "starter"
    assert attrs["agenttrace.verified"] is True
    assert attrs["agenttrace.head_hash"] == attrs["agenttrace.hash"]
    tool = [s for s in spans if s["name"].startswith("execute_tool")]
    assert len(tool) == 1
    assert tool[0]["name"] == "execute_tool get_status"
    tattrs = _attrs(tool[0])
    assert tattrs["gen_ai.operation.name"] == "execute_tool"
    assert tattrs["gen_ai.tool.name"] == "get_status"
    # Failed run_finished (exit_code 1) -> ERROR status, root too.
    finished = [s for s in spans if s["name"] == "run_finished"][0]
    assert finished["status"]["code"] == 2
    assert root["status"]["code"] == 2


def test_parent_linkage_ids_and_chain_attrs(tmp_path):
    path = _build(tmp_path)
    doc = otel.export_otel(path)
    spans = _spans(doc)
    by_id = {s["spanId"]: s for s in spans}
    events = store.load_events(path)
    for span in spans:
        assert re.fullmatch(r"[0-9a-f]{32}", span["traceId"])
        assert re.fullmatch(r"[0-9a-f]{16}", span["spanId"])
        if "parentSpanId" in span:
            assert span["parentSpanId"] in by_id
    for event in events:
        expect_trace = hashlib.sha256(
            event["trace_id"].encode()).hexdigest()[:32]
        expect_span = hashlib.sha256(
            (event["trace_id"] + str(event["seq"])).encode()
        ).hexdigest()[:16]
        span = by_id[expect_span]
        assert span["traceId"] == expect_trace
        attrs = _attrs(span)
        assert int(attrs["agenttrace.seq"]) == event["seq"]
        assert attrs["agenttrace.hash"] == event["hash"]
        assert attrs["agenttrace.prev_hash"] == event["prev_hash"]
        assert int(span["startTimeUnixNano"]) > 0


def test_tampered_store_exports_unverified(tmp_path):
    path = _build(tmp_path)
    lines = path.read_text(encoding="utf-8").splitlines()
    entry = json.loads(lines[1])
    entry["payload"]["tool"] = "forged_tool"  # alter history, keep hash
    lines[1] = json.dumps(entry)
    tampered = tmp_path / "tampered.jsonl"
    tampered.write_text("\n".join(lines) + "\n", encoding="utf-8")
    doc = otel.export_otel(tampered)
    roots = [s for s in _spans(doc) if "parentSpanId" not in s]
    assert roots and all(
        _attrs(r)["agenttrace.verified"] is False for r in roots)


def test_determinism_and_write_summary(tmp_path):
    path = _build(tmp_path)
    out1, out2 = tmp_path / "a.json", tmp_path / "b.json"
    summary = otel.write_otel(path, out1)
    otel.write_otel(path, out2)
    assert out1.read_bytes() == out2.read_bytes()
    assert summary == {"traces": 2, "spans": 6, "verified": True}
    assert json.loads(out1.read_text(encoding="utf-8")) == otel.export_otel(path)


def test_loaded_events_input_matches_path_input(tmp_path):
    path = _build(tmp_path)
    assert otel.export_otel(store.load_events(path)) == otel.export_otel(path)


def test_anchor_attributes_on_root(tmp_path):
    from agenttrace import anchor as anchor_mod
    path = _build(tmp_path)
    anchors_path = tmp_path / "anchors.jsonl"
    anchor_mod.anchor_store(path, anchors_path, key="test-key")
    entries = anchor_mod.load_anchor_entries(anchors_path)
    doc = otel.export_otel(path, anchors=entries)
    roots = [s for s in _spans(doc) if "parentSpanId" not in s]
    for root in roots:
        attrs = _attrs(root)
        assert attrs["agenttrace.anchor.head"] == entries[-1]["head"]
        assert attrs["agenttrace.anchor.key_id"] == entries[-1]["key_id"]
