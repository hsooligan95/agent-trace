"""Claude Code producer: a session transcript becomes drop lines."""

import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

from agenttrace import ingest, store
from agenttrace.producers import claude_code
from agenttrace.redact import redact_event

REPO = Path(__file__).resolve().parent.parent
SID = "11111111-2222-3333-4444-555555555555"


def row(kind, content, ts, **extra):
    return {"type": kind, "timestamp": f"2026-12-25T00:00:{ts:02d}.000Z",
            "sessionId": SID, "version": "2.1.358",
            "message": {"role": kind, "model": "claude-opus-5-6",
                        "content": content}, **extra}


def use(id_, name, ts, **args):
    return row("assistant", [{"type": "tool_use", "id": id_, "name": name,
                              "input": args}], ts)


def result(id_, text, ts, error=False, **extra):
    return row("user", [{"type": "tool_result", "tool_use_id": id_,
                         "content": text, "is_error": error}], ts, **extra)


@pytest.fixture()
def transcript(tmp_path):
    blob = use("t1", "Bash", 0, command="ls secret-output")
    blob.update(type="api-request-blob")
    blob_result = result("t1", "x", 0)
    blob_result.update(type="api-request-blob")
    for r in (blob, blob_result):
        del r["timestamp"]
    rows = [
        blob, blob_result,
        row("user", "do the thing, my private words", 1),
        use("t1", "Bash", 2, command="ls secret-output"),
        result("t1", "TOP-SECRET-OUTPUT", 3),
        use("t2", "Bash", 4, command="python -m pytest -q"),
        result("t2", "....\n12 passed, 1 warning in 0.5s", 5),
        use("t3", "Edit", 6, file_path="/x/a.py", old_string="PRIVATE-OLD",
            new_string="PRIVATE-NEW"),
        result("t3", "ok", 7),
        use("t4", "Bash", 8, command="false"),
        result("t4", "Exit code 3\nboom", 9, error=True),
        use("t5", "Bash", 10, command="rm -rf /"),
        result("t5", "denied", 11, error=True, permissionDecision={
            "decision": "reject", "source": "config",
            "reasonCode": "safetyCheck"}),
        use("t6", "WebSearch", 12, query="PRIVATE-QUERY"),
        result("t6", "ok", 13),
        use("t7", "Bash", 14, command="sleep 99"),
    ]
    path = tmp_path / "session.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows)
                    + '{"type": "assis')  # live file, half-written tail
    return path


def lines(drop):
    return [json.loads(l) for l in drop.read_text().splitlines()]


def test_session_maps_to_drop_lines(transcript, tmp_path):
    drop = tmp_path / "drop.jsonl"
    assert claude_code.emit(transcript, drop, trace_id="trace-pass") == 7
    got = lines(drop)
    assert [e["type"] for e in got] == [
        "session_started", "command_run", "test_run", "file_changed",
        "command_run", "policy_decision", "tool_call"]
    assert {e["source"] for e in got} == {"claude-lane"}
    assert {e["trace_id"] for e in got} == {"trace-pass"}
    assert [e["ts"][-7:-5] for e in got] == [
        "02", "03", "05", "07", "09", "11", "13"]
    assert got[0]["payload"]["model"] == "claude-opus-5-6"
    assert got[2]["payload"]["summary"] == "12 passed, 1 warning in 0.5s"
    assert got[3]["payload"]["path"] == "/x/a.py"
    assert got[4]["payload"]["exit_code"] == 3
    assert got[5]["payload"]["effect"] == "deny"
    assert got[5]["payload"]["reason"] == "safetyCheck"


def test_activity_only_drops_command_text(transcript, tmp_path):
    import hashlib
    drop = tmp_path / "drop.jsonl"
    assert claude_code.emit(transcript, drop, trace_id="t",
                            activity_only=True) == 7
    got = lines(drop)
    text = drop.read_text()
    for content in ("secret-output", "pytest -q", "rm -rf", "sleep 99"):
        assert content not in text
    assert all("command" not in e["payload"] for e in got)
    runs = [e for e in got
            if e["type"] in ("command_run", "test_run", "policy_decision")]
    assert [e["payload"]["program"] for e in runs] == [
        "ls", "python", "false", "rm"]
    assert runs[0]["payload"]["command_sha256"] == hashlib.sha256(
        b"ls secret-output").hexdigest()
    # outcomes survive: exit codes and test summaries are not content
    assert runs[1]["payload"]["summary"] == "12 passed, 1 warning in 0.5s"
    assert runs[2]["payload"]["exit_code"] == 3


def test_program_names_the_program():
    assert claude_code._program("FOO=1 sudo /usr/bin/git commit") == "git"
    assert claude_code._program("ls -la") == "ls"
    assert claude_code._program("") is None


def test_outputs_prompts_and_file_contents_are_never_captured(
        transcript, tmp_path):
    drop = tmp_path / "drop.jsonl"
    claude_code.emit(transcript, drop, trace_id="t")
    text = drop.read_text()
    for private in ("TOP-SECRET-OUTPUT", "PRIVATE", "private words", "boom"):
        assert private not in text


