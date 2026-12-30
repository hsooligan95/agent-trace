"""Claude Code producer: a session transcript becomes drop lines.

Claude Code already writes every session to
``~/.claude/projects/<project>/<session>.jsonl``. This reads that file
and appends drop lines (INTEGRATION.md Step 2) for what the session DID:

    session_started   model and Claude Code version
    command_run       each shell command and its exit code
    test_run          the same, when the output ends in a test summary
    file_changed      each file written or edited (path only)
    policy_decision   each tool call the permission system refused
    tool_call         any other tool (name only)

Never captured: prompts, model text, command output, file contents.
Commands are scrubbed (agenttrace.redact) before they reach the drop
file, then again at ingest. A file changed by a shell command shows up
as that command, not as file_changed.

With ``--activity-only`` the drop lines carry activity metadata only:
a shell command becomes the program it ran plus the command's SHA-256
(no command text at all), so a store built this way can be watched
live without any session content riding along. Exit codes and test
summaries are still recorded — they are outcomes, not content.

The drop file is append-only and re-running adds only what is new, so
it is safe to run repeatedly on a live session:

    python -m agenttrace.producers.claude_code SESSION.jsonl \\
        --drop drop.jsonl --trace-id trace-my-task
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

from ..redact import redact_event

SOURCE = "claude-lane"
MAX_TEXT = 2000
_EDITORS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
_SUMMARY = re.compile(
    r"^=*\s*(\d+ (?:passed|failed)\b.*?|\d+/\d+ (?:self-test groups )?PASS|"
    r"test result: .*)\s*=*$", re.MULTILINE)
_EXIT = re.compile(r"Exit code (\d+)")


def _rows(path):
    for line in Path(path).read_text(encoding="utf-8").split("\n"):
        try:
            row = json.loads(line)
        except ValueError:
            continue  # blank, or the half-written tail of a live session
        if isinstance(row, dict):
            yield row


def _text(content) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text", "") for b in content or []
                     if isinstance(b, dict))


def _program(command: str) -> str | None:
    """The program a shell command ran: first real token, basename only.

    Leading ``VAR=value`` assignments and ``sudo`` are skipped. Quoting
    is not parsed — this names the program, it does not model the shell.
    """
    for token in command.split():
        if token == "sudo" or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", token):
            continue
        return token.rsplit("/", 1)[-1] or None
    return None


def _event(call: dict, block: dict, row: dict,
           activity_only: bool = False) -> tuple[str, dict]:
    name, args = call["name"], call.get("input") or {}
    payload = {"tool": name}
    if name == "Bash":
        command = str(args.get("command", ""))
        if activity_only:
            payload["program"] = _program(command)
            payload["command_sha256"] = hashlib.sha256(
                command.encode()).hexdigest()
        else:
            payload["command"] = command[:MAX_TEXT]
            if len(command) > MAX_TEXT:
                payload["command_chars"] = len(command)
                payload["command_sha256"] = hashlib.sha256(
                    command.encode()).hexdigest()
    elif name in _EDITORS:
        payload["path"] = args.get("file_path") or args.get("notebook_path")
    decision = row.get("permissionDecision") or {}
    if decision.get("decision") == "reject":
        return "policy_decision", {
            **payload, "effect": "deny", "decided_by": decision.get("source"),
            "reason": decision.get("reasonCode")}
    failed = bool(block.get("is_error"))
    if name == "Bash":
        output = _text(block.get("content"))
        code = _EXIT.match(output)
        payload["exit_code"] = int(code[1]) if code else (None if failed else 0)
        summary = _SUMMARY.findall(output)
        if summary:
            return "test_run", {**payload, "summary": summary[-1]}
        return "command_run", payload
    payload["ok"] = not failed
    return ("file_changed" if name in _EDITORS else "tool_call"), payload


def session_lines(transcript, trace_id: str, source: str = SOURCE,
                  activity_only: bool = False):
    """Yield one drop line per completed fact, in transcript order."""
    calls: dict[str, dict] = {}
    started = False
    for row in _rows(transcript):
        message = row.get("message")
        # Other row types (request blobs) repeat messages with no time.
        if row.get("type") not in ("user", "assistant") or \
                not isinstance(message, dict):
            continue

        def line(kind, key, payload):
            payload = {"session_id": row.get("sessionId"), "key": key, **payload}
            return {"type": kind, "trace_id": trace_id, "source": source,
                    "agent": "claude-code", "ts": row.get("timestamp"),
                    "payload": redact_event({"payload": payload})["payload"]}

        if not started and row.get("type") == "assistant":
            started = True
            yield line("session_started", f"session:{row.get('sessionId')}", {
                "model": message.get("model"),
                "claude_code_version": row.get("version")})
        content = message.get("content")
        for block in content if isinstance(content, list) else []:
            if block.get("type") == "tool_use":
                calls[block["id"]] = block
            elif block.get("type") == "tool_result":
                call = calls.pop(block.get("tool_use_id"), None)
                if call:
                    yield line(*_with_key(
                        call, _event(call, block, row, activity_only)))


def _with_key(call, event):
    kind, payload = event
    return kind, call["id"], payload


def emit(transcript, drop, *, trace_id: str, source: str = SOURCE,
         activity_only: bool = False) -> int:
    """Append the lines `drop` does not hold yet; return how many."""
    drop = Path(drop)
    known = {(r.get("payload") or {}).get("key") for r in _rows(drop)} \
        if drop.exists() else set()
    fresh = [e for e in session_lines(transcript, trace_id, source,
                                      activity_only)
             if e["payload"]["key"] not in known]
    with drop.open("a", encoding="utf-8", newline="") as fh:
        for event in fresh:
            fh.write(json.dumps(event) + "\n")
    return len(fresh)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("transcript", nargs="+")
    ap.add_argument("--drop", required=True)
    ap.add_argument("--trace-id", required=True)
    ap.add_argument("--source", default=SOURCE)
    ap.add_argument("--activity-only", action="store_true",
                    help="record activity metadata only: shell commands "
                         "become program name + SHA-256, never text")
    args = ap.parse_args(argv)
    for path in args.transcript:
        added = emit(path, args.drop, trace_id=args.trace_id,
                     source=args.source, activity_only=args.activity_only)
        print(f"{Path(path).stem}: {added} new drop line(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
