"""Backlog 56/57(3): inter-process store locking, torn-tail tolerance,
and LF-only record writes.

Round-2 scenario 15 reproduced the failure: 2 writers x 15 single-event
ingests into one store lost an event to a raw JSONDecodeError traceback
after a writer read a partially-written line. These tests pin the fix:
writers serialise on a sidecar lock, a torn final line is a named clean
error (never a traceback), and every JSONL append site in the package
opens with newline="" so Windows writes stay LF-only.
"""
import json
import multiprocessing as mp
from pathlib import Path

import pytest

from agenttrace import store
from agenttrace.schema import new_event

PKG = Path(store.__file__).parent


def _event(i, trace_id="trace-conc"):
    return new_event(trace_id=trace_id, ts=f"2026-12-29T00:00:{i:02d}Z",
                     source="test", agent="test", type="note",
                     payload={"i": i})


def _writer(path, start, count):
    for i in range(start, start + count):
        store.append_events(path, [_event(i)])


def test_concurrent_writers_lose_nothing(tmp_path):
    path = tmp_path / "store.jsonl"
    procs = [mp.Process(target=_writer, args=(str(path), k * 15, 15))
             for k in range(2)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(60)
        assert p.exitcode == 0
    result = store.verify(path)
    assert result.ok, result.detail
    assert result.count == 30
    seen = sorted(e["payload"]["i"] for e in store.load_events(path))
    assert seen == list(range(30))


def test_lock_timeout_is_a_clean_named_error(tmp_path):
    path = tmp_path / "store.jsonl"
    with store.store_lock(path):
        with pytest.raises(store.StoreLockError, match="could not acquire"):
            with store.store_lock(path, timeout=0.2):
                pass


def test_torn_final_line_verify_is_clean_not_traceback(tmp_path):
    path = tmp_path / "store.jsonl"
    store.append_events(path, [_event(1), _event(2)])
    with path.open("a", encoding="utf-8", newline="") as fh:
        fh.write('{"seq": 3, "prev_hash": "abc')  # partial write, no newline
    result = store.verify(path)
    assert not result.ok
    assert result.count == 2
    assert "torn final line" in result.detail


def test_torn_final_line_load_raises_named_error(tmp_path):
    path = tmp_path / "store.jsonl"
    store.append_events(path, [_event(1)])
    with path.open("a", encoding="utf-8", newline="") as fh:
        fh.write('{"seq": 2, "pre')
    with pytest.raises(store.TornStoreError, match="torn final line"):
        store.load_events(path)


def test_terminated_garbage_final_line_is_corruption_not_torn(tmp_path):
    """A newline-terminated line is complete by construction (writers
    append line + newline in one write), so its parse failure stays a
    loud corruption error, never torn-tail tolerance."""
    path = tmp_path / "store.jsonl"
    store.append_events(path, [_event(1)])
    with path.open("a", encoding="utf-8", newline="") as fh:
        fh.write('{"seq": 2, "pre\n')  # terminated -> complete -> corrupt
    with pytest.raises(json.JSONDecodeError):
        store.load_events(path)


def test_mid_store_corruption_still_fails_loudly(tmp_path):
    path = tmp_path / "store.jsonl"
    store.append_events(path, [_event(1), _event(2)])
    lines = path.read_text(encoding="utf-8").splitlines()
    lines[0] = '{"seq": 1, "pre'
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        store.load_events(path)


def test_all_jsonl_append_sites_are_lf_only():
    """Windows regression guard: text-mode appends without newline=""
    translate \\n to \\r\\n on Windows (install-smoke CI, backlog 57)."""
    offenders = []
    for py in sorted(PKG.rglob("*.py")):
        for n, line in enumerate(py.read_text(encoding="utf-8").splitlines(), 1):
            if '.open("a"' in line and 'newline=""' not in line:
                offenders.append(f"{py.relative_to(PKG)}:{n}: {line.strip()}")
    assert offenders == []
