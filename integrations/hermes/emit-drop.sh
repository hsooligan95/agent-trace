# emit-drop.sh -- AgentTrace drop emitter for shell-driven agents.
#
# For agents orchestrated from shell (Hermes dispatch scripts, cron
# wrappers, CI glue): no Python on the emitting side, per
# INTEGRATION.md Step 2. Source this file, then call:
#
#     agenttrace_emit <type> '<json-payload>'
#
# Each call appends ONE loose drop line to the drop file:
# $AGENTTRACE_DROP when set, else ./agenttrace-drop.jsonl. The line
# carries type, payload, an ISO-8601 UTC timestamp, and -- when the
# wrapper exported them -- the run's trace id and source
# ($AGENTTRACE_TRACE_ID / $AGENTTRACE_SOURCE), so events emitted
# inside an `agenttrace-run` invocation join that run automatically.
# Lines are single-line JSON built with printf only; the payload
# argument must already be a JSON object literal.
#
# Ingest the drop file into a store with:
#
#     agenttrace ingest --store <store.jsonl> --drop <drop-file> \
#         --source <name>
#
# Ingest is idempotent (per-line drop_id), so re-ingesting a grown
# drop file adds only its new lines.

agenttrace_emit() {
    _at_type="$1"
    _at_payload="${2:-{\}}"
    _at_drop="${AGENTTRACE_DROP:-./agenttrace-drop.jsonl}"
    _at_ts="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    _at_trace=""
    _at_source=""
    [ -n "${AGENTTRACE_TRACE_ID:-}" ] && \
        _at_trace="\"trace_id\": \"${AGENTTRACE_TRACE_ID}\", "
    [ -n "${AGENTTRACE_SOURCE:-}" ] && \
        _at_source="\"source\": \"${AGENTTRACE_SOURCE}\", "
    printf '{"type": "%s", %s%s"ts": "%s", "payload": %s}\n' \
        "$_at_type" "$_at_trace" "$_at_source" "$_at_ts" "$_at_payload" \
        >> "$_at_drop"
}
