"""Decision-provenance graph: explicit links are proof, window
edges are labelled inference, policy links carry the snapshot hash."""
from datetime import datetime, timezone

from agenttrace import provenance, store
from agenttrace.schema import KIND_DECISION_RECORD, new_event

SHA = "a" * 64
TS = datetime.now(timezone.utc).isoformat()


def _ev(trace_id, source, type_, payload, kind="event"):
    return new_event(trace_id=trace_id, ts=TS, source=source, agent=source,
                     type=type_, payload=payload, kind=kind)


def _load(tmp_path, events):
    s = tmp_path / "s.jsonl"
    store.append_events(s, events)
    return store.load_events(s)


def _rich_store(tmp_path):
    """Policy (own trace) -> tool result + observation -> gate
    decision naming the tool result's call_id -> blocked action ->
    parent/child ledger spans. Seqs 1..7 in append order."""
    return _load(tmp_path, [
        _ev("attest", "agenttrace", "policy_snapshot",
            {"name": "policy.md", "sha256": SHA}),
        _ev("t1", "agent-gate", "tool_result",
            {"call_id": "call-1", "tool": "search"}),
        _ev("t1", "agent-gate", "observation", {"detail": "odd result"}),
        _ev("t1", "agent-gate", "decision_record",
            {"decision_point": "agent-gate.policy", "decider": "agent-gate",
             "computed": True, "choice": "deny",
             "evidence": {"call_id": "call-1", "tool": "search"}},
            kind=KIND_DECISION_RECORD),
        _ev("t1", "agent-gate", "tool_blocked", {"tool": "search"}),
        _ev("t1", "agent-ledger", "span", {"span_id": "s-parent"}),
        _ev("t1", "agent-ledger", "span",
            {"span_id": "s-child", "parent_span_id": "s-parent"}),
    ])


def _edges(graph, kind):
    return [e for e in graph["edges"] if e["kind"] == kind]


def test_explicit_call_id_link(tmp_path):
    graph = provenance.build_graph(_rich_store(tmp_path))
    links = _edges(graph, "decided_from")
    assert len(links) == 1
    link = links[0]
    assert link["from"] == 4 and link["to"] == 2
    assert link["basis"] == "explicit"
    assert link["call_id"] == "call-1"


def test_window_input_and_action_edges_around_a_decision(tmp_path):
    graph = provenance.build_graph(_rich_store(tmp_path))
    inputs = {(e["from"], e["to"]) for e in _edges(graph, "input_window")}
    assert inputs == {(2, 4), (3, 4)}
    assert all(e["basis"] == "window" for e in _edges(graph, "input_window"))
    actions = {(e["from"], e["to"]) for e in _edges(graph, "acted_on")}
    assert actions == {(4, 5), (4, 6), (4, 7)}
    # Per-decision view: explicit inputs first, then window inputs.
    dec = graph["decisions"][0]
    assert dec["seq"] == 4 and dec["choice"] == "deny"
    assert dec["input_seqs"] == [2, 3]
    assert dec["inputs"][0]["basis"] == "explicit"
    assert dec["inputs"][1]["basis"] == "window"
    assert dec["action_seqs"] == [5, 6, 7]


def test_policy_in_force_carries_snapshot_sha256(tmp_path):
    graph = provenance.build_graph(_rich_store(tmp_path))
    links = _edges(graph, "policy_in_force")
    assert len(links) == 1
    assert links[0]["from"] == 1 and links[0]["to"] == 4
    assert links[0]["basis"] == "policy"
    assert links[0]["sha256"] == SHA
    assert graph["decisions"][0]["policy"] == {
        "seq": 1, "type": "policy_snapshot", "sha256": SHA}
    # The policy event lives in another trace but is in force, so it
    # is a node: every edge endpoint is a node.
    node_seqs = {n["seq"] for n in graph["nodes"]}
    assert 1 in node_seqs
    for e in graph["edges"]:
        assert e["from"] in node_seqs and e["to"] in node_seqs


def test_span_parenting(tmp_path):
    graph = provenance.build_graph(_rich_store(tmp_path))
    links = _edges(graph, "span_parent")
    assert len(links) == 1
    assert links[0]["from"] == 7 and links[0]["to"] == 6
    assert links[0]["basis"] == "explicit"


def test_explicit_seq_list_link(tmp_path):
    events = _load(tmp_path, [
        _ev("t1", "worker", "reading", {"detail": "passage"}),
        _ev("t1", "worker", "decision_record",
            {"choice": "answered", "input_seqs": [1]},
            kind=KIND_DECISION_RECORD),
    ])
    graph = provenance.build_graph(events)
    links = _edges(graph, "decided_from")
    assert len(links) == 1
    assert links[0]["from"] == 2 and links[0]["to"] == 1
    assert links[0]["basis"] == "explicit"
    assert graph["decisions"][0]["input_seqs"] == [1]


def test_dot_output_marks_decisions_and_window_inference(tmp_path):
    graph = provenance.build_graph(_rich_store(tmp_path))
    dot = provenance.render_dot(graph)
    assert dot.startswith("digraph provenance {")
    # The decision node (seq 4) is boxed.
    decision_line = next(ln for ln in dot.splitlines() if '"e4"' in ln
                         and "->" not in ln)
    assert "shape=box" in decision_line
    # Window edges are dashed and labelled as window inference.
    window_line = next(ln for ln in dot.splitlines()
                       if "input_window" in ln)
    assert "style=dashed" in window_line
    # Explicit edges stay solid.
    explicit_line = next(ln for ln in dot.splitlines()
                         if "decided_from" in ln)
    assert "style=solid" in explicit_line


def test_header_states_derivation_and_inference(tmp_path):
    graph = provenance.build_graph(_rich_store(tmp_path))
    assert graph["window_edges_are_inference"] is True
    assert "inference" in graph["honest_limits"]
    assert any("window" in rule for rule in graph["derivation_rules"])


def test_empty_store(tmp_path):
    graph = provenance.build_graph([])
    assert graph["nodes"] == []
    assert graph["edges"] == []
    assert graph["decisions"] == []
    assert graph["window_edges_are_inference"] is True
    assert provenance.render_dot(graph).startswith("digraph provenance {")


def test_trace_with_no_decisions(tmp_path):
    events = _load(tmp_path, [
        _ev("t1", "worker", "run_started", {}),
        _ev("t1", "worker", "run_finished", {"result": "ok"}),
    ])
    graph = provenance.build_graph(events, trace_id="t1")
    assert len(graph["nodes"]) == 2
    assert graph["decisions"] == []
    assert graph["edges"] == []
