"""The Hermes/shell emitter kit (integrations/hermes/emit-drop.sh):
source it, emit lines the way a dispatch wrapper would, ingest the
drop file, and the store must verify with the events in time order.
"""

import json
import subprocess
from pathlib import Path

from agenttrace import ingest, store

REPO = Path(__file__).resolve().parent.parent
EMIT = REPO / "integrations" / "hermes" / "emit-drop.sh"


def test_shell_emitter_lines_ingest_and_verify(tmp_path):
    drop = tmp_path / "hermes.jsonl"
    script = (
        f". {EMIT}\n"
        f"export AGENTTRACE_DROP={drop}\n"
        "export AGENTTRACE_TRACE_ID=trace-hermes-test\n"
        "export AGENTTRACE_SOURCE=hermes\n"
        "agenttrace_emit dispatch_started "
        "'{\"model\": \"nvidia/nemotron-3-ultra\", \"tier\": \"standard\"}'\n"
        "agenttrace_emit dispatch_finished '{\"exit_code\": 0}'\n"
    )
    proc = subprocess.run(["sh", "-c", script],
                          capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr

    lines = [json.loads(l) for l in
             drop.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert [l["type"] for l in lines] == ["dispatch_started",
                                          "dispatch_finished"]
    assert all(l["trace_id"] == "trace-hermes-test" for l in lines)
    assert all(l["source"] == "hermes" for l in lines)

    target = tmp_path / "store.jsonl"
    added, skipped = ingest.ingest_drop_into_store(target, drop)
    assert (added, skipped) == (2, 0)
    assert store.verify(target).ok
    events = store.load_events(target)
    assert [e["type"] for e in events] == ["dispatch_started",
                                           "dispatch_finished"]
    assert events[0]["payload"]["model"] == "nvidia/nemotron-3-ultra"
    # Re-ingest is a no-op (idempotent drop ids).
    added, skipped = ingest.ingest_drop_into_store(target, drop)
    assert (added, skipped) == (0, 2)
