import hashlib
import json

from agenttrace import accesslog, store
from agenttrace.schema import new_event


def _events(n=3, trace_id="trace-access"):
    return [new_event(trace_id=trace_id, ts=f"2026-12-15T00:00:0{i}Z",
                      source="agent-canary", agent="agent-canary",
                      type=f"e{i}", payload={"i": i}) for i in range(n)]


def _make_store(tmp_path, n=3):
    path = tmp_path / "store.jsonl"
    store.append_events(path, _events(n))
    return path


def _artifact(tmp_path, name="pack.md", body="# evidence pack\n"):
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return path


def test_log_path_convention(tmp_path):
    store_path = tmp_path / "store.jsonl"
    assert accesslog.access_log_path(store_path) == \
        tmp_path / "store.jsonl.access.jsonl"


def test_record_two_accesses_and_verify(tmp_path):
    store_path = _make_store(tmp_path)
    artifact = _artifact(tmp_path)
    head = store.load_events(store_path)[-1]["hash"]

    first = accesslog.record_access(store_path, action="evidence",
                                    artifact_path=artifact, actor="alice")
    second = accesslog.record_access(store_path, action="bundle",
                                     actor="bob")

    assert first["seq"] == 1 and second["seq"] == 2
    assert first["prev_hash"] is None
    assert second["prev_hash"] == first["hash"]
    assert first["actor"] == "alice" and second["actor"] == "bob"
    assert first["action"] == "evidence"
    assert first["artifact"] == "pack.md"
    assert second["artifact"] is None
    assert second["artifact_sha256"] is None

    # Artifact hash matches the file's real sha256.
    real_sha = hashlib.sha256(artifact.read_bytes()).hexdigest()
    assert first["artifact_sha256"] == real_sha

    # Store head/count pinned at record time.
    assert first["store_head"] == head
    assert first["store_events"] == 3
    assert second["store_head"] == head

    entries = accesslog.read_access_log(store_path)
    assert [e["seq"] for e in entries] == [1, 2]
    ok, detail = accesslog.verify_access_log(store_path)
    assert ok, detail


def test_tampered_actor_fails_naming_seq(tmp_path):
    store_path = _make_store(tmp_path)
    accesslog.record_access(store_path, action="evidence", actor="alice")
    accesslog.record_access(store_path, action="bundle", actor="bob")
    log_path = accesslog.access_log_path(store_path)
    lines = log_path.read_text(encoding="utf-8").splitlines()
    entry = json.loads(lines[1])
    entry["actor"] = "mallory"  # alter the receipt, keep its stored hash
    lines[1] = json.dumps(entry)
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    ok, detail = accesslog.verify_access_log(store_path)
    assert not ok
    assert "seq 2" in detail


def test_deleted_middle_entry_fails(tmp_path):
    store_path = _make_store(tmp_path)
    for i in range(3):
        accesslog.record_access(store_path, action="evidence",
                                actor=f"actor{i}")
    log_path = accesslog.access_log_path(store_path)
    lines = log_path.read_text(encoding="utf-8").splitlines()
    del lines[1]
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    ok, detail = accesslog.verify_access_log(store_path)
    assert not ok
    assert "seq" in detail


def test_missing_log_verifies_as_no_access_log(tmp_path):
    store_path = _make_store(tmp_path)
    assert accesslog.read_access_log(store_path) == []
    ok, detail = accesslog.verify_access_log(store_path)
    assert ok
    assert detail == "no access log"
