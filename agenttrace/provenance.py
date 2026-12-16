"""Decision-provenance graph: why an action happened, as a graph.

AU-3 and NIST AI RMF MANAGE 4.1 ask an assessor to reconstruct *why*
an action happened: which tool output fed which decision, which
decision authorised which action, and which policy was in force at
the time. The record already holds all of that as events; this module
derives the linked, exportable graph from stored events alone (the
standing rule: if it is not a chained event, it is not in the graph).

Every edge carries a ``basis`` so a reader can tell proof from
inference:

- ``explicit`` -- the payload itself names the link. A decision
  record whose ``evidence.call_id`` (or payload ``call_id`` /
  ``callId``) equals another event's payload ``call_id`` / ``callId``
  links decision -> that event (``decided_from``); payload fields
  ``based_on_seqs`` / ``input_seqs`` (lists of seqs) link the event
  carrying them to those seqs (also ``decided_from``); a ledger span
  whose payload ``parent_span_id`` equals another span's ``span_id``
  links child -> parent (``span_parent``).
- ``window`` -- temporal derivation inside one trace, labelled as
  inference, never as proof: every event after the previous decision
  record (or trace start) and before a decision record is an
  ``input_window`` edge into it; every event after a decision record
  until the next decision (or trace end) is an ``acted_on`` edge out
  of it.
- ``policy`` -- the latest ``policy_snapshot`` / ``policy_change``
  event with seq < the decision's seq is linked ``policy_in_force``,
  with the snapshot's ``sha256`` carried on the edge when present.
  Policy is global by seq, not per-trace: attestation snapshots live
  in their own trace, so a policy event from another trace appears
  as a node when it is the policy in force for an in-scope decision.

Honest limits: window edges are inference from ordering in one
trace, not a recorded causal claim -- the export says so in its
header fields. Events a producer never emitted cannot appear.
Cross-trace links are not inferred: window edges never cross a
trace boundary, and explicit links join only events in scope.
"""

from __future__ import annotations

from .query import normalize_decision

POLICY_TYPES = ("policy_snapshot", "policy_change")
_SEQ_LINK_FIELDS = ("based_on_seqs", "input_seqs")

DERIVATION_RULES = [
    "explicit: the payload itself names the link (shared call_id / "
    "callId, based_on_seqs / input_seqs seq lists, span "
    "parent_span_id -> span_id).",
    "window: temporal derivation inside one trace -- events between "
    "the previous decision record (or trace start) and a decision "
    "record are its input window; events after it until the next "
    "decision (or trace end) are what it acted on.",
    "policy: the latest policy_snapshot / policy_change event with "
    "seq < the decision's seq was in force for that decision; the "
    "snapshot's sha256 is carried on the edge when present.",
]

WINDOW_INFERENCE_NOTE = (
    "Window edges are inference from ordering in one trace, not a "
    "recorded causal claim. Only explicit edges are proof the "
    "producer named the link."
)


def _call_id(payload: dict):
    return payload.get("call_id") or payload.get("callId")


def _decision_call_id(event: dict):
    p = event["payload"]
    evidence = p.get("evidence")
    if isinstance(evidence, dict):
        cid = _call_id(evidence)
        if cid:
            return cid
    return _call_id(p)


def _node(event: dict) -> dict:
    return {
        "seq": event["seq"],
        "trace_id": event["trace_id"],
        "source": event["source"],
        "type": event["type"],
        "kind": event["kind"],
        "decision": event["kind"] == "decision_record",
    }


