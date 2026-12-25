"""All six AU-2 event types can be recorded by following INTEGRATION.md.

Runs the documented snippet itself, so the page cannot drift from what
the coverage check accepts.
"""

import importlib.util
import os
import re
import subprocess
from pathlib import Path

from agenttrace import ingest, store

REPO = Path(__file__).resolve().parent.parent


def test_documented_snippet_covers_all_six_au2_types(tmp_path):
    text = (REPO / "INTEGRATION.md").read_text(encoding="utf-8")
    snippet = re.search(r"```bash au2\n(.*?)```", text, re.DOTALL)[1]
    drop = tmp_path / "drop.jsonl"
    subprocess.run(
        ["sh", "-ec", ". integrations/hermes/emit-drop.sh\n" + snippet],
        cwd=REPO, check=True,
        env={**os.environ, "AGENTTRACE_DROP": str(drop),
             "AGENTTRACE_SOURCE": "docs"})
    record = tmp_path / "store.jsonl"
    ingest.ingest_drop_into_store(record, drop)
    spec = importlib.util.spec_from_file_location(
        "au2", REPO / "checks" / "au2_coverage.py")
    au2 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(au2)
    verdicts = {r["category"]: r["verdict"]
                for r in au2.check(store.load_events(record))}
    assert verdicts == dict.fromkeys("abcdef", "PASS")
    assert store.verify(record).ok
