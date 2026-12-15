"""The integrate wizard: guided, explanatory, defaults throughout.

It must wire a project with zero code changes to the project: one
integration folder (config, store, anchors, wrapper + verify scripts),
a first traced run when a command is configured, and a record that
verifies chain + anchor afterwards.
"""

import json
import os
import stat
import sys
from pathlib import Path

import pytest

from agenttrace import anchor as anchor_mod
from agenttrace import integrate as integrate_mod
from agenttrace import store


@pytest.fixture()
def at_home(tmp_path, monkeypatch):
    home = tmp_path / "at-home"
    monkeypatch.setenv("AGENTTRACE_HOME", str(home))
    monkeypatch.delenv("AGENTTRACE_SIGNING_KEY", raising=False)
    return home


def _answers(*replies):
    queue = list(replies)
    return lambda prompt="": queue.pop(0) if queue else ""


def test_integrate_scripted_answers_build_a_working_integration(
        at_home, tmp_path):
    home = tmp_path / "integration"
    project = tmp_path / "proj"
    project.mkdir()
    out = []
    rc = integrate_mod.run_integrate(
        ask=_answers(str(home), str(project), "proj",
                     f"{sys.executable} -c \"print('hello record')\"",
                     "y", "y", "y"),
        say=out.append)
    assert rc == 0
    text = "\n".join(out)
    # The wizard explains itself: each step is announced and explained.
    for step in ("Step 1 of 6", "Step 2 of 6", "Step 3 of 6",
                 "Step 4 of 6", "Step 5 of 6", "Step 6 of 6"):
        assert step in text
    config = json.loads((home / "integration.json").read_text())
    assert config["source"] == "proj"
    assert config["project_dir"] == str(project)
    assert config["anchor_after_run"] is True
    wrapper = home / "proj-trace.sh"
    verify = home / "proj-verify.sh"
    assert wrapper.exists() and verify.exists()
    assert stat.S_IMODE(wrapper.stat().st_mode) & stat.S_IXUSR
    # The first run really happened and is fully proven.
    result = store.verify(home / "store.jsonl")
    assert result.ok and result.count >= 3
    anchored = anchor_mod.verify_against_anchors(
        home / "store.jsonl", home / "anchors.jsonl")
    assert anchored.ok
    lines = (home / "store.jsonl").read_text()
    assert "hello record" in lines


def test_integrate_yes_with_no_command_writes_files_only(at_home, tmp_path):
    home = tmp_path / "integration"
    rc = integrate_mod.run_integrate(
        yes=True, home=str(home), project_dir=str(tmp_path),
        source="demo-proj", run_command="", say=lambda *a: None)
    assert rc == 0
    assert (home / "integration.json").exists()
    assert (home / "demo-proj-trace.sh").exists()
    assert store.verify(home / "store.jsonl").count == 0


def test_wrapper_traces_an_ad_hoc_command(at_home, tmp_path):
    home = tmp_path / "integration"
    project = tmp_path / "proj"
    project.mkdir()
    integrate_mod.run_integrate(
        yes=True, home=str(home), project_dir=str(project),
        source="proj", run_command="", say=lambda *a: None)
    import subprocess
    proc = subprocess.run(
        ["bash", str(home / "proj-trace.sh"), sys.executable, "-c",
         "print('ad hoc')"],
        capture_output=True, text=True,
        env={**os.environ, "AGENTTRACE_HOME": str(at_home)})
    assert proc.returncode == 0, proc.stderr
    result = store.verify(home / "store.jsonl")
    assert result.ok and result.count >= 3
    assert "ad hoc" in (home / "store.jsonl").read_text()
    # The generated verify script must work standalone, from anywhere —
    # it is the script an auditor is told to run.
    proc = subprocess.run(
        ["bash", str(home / "proj-verify.sh")],
        capture_output=True, text=True, cwd="/",
        env={**os.environ, "AGENTTRACE_HOME": str(at_home)})
    assert proc.returncode == 0, proc.stderr
    assert "Chain OK" in proc.stdout and "Anchor OK" in proc.stdout