def build_graph(events: list[dict], trace_id: str | None = None) -> dict:
    """Derive the decision-provenance graph from stored events alone.

    ``events`` are stored events (they carry ``seq``), in any order;
    derivation works in seq order. When ``trace_id`` is given, nodes
    and window/explicit edges are scoped to that trace -- plus any
    policy event, from any trace, that is in force for one of its
    decisions (see the module docstring). The result's header fields
    state the derivation rules and that window edges are inference.
    """
    ordered = sorted(events, key=lambda e: e["seq"])
    scoped = [e for e in ordered
              if trace_id is None or e["trace_id"] == trace_id]
    by_seq = {e["seq"]: e for e in scoped}
    decisions = [e for e in scoped if e["kind"] == "decision_record"]

    edges: list[dict] = []
    seen_edges: set[tuple] = set()

    def add_edge(frm: int, to: int, kind: str, basis: str, **extra) -> None:
        key = (frm, to, kind, basis)
        if frm == to or key in seen_edges:
            return
        seen_edges.add(key)
        edges.append({"from": frm, "to": to, "kind": kind,
                      "basis": basis, **extra})

    # -- explicit: shared call_id, decision -> the event it names. --
    by_call_id: dict[object, list[dict]] = {}
    for e in scoped:
        cid = _call_id(e["payload"])
        if cid:
            by_call_id.setdefault(cid, []).append(e)
    for dec in decisions:
        cid = _decision_call_id(dec)
        if not cid:
            continue
        for target in by_call_id.get(cid, []):
            if target["seq"] != dec["seq"]:
                add_edge(dec["seq"], target["seq"], "decided_from",
                         "explicit", via="call_id", call_id=cid)

    # -- explicit: based_on_seqs / input_seqs seq lists. --
    for e in scoped:
        for field in _SEQ_LINK_FIELDS:
            seqs = e["payload"].get(field)
            if not isinstance(seqs, list):
                continue
            for target_seq in seqs:
                if isinstance(target_seq, int) and target_seq in by_seq:
                    add_edge(e["seq"], target_seq, "decided_from",
                             "explicit", via=field)

    # -- explicit: ledger span parenting, child -> parent. --
    by_span_id: dict[object, dict] = {}
    for e in scoped:
        sid = e["payload"].get("span_id")
        if sid and sid not in by_span_id:
            by_span_id[sid] = e
    for e in scoped:
        parent_sid = e["payload"].get("parent_span_id")
        if parent_sid and parent_sid in by_span_id:
            parent = by_span_id[parent_sid]
            add_edge(e["seq"], parent["seq"], "span_parent", "explicit",
                     via="parent_span_id", span_id=e["payload"].get("span_id"),
                     parent_span_id=parent_sid)

    # -- window: per trace, inputs into and actions out of each
    #    decision record. Inference from ordering, never proof. --
    window_inputs: dict[int, list[int]] = {d["seq"]: [] for d in decisions}
    window_actions: dict[int, list[int]] = {d["seq"]: [] for d in decisions}
    traces: dict[str, list[dict]] = {}
    for e in scoped:
        traces.setdefault(e["trace_id"], []).append(e)
    for trace_events in traces.values():
        dec_seqs = [e["seq"] for e in trace_events
                    if e["kind"] == "decision_record"]
        for i, dec in enumerate(e for e in trace_events
                                 if e["kind"] == "decision_record"):
            prev_seq = dec_seqs[i - 1] if i else None
            next_seq = dec_seqs[i + 1] if i + 1 < len(dec_seqs) else None
            for e in trace_events:
                if e["seq"] < dec["seq"] \
                        and (prev_seq is None or e["seq"] > prev_seq):
                    add_edge(e["seq"], dec["seq"], "input_window", "window")
                    window_inputs[dec["seq"]].append(e["seq"])
                elif e["seq"] > dec["seq"] \
                        and (next_seq is None or e["seq"] < next_seq):
                    add_edge(dec["seq"], e["seq"], "acted_on", "window")
                    window_actions[dec["seq"]].append(e["seq"])

    # -- policy: latest policy event before each decision, over ALL
    #    events passed in (policy is global by seq, not per-trace). --
    policy_events = [e for e in ordered if e["type"] in POLICY_TYPES]
    policy_for: dict[int, dict | None] = {}
    extra_nodes: dict[int, dict] = {}
    for dec in decisions:
        in_force = None
        for pol in policy_events:
            if pol["seq"] < dec["seq"]:
                in_force = pol
            else:
                break
        policy_for[dec["seq"]] = in_force
        if in_force is None:
            continue
        extra = {}
        sha = in_force["payload"].get("sha256")
        if sha is not None:
            extra["sha256"] = sha
        add_edge(in_force["seq"], dec["seq"], "policy_in_force",
                 "policy", **extra)
        if in_force["seq"] not in by_seq:
            extra_nodes[in_force["seq"]] = in_force

    nodes = [_node(e) for e in scoped]
    nodes += [_node(extra_nodes[s]) for s in sorted(extra_nodes)]
    nodes.sort(key=lambda n: n["seq"])

    # -- per-decision view: explicit inputs first, then window. --
    decision_views = []
    for dec in decisions:
        explicit_inputs = [
            {"seq": e["to"], "basis": "explicit",
             "via": e.get("via", "call_id")}
            for e in edges
            if e["kind"] == "decided_from" and e["from"] == dec["seq"]]
        seen_inputs = {i["seq"] for i in explicit_inputs}
        inputs = explicit_inputs + [
            {"seq": s, "basis": "window", "via": "input_window"}
            for s in window_inputs[dec["seq"]] if s not in seen_inputs]
        pol = policy_for[dec["seq"]]
        d = normalize_decision(dec)
        decision_views.append({
            "seq": dec["seq"],
            "trace_id": dec["trace_id"],
            "source": dec["source"],
            "decision_point": d["decision_point"],
            "choice": d["choice"],
            "decider": d["decider"],
            "inputs": inputs,
            "input_seqs": [i["seq"] for i in inputs],
            "actions": [{"seq": s, "basis": "window", "via": "acted_on"}
                        for s in window_actions[dec["seq"]]],
            "action_seqs": list(window_actions[dec["seq"]]),
            "policy": ({"seq": pol["seq"], "type": pol["type"],
                        "sha256": pol["payload"].get("sha256")}
                       if pol is not None else None),
        })

    return {
        "format": "agenttrace-provenance/1",
        "trace_id": trace_id,
        "derived_from": "stored events alone",
        "derivation_rules": list(DERIVATION_RULES),
        "window_edges_are_inference": True,
        "honest_limits": WINDOW_INFERENCE_NOTE,
        "nodes": nodes,
        "edges": edges,
        "decisions": decision_views,
    }


