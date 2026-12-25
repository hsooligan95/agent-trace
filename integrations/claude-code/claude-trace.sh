#!/bin/sh
# claude-trace.sh -- run Claude Code and leave drop lines behind.
#
#   AGENTTRACE_DROP=drop.jsonl AGENTTRACE_TRACE_ID=trace-my-task \
#       claude-trace.sh -p "do the thing"
#
# Every argument goes to `claude` unchanged. Session start/finish come from
# emit-drop.sh; commands, edits, test runs and refusals come from the
# session's own transcript. The prompt is not recorded. The exit code is
# claude's own. Import with:
#   agenttrace ingest --store STORE --drop DROP --source claude-lane
here=$(cd "$(dirname "$0")" && pwd)
. "$here/../hermes/emit-drop.sh"
export AGENTTRACE_SOURCE="${AGENTTRACE_SOURCE:-claude-lane}"
export AGENTTRACE_DROP="${AGENTTRACE_DROP:-./agenttrace-drop.jsonl}"
session=$(cat /proc/sys/kernel/random/uuid 2>/dev/null || uuidgen)
export AGENTTRACE_TRACE_ID="${AGENTTRACE_TRACE_ID:-trace-claude-$session}"

agenttrace_emit run_started "{\"command\": \"claude\", \"session_id\": \"$session\"}"
claude --session-id "$session" "$@"
rc=$?
agenttrace_emit run_finished "{\"command\": \"claude\", \"session_id\": \"$session\", \"exit_code\": $rc}"
for transcript in "$HOME"/.claude/projects/*/"$session".jsonl; do
    if [ -f "$transcript" ]; then
        "${PYTHON:-python3}" -m agenttrace.producers.claude_code "$transcript" \
            --drop "$AGENTTRACE_DROP" --trace-id "$AGENTTRACE_TRACE_ID" \
            --source "$AGENTTRACE_SOURCE" >&2
    else
        echo "claude-trace: no transcript for session $session; only start and finish were recorded" >&2
    fi
done
exit $rc