def test_emit_is_append_only_and_idempotent(transcript, tmp_path):
    drop, record = tmp_path / "drop.jsonl", tmp_path / "store.jsonl"
    claude_code.emit(transcript, drop, trace_id="t")
    first = drop.read_text()
    assert claude_code.emit(transcript, drop, trace_id="t") == 0
    assert ingest.ingest_drop_into_store(record, drop) == (7, 0)
    # the session goes on: the pending call finishes
    good = transcript.read_text().rsplit("\n", 1)[0]
    transcript.write_text(good + "\n" + json.dumps(result("t7", "", 15)) + "\n")
    assert claude_code.emit(transcript, drop, trace_id="t") == 1
    assert drop.read_text().startswith(first)
    assert ingest.ingest_drop_into_store(record, drop) == (1, 7)
    assert store.verify(record).ok


def test_query_line_says_what_happened(transcript, tmp_path):
    from agenttrace.query import summarize_event
    drop, record = tmp_path / "drop.jsonl", tmp_path / "store.jsonl"
    claude_code.emit(transcript, drop, trace_id="t")
    ingest.ingest_drop_into_store(record, drop)
    text = [summarize_event(e) for e in store.load_events(record)]
    assert text[1] == "ls secret-output"
    assert text[2] == "[12 passed, 1 warning in 0.5s] python -m pytest -q"
    assert text[3] == "/x/a.py"
    assert text[4] == "[exit 3] false"
    assert text[5] == "REFUSED (safetyCheck): rm -rf /"


@pytest.mark.parametrize("secret", [
    "ghp_" + "a1B2" * 9, "github_pat_" + "a1B2" * 12,
    "sk-ant-api03-" + "a1B2" * 10, "sk-proj-" + "a1B2" * 10,
    "xoxb-1234567890-abcdefghij", "AIza" + "a1B2c" * 7,
    "eyJhbGciOiJI.eyJzdWIiOiIx.SflKxwRJSMeK",
    "Authorization: Bearer abcdef0123456789abcdef"])
def test_api_tokens_are_scrubbed(secret):
    out = redact_event({"payload": {"command": f"curl -H '{secret}' x"}})
    assert secret not in json.dumps(out)
    assert "[REDACTED:API-TOKEN]" in out["payload"]["command"]


def test_ordinary_text_is_not_mistaken_for_a_token():
    text = "task-list sk-learn bearer of news, risk-based ghp_ x.y.z"
    out = redact_event({"payload": {"t": text}})
    assert out["payload"]["t"] == text


def test_drop_file_itself_is_scrubbed(transcript, tmp_path):
    token = "ghp_" + "a1B2" * 9
    rows = [use("s1", "Bash", 1, command=f"export T={token}"),
            result("s1", "", 2)]
    transcript.write_text("".join(json.dumps(r) + "\n" for r in rows))
    drop = tmp_path / "d.jsonl"
    claude_code.emit(transcript, drop, trace_id="t")
    assert token not in drop.read_text()


@pytest.mark.parametrize("code", [0, 7])
def test_wrapper_records_a_whole_session(tmp_path, code):
    """claude-trace.sh around a stand-in `claude` that writes the
    transcript where the real one does."""
    home, bin_ = tmp_path / "home", tmp_path / "bin"
    bin_.mkdir()
    fake = bin_ / "claude"
    rows = [use("w1", "Bash", 1, command="echo hi"), result("w1", "hi", 2)]
    fake.write_text(
        "#!/bin/sh\n[ \"$1\" = --session-id ] || exit 99\n"
        "mkdir -p \"$HOME/.claude/projects/p\"\n"
        "cat > \"$HOME/.claude/projects/p/$2.jsonl\" <<'X'\n"
        + "".join(json.dumps(r) + "\n" for r in rows) + f"X\nexit {code}\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    drop = tmp_path / "drop.jsonl"
    import sys
    env = {**os.environ, "HOME": str(home), "PYTHONPATH": str(REPO),
           "PATH": f"{bin_}:{os.environ['PATH']}", "PYTHON": sys.executable,
           "AGENTTRACE_DROP": str(drop), "AGENTTRACE_TRACE_ID": "trace-w"}
    done = subprocess.run(
        ["sh", str(REPO / "integrations/claude-code/claude-trace.sh"),
         "-p", "PRIVATE prompt"], env=env, capture_output=True, text=True)
    assert done.returncode == code, done.stderr
    record = tmp_path / "s.jsonl"
    ingest.ingest_drop_into_store(record, drop)
    events = store.load_events(record)
    assert sorted(e["type"] for e in events) == [
        "command_run", "run_finished", "run_started", "session_started"]
    assert {e["source"] for e in events} == {"claude-lane"}
    fin = next(e for e in events if e["type"] == "run_finished")
    assert fin["payload"]["exit_code"] == code
    assert "PRIVATE" not in drop.read_text()