def _dot_label(node: dict) -> str:
    text = f"#{node['seq']} {node['source']}/{node['type']}"
    return text.replace("\\", "\\\\").replace('"', '\\"')


def render_dot(graph: dict) -> str:
    """Render a provenance graph as Graphviz DOT.

    Decision records are boxed, explicit edges solid, window edges
    dashed (they are inference -- see the header comment in the
    output), policy edges dotted.
    """
    styles = {"explicit": "solid", "window": "dashed", "policy": "dotted"}
    lines = [
        "digraph provenance {",
        "  // Derived from stored AgentTrace events alone.",
        "  // Solid edges are explicit (the payload names the link);",
        "  // dashed window edges are inference from ordering in one",
        "  // trace, not a recorded causal claim; dotted edges are",
        "  // the policy in force for a decision.",
        '  rankdir="LR";',
    ]
    for node in graph["nodes"]:
        shape = "box" if node["decision"] else "ellipse"
        lines.append(
            f'  "e{node["seq"]}" [label="{_dot_label(node)}", '
            f'shape={shape}];')
    for edge in graph["edges"]:
        lines.append(
            f'  "e{edge["from"]}" -> "e{edge["to"]}" '
            f'[label="{edge["kind"]} ({edge["basis"]})", '
            f'style={styles[edge["basis"]]}];')
    lines.append("}")
    return "\n".join(lines) + "\n"
