"""Backlog 62: run continuations -- one run, many segments, provable
seams (gap-scan wish #5).

A run-context token (trace_id + the hash of the last recorded event)
crosses the seam between segments; the first event of the continuing
segment is a run_continued declaration of the joint. Assessment
re-checks every joint: VERIFIED when the declared hash names an
earlier event of the same trace (in this store, or in a supplied
prior store), BROKEN when the joint contradicts the evidence,
UNPROVEN when the segment it continues is not available to check --
or was never declared at all. Verify exits 3 for BROKEN and
UNPROVEN seams: intact, never a clean pass, never corruption.
Records with no continuation events assess exactly as before.
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from agenttrace import seams, store
from agenttrace.cli import main as cli_main
from agenttrace.producers.crewai import AgentTraceCrewListener
from agenttrace.producers.langchain import AgentTraceCallbackHandler
from agenttrace.schema import new_event

REPO = Path(__file__).resolve().parent.parent
TRACE = "run-seams-1"


def _ev(trace_id=TRACE, type="note", source="seg-a"):
    now = datetime.now(timezone.utc).isoformat()
    return new_event(trace_id=trace_id, ts=now, source=source,
                     agent=source, type=type, payload={"text": type})


def _store_a(tmp_path):
    s = tmp_path / "a.jsonl"
    store.append_events(s, [_ev(), _ev(type="second")])
    return s


# -- the token and its carriers --------------------------------------


def test_token_round_trips_through_every_carrier():
    ctx = seams.RunContext(trace_id=TRACE, last_hash="ab" * 32,
                           last_seq=7, store_ref="a.jsonl")
    assert seams.RunContext.from_dict(ctx.to_dict()) == ctx
    assert seams.RunContext.decode(ctx.encode()) == ctx
    message = seams.stamp_message({"body": "do the thing"}, ctx)
    assert seams.extract_from_message(message) == ctx
    assert seams.extract_from_message({"body": "plain"}) is None
    env = seams.context_env(ctx)
    assert seams.context_from_env(env) == ctx
    assert seams.context_from_env({}) is None


def test_malformed_token_fails_loudly():
    with pytest.raises(ValueError):
        seams.RunContext.decode("not-a-token")
    with pytest.raises(ValueError):
        seams.context_from_env({"AGENTTRACE_CONTEXT": "garbage!!"})


def test_extract_context_points_at_the_traces_last_event(tmp_path):
    s = _store_a(tmp_path)
    store.append_events(s, [_ev(trace_id="other", source="seg-b")])
    ctx = seams.extract_context(s, TRACE)
    events = store.load_events(s)
    assert ctx.last_hash == events[1]["hash"] and ctx.last_seq == 2
    assert ctx.store_ref == "a.jsonl"
    fresh = seams.extract_context(s, "never-recorded")
    assert fresh.last_hash == store.GENESIS and fresh.last_seq == 0


# -- seam assessment ---------------------------------------------------


def test_same_store_continuation_verifies(tmp_path):
    s = _store_a(tmp_path)
    ctx = seams.extract_context(s, TRACE)
    seams.begin_segment(s, ctx, source="seg-b", seam="human_pause")
    report = seams.assess_seams(store.load_events(s))
    assert report["state"] == seams.VERIFIED
    assert seams.render_lines(report)[0].startswith("Seams: OK")
    assert cli_main(["verify", "--store", str(s)]) == 0


def test_cross_store_joint_unproven_standalone_verified_with_prior(tmp_path):
    a = _store_a(tmp_path)
    b = tmp_path / "b.jsonl"
    ctx = seams.extract_context(a, TRACE)
    seams.begin_segment(b, ctx, source="seg-b", seam="queue")
    store.append_events(b, [_ev(source="seg-b")])
    events_b = store.load_events(b)
    assert seams.assess_seams(events_b)["state"] == seams.UNPROVEN
    report = seams.assess_seams(events_b, store.load_events(a))
    assert report["state"] == seams.VERIFIED
    # CLI: standalone is intact-but-unproven (exit 3); with the prior
    # store supplied, the same record is a clean pass.
    assert cli_main(["verify", "--store", str(b)]) == 3
    assert cli_main(["verify", "--store", str(b),
                     "--prior-store", str(a)]) == 0


def test_joint_declaring_another_traces_hash_is_broken(tmp_path):
    """Negative (i): the token's hash is swapped for an event hash
    from a DIFFERENT trace in the same store -- a forged joint."""
    s = _store_a(tmp_path)
    store.append_events(s, [_ev(trace_id="other", source="seg-b")])
    events = store.load_events(s)
    forged = seams.RunContext(trace_id=TRACE,
                              last_hash=events[2]["hash"], last_seq=3,
                              store_ref="a.jsonl")
    seams.begin_segment(s, forged, source="seg-b", seam="framework")
    report = seams.assess_seams(store.load_events(s))
    assert report["state"] == seams.BROKEN
    assert "belongs to trace 'other'" in report["problems"][0]
    assert cli_main(["verify", "--store", str(s)]) == 3


def test_joint_with_hash_absent_from_supplied_prior_is_broken(tmp_path):
    """Negative (i), cross-store: prior store supplied, declared
    hash nowhere in it."""
    a = _store_a(tmp_path)
    b = tmp_path / "b.jsonl"
    forged = seams.RunContext(trace_id=TRACE, last_hash="f" * 64,
                              last_seq=99, store_ref="a.jsonl")
    seams.begin_segment(b, forged, source="seg-b", seam="queue")
    report = seams.assess_seams(store.load_events(b),
                                store.load_events(a))
    assert report["state"] == seams.BROKEN
    assert "holds no event" in report["problems"][0]


def test_undeclared_continuation_from_prior_is_unproven(tmp_path):
    """Negative (ii): segment B continues the trace from store A
    with NO run_continued declaration -- unproven, not clean."""
    a = _store_a(tmp_path)
    b = tmp_path / "b.jsonl"
    store.append_events(b, [_ev(source="seg-b")])
    report = seams.assess_seams(store.load_events(b),
                                 store.load_events(a))
    assert report["state"] == seams.UNPROVEN
    assert "no run_continued declaration" in report["problems"][0]


def test_pre_mechanism_record_assesses_exactly_as_before():
    conf = REPO / "conformance" / "store.jsonl"
    events = store.load_events(conf)
    report = seams.assess_seams(events)
    assert report == {"state": seams.NONE, "seams": [], "problems": []}
    assert seams.render_lines(report) == []
    from agenttrace import completeness
    full = completeness.completeness_for_store(conf)
    assert full["seams"]["state"] == seams.NONE
    assert full["state"] == completeness.NOT_ATTESTED
    assert store.verify(conf).ok


# -- producers ---------------------------------------------------------


def test_langchain_handler_declares_the_joint_first(tmp_path):
    a = _store_a(tmp_path)
    b = tmp_path / "b.jsonl"
    ctx = seams.extract_context(a, TRACE)
    handler = AgentTraceCallbackHandler(b, context=ctx)
    handler.on_chain_start({"name": "seg-b"}, {"x": 1},
                           run_id="r1", parent_run_id=None)
    events = store.load_events(b)
    assert events[0]["type"] == "run_continued"
    assert events[0]["payload"]["seam"] == "framework"
    assert events[0]["payload"]["continues"]["last_hash"] == ctx.last_hash
    assert events[1]["trace_id"] == TRACE
    assert seams.assess_seams(events, store.load_events(a))["state"] \
        == seams.VERIFIED


def test_crewai_listener_declares_the_joint_first(tmp_path):
    a = _store_a(tmp_path)
    b = tmp_path / "b.jsonl"
    ctx = seams.extract_context(a, TRACE)
    listener = AgentTraceCrewListener(b, context=ctx)
    listener.step_callback({"text": "did a step"})
    events = store.load_events(b)
    assert events[0]["type"] == "run_continued"
    assert events[1]["type"] == "agent_step"
    assert events[1]["trace_id"] == TRACE


def test_human_pause_resume_after_approval_wait(tmp_path):
    """The pause carrier: the token is persisted as a bare string
    while the run waits; the resumed segment declares a human_pause
    joint, and the approval recorded for the wait still binds."""
    from agenttrace import approvals
    s = _store_a(tmp_path)
    action = {"tool": "wire_transfer", "amount_usd": "5000"}
    gated = new_event(trace_id=TRACE,
                      ts=datetime.now(timezone.utc).isoformat(),
                      source="seg-a", agent="seg-a", type="wire_transfer",
                      payload={"approval_required": True, "action": action})
    store.append_events(s, [gated])
    persisted = seams.extract_context(s, TRACE).encode()  # the wait
    ctx = seams.RunContext.decode(persisted)              # the resume
    seams.begin_segment(s, ctx, source="seg-b", seam="human_pause")
    approvals.record_approval(s, trace_id=TRACE, source="seg-b",
                              approver="cfo@acme.example", action=action,
                              decision="approved")
    events = store.load_events(s)
    assert seams.assess_seams(events)["state"] == seams.VERIFIED
    assert approvals.assess_approvals(events)["problems"] == []


# -- the acceptance test: one run, three processes, three stores -------

_DRIVER = r'''
import json, os, subprocess, sys
from pathlib import Path

work = Path(sys.argv[2])
mode = sys.argv[1]
TRACE = "run-xproc"

if mode == "a":
    from agenttrace import seams, store
    from agenttrace.producers.langchain import AgentTraceCallbackHandler
    a = work / "a.jsonl"
    h = AgentTraceCallbackHandler(a, trace_id=TRACE)
    h.on_chain_start({"name": "seg-a"}, {"job": 1},
                     run_id="root", parent_run_id=None)
    h.on_llm_start({"name": "fake-llm"}, ["hello"],
                   run_id="llm1", parent_run_id="root")
    ctx = seams.extract_context(a, TRACE)
    msg = seams.stamp_message({"job": "continue", "step": 2}, ctx)
    (work / "queue.json").write_text(json.dumps(msg), encoding="utf-8")

elif mode == "b":
    from agenttrace import seams, store
    from agenttrace.producers.crewai import AgentTraceCrewListener
    msg = json.loads((work / "queue.json").read_text(encoding="utf-8"))
    ctx = seams.extract_from_message(msg)
    assert ctx is not None and ctx.trace_id == TRACE
    b = work / "b.jsonl"
    seams.begin_segment(b, ctx, source="crewai", seam="queue")
    listener = AgentTraceCrewListener(b, trace_id=TRACE)
    listener.step_callback({"text": "crew step"})
    listener.task_callback({"description": "crew task", "raw": "done"})
    ctx2 = seams.extract_context(b, TRACE)
    env = dict(os.environ)
    env.update(seams.context_env(ctx2))
    env["AGENTTRACE_STORE"] = str(work / "c.jsonl")
    subprocess.run([sys.executable, __file__, "c", str(work)],
                   env=env, check=True)

elif mode == "c":
    from agenttrace.producers.langchain import AgentTraceCallbackHandler
    h = AgentTraceCallbackHandler()  # store + context from the env
    h.on_chain_start({"name": "seg-c"}, {"job": 3},
                     run_id="root-c", parent_run_id=None)
'''


def test_cross_process_run_verifies_as_one_run(tmp_path):
    driver = tmp_path / "driver.py"
    driver.write_text(_DRIVER, encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO)
    env["HOME"] = str(tmp_path)
    subprocess.run([sys.executable, str(driver), "a", str(tmp_path)],
                   env=env, check=True)
    subprocess.run([sys.executable, str(driver), "b", str(tmp_path)],
                   env=env, check=True)

    a = store.load_events(tmp_path / "a.jsonl")
    b = store.load_events(tmp_path / "b.jsonl")
    c = store.load_events(tmp_path / "c.jsonl")
    for name in ("a", "b", "c"):
        assert store.verify(tmp_path / f"{name}.jsonl").ok
    # One run: every event in all three stores carries the one trace.
    assert {e["trace_id"] for e in a + b + c} == {"run-xproc"}
    # B's first event is the queue joint into A; C's is the
    # subprocess (env-carried) joint into B.
    assert b[0]["type"] == "run_continued"
    assert b[0]["payload"]["seam"] == "queue"
    assert c[0]["type"] == "run_continued"
    assert c[0]["payload"]["seam"] == "subprocess"
    # Each joint verifies against its prior store.
    assert seams.assess_seams(b, a)["state"] == seams.VERIFIED
    assert seams.assess_seams(c, b)["state"] == seams.VERIFIED
    # And through the CLI, with the prior stores named.
    assert cli_main(["verify", "--store", str(tmp_path / "b.jsonl"),
                     "--prior-store", str(tmp_path / "a.jsonl")]) == 0
    assert cli_main(["verify", "--store", str(tmp_path / "c.jsonl"),
                     "--prior-store", str(tmp_path / "b.jsonl")]) == 0
