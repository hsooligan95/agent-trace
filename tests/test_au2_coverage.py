"""Unit tests for the AU-2 coverage matching rules (checks/au2_coverage.py).

Fixtures are synthetic on purpose: these tests pin the RULES.
Acceptance evidence is the real-store run in checks/results/.
"""

import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "au2_coverage",
    Path(__file__).resolve().parent.parent / "checks" / "au2_coverage.py")
au2 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(au2)


def ev(type_, payload=None, kind="event"):
    return {"type": type_, "kind": kind, "payload": payload or {}}


def test_a_requires_run_started_with_command():
    assert au2.rule_a_prompts_tasks(ev("run_started", {"command": ["run", "x"]}))
    assert au2.rule_a_prompts_tasks(ev("run_started", {"command": "run x"}))
    assert not au2.rule_a_prompts_tasks(ev("run_started", {"command": []}))
    assert not au2.rule_a_prompts_tasks(ev("run_started", {"cwd": "/tmp"}))
    assert not au2.rule_a_prompts_tasks(ev("run_finished", {"command": ["x"]}))


def test_b_requires_dotted_version_in_model():
    assert au2.rule_b_model_calls(ev("dispatch_started", {"model": "vendor/m-3.5-x"}))
    assert not au2.rule_b_model_calls(ev("dispatch_started", {"model": "vendor/m-3-ultra"}))
    assert not au2.rule_b_model_calls(ev("dispatch_started", {"model": None}))
    assert not au2.rule_b_model_calls(ev("run_started", {"model": "vendor/m-3.5"}))


def test_c_requires_command_and_exit_code():
    assert au2.rule_c_tool_calls(ev("run_finished", {"command": ["x"], "exit_code": 0}))
    assert not au2.rule_c_tool_calls(ev("run_finished", {"command": ["x"]}))
    assert not au2.rule_c_tool_calls(ev("run_finished", {"exit_code": 0}))


def test_d_decision_record_shape_only():
    assert au2.rule_d_policy_decisions(ev("decision_record", {}, kind="decision_record"))
    assert au2.rule_d_policy_decisions(ev("policy_decision"))
    assert not au2.rule_d_policy_decisions(ev("run_finished", {"exit_code": 0}))


def test_e_attribution_is_not_identity_use():
    assert au2.rule_e_identity_use(ev("run_started", {"key_id": "k1"}))
    assert not au2.rule_e_identity_use(
        {"type": "run_started", "kind": "event", "source": "s",
         "agent": "a", "payload": {"command": ["x"]}})


def test_f_config_change_only():
    assert au2.rule_f_config_changes(ev("config_changed", {}))
    assert au2.rule_f_config_changes(ev("run_started", {"new_value": 2}))
    assert not au2.rule_f_config_changes(ev("run_started", {"command": ["x"]}))


def test_check_verdicts_pass_iff_any_match():
    events = [ev("run_started", {"command": ["x"]})]
    results = {r["category"]: r for r in au2.check(events)}
    assert results["a"]["verdict"] == "PASS" and results["a"]["matches"] == 1
    assert results["d"]["verdict"] == "FAIL" and results["d"]["matches"] == 0
