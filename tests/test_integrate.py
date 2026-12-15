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


def test_verify_on_empty_record_is_plain_not_a_traceback(at_home, tmp_path):
    # Cold-test find: integrate with no command, run the verify script
    # before any traced run -> raw ValueError traceback, exit 1.
    home = tmp_path / "integration"
    integrate_mod.run_integrate(
        yes=True, home=str(home), project_dir=str(tmp_path),
        source="proj", run_command="", say=lambda *a: None)
    import subprocess
    proc = subprocess.run(
        ["bash", str(home / "proj-verify.sh")],
        capture_output=True, text=True, cwd="/",
        env={**os.environ, "AGENTTRACE_HOME": str(at_home)})
    assert proc.returncode == 0, proc.stderr
    assert "Traceback" not in proc.stderr
    assert "empty" in proc.stdout


def test_empty_store_with_anchors_still_fails(at_home, tmp_path):
    # The benign empty case must not mask deletion: anchors recorded
    # events, the store has none -> verification fails.
    home = tmp_path / "integration"
    project = tmp_path / "proj"
    project.mkdir()
    integrate_mod.run_integrate(
        ask=_answers(str(home), str(project), "proj",
                     f"{sys.executable} -c \"print(1)\"", "y", "y", "y"),
        say=lambda *a: None)
    (home / "store.jsonl").write_text("")
    anchored = anchor_mod.verify_against_anchors(
        home / "store.jsonl", home / "anchors.jsonl")
    assert not anchored.ok
    assert "deleted" in anchored.detail


def test_signing_off_verify_script_does_not_cry_rewritten(at_home, tmp_path):
    # Cold-test find: declining signing left the verify script demanding
    # anchors that never exist -> permanent false "history rewritten".
    home = tmp_path / "integration"
    project = tmp_path / "proj"
    project.mkdir()
    rc = integrate_mod.run_integrate(
        ask=_answers(str(home), str(project), "proj", "", "n"),
        say=lambda *a: None)
    assert rc == 0
    import subprocess
    env = {**os.environ, "AGENTTRACE_HOME": str(at_home)}
    proc = subprocess.run(
        ["bash", str(home / "proj-trace.sh"), sys.executable, "-c",
         "print('unsigned')"], capture_output=True, text=True, env=env)
    assert proc.returncode == 0, proc.stderr
    proc = subprocess.run(
        ["bash", str(home / "proj-verify.sh")],
        capture_output=True, text=True, cwd="/", env=env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "Chain OK" in proc.stdout
    assert "rewritten" not in proc.stdout


def test_source_name_cannot_inject_shell_into_generated_scripts(
        at_home, tmp_path):
    # Cold-test find: a source name containing "$(...)" executed when
    # the generated trace script ran. Interpolated values are quoted.
    home = tmp_path / "integration"
    project = tmp_path / "proj"
    project.mkdir()
    marker = tmp_path / "pwned"
    evil = f'weird"$(touch {marker})"name'
    integrate_mod.run_integrate(
        ask=_answers(str(home), str(project), evil, "", "n"),
        say=lambda *a: None)
    scripts = list(home.glob("*-trace.sh"))
    assert len(scripts) == 1
    import subprocess
    proc = subprocess.run(
        ["bash", str(scripts[0]), sys.executable, "-c", "print('safe')"],
        capture_output=True, text=True,
        env={**os.environ, "AGENTTRACE_HOME": str(at_home)})
    assert proc.returncode == 0, proc.stderr
    assert not marker.exists()


def test_bad_project_folder_and_bad_quotes_are_plain_errors(
        at_home, tmp_path):
    # Cold-test finds: a nonexistent project folder was accepted
    # silently; an unmatched quote in the command crashed the wizard.
    out = []
    rc = integrate_mod.run_integrate(
        yes=True, home=str(tmp_path / "i1"),
        project_dir=str(tmp_path / "no-such-folder"),
        source="proj", run_command="", say=out.append)
    assert rc == 2
    assert not (tmp_path / "i1").exists()
    assert "can't find" in "\n".join(out)
    out = []
    rc = integrate_mod.run_integrate(
        yes=True, home=str(tmp_path / "i2"), project_dir=str(tmp_path),
        source="proj", run_command='python3 -c "unterminated',
        say=out.append)
    assert rc == 2
    assert not (tmp_path / "i2").exists()
    assert "unmatched quote" in "\n".join(out)
