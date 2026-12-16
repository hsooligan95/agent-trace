"""SIEM export (ci/SIEM_EXPORT_SPEC.md): CEF/HEC rendering of anchor
events, each carrying a live verification verdict.

The honesty rule is the point of these tests: a tampered store must
export verdict FAILED for its anchors -- never dropped, never OK --
and the webhook test posts to a real localhost HTTP server over a
real socket, not a mock.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from agenttrace import anchor, siem, store
from agenttrace.schema import new_event

KEY = "test-signing-key-not-a-real-secret"


def _events(n=4, trace_id="trace-siem"):
    return [new_event(trace_id=trace_id, ts=f"2026-11-21T00:00:0{i}Z",
                      source="agent-canary", agent="agent-canary",
                      type=f"e{i}", payload={"i": i}) for i in range(n)]


def _anchored_store(tmp_path):
    path = tmp_path / "store.jsonl"
    store.append_events(path, _events())
    anchors = tmp_path / "anchors.jsonl"
    entry = anchor.anchor_store(path, anchors, KEY, environment="test")
    return path, anchors, entry


def _ev(**overrides):
    ev = {"ts": "2026-11-21T00:00:00+00:00", "head": "ab" * 32,
          "event_count": 4, "key_id": "0123456789abcdef",
          "sig_alg": "hmac", "environment": "test",
          "trace_ids": ["trace-siem"], "verdict": "OK",
          "verdict_detail": "verified"}
    ev.update(overrides)
    return ev


# ------------------------------------------------------------------
# anchor_events + verdicts

def test_anchor_events_ok(tmp_path):
    path, anchors, entry = _anchored_store(tmp_path)
    events = siem.anchor_events(path, anchors, key=KEY)
    assert len(events) == 1
    ev = events[0]
    assert ev["head"] == entry["head"]
    assert ev["event_count"] == 4
    assert ev["key_id"] == anchor.key_id(KEY)
    assert ev["sig_alg"] == "hmac"
    assert ev["environment"] == "test"
    assert ev["trace_ids"] == ["trace-siem"]
    assert ev["ts"] == entry["anchored_at"]
    assert ev["verdict"] == "OK"


def test_anchor_events_tampered_store_fails(tmp_path):
    path, anchors, _ = _anchored_store(tmp_path)
    lines = path.read_text(encoding="utf-8").splitlines()
    tampered = json.loads(lines[1])
    tampered["payload"]["i"] = 999  # content changed, hashes now stale
    lines[1] = json.dumps(tampered)
    bad = tmp_path / "tampered.jsonl"
    bad.write_text("\n".join(lines) + "\n", encoding="utf-8")
    events = siem.anchor_events(bad, anchors, key=KEY)
    assert len(events) == 1  # exported, not dropped
    assert events[0]["verdict"] == "FAILED"
    assert "chain broken" in events[0]["verdict_detail"]


def test_anchor_events_wrong_key_fails(tmp_path):
    path, anchors, _ = _anchored_store(tmp_path)
    events = siem.anchor_events(
        path, anchors, key="another-key-that-is-long-enough")
    assert events[0]["verdict"] == "FAILED"


# ------------------------------------------------------------------
# CEF

def test_cef_format():
    line = siem.to_cef(_ev())
    assert line.startswith(
        "CEF:0|AgentTrace|AgentTrace|1.0|anchor|AnchorVerified|5|")
    for fragment in ("head=" + "ab" * 32, "keyId=0123456789abcdef",
                     "eventCount=4", "verdict=OK", "sigAlg=hmac"):
        assert fragment in line
    assert "\n" not in line


def test_cef_failed_severity():
    line = siem.to_cef(_ev(verdict="FAILED"))
    assert "|AnchorFailed|9|" in line
    assert "verdict=FAILED" in line


def test_cef_escaping():
    # Extension values: backslash, equals and newline are escaped.
    line = siem.to_cef(_ev(head="a\\b=c\nd"))
    assert "head=a\\\\b\\=c\\nd" in line
    assert "\n" not in line


# ------------------------------------------------------------------
# HEC

def test_hec_shape():
    hec = siem.to_hec(_ev())
    assert hec["sourcetype"] == "agenttrace:anchor"
    assert hec["source"] == "agenttrace"
    assert isinstance(hec["time"], float) and hec["time"] > 0
    assert hec["event"]["head"] == "ab" * 32
    assert hec["event"]["verdict"] == "OK"
    assert hec["event"]["trace_ids"] == ["trace-siem"]
    json.dumps(hec)  # must be JSON-serializable as-is


# ------------------------------------------------------------------
# export_siem + webhook

def test_export_siem_lines_and_file(tmp_path):
    path, anchors, _ = _anchored_store(tmp_path)
    summary = siem.export_siem(path, anchors, "cef", key=KEY)
    assert summary["exported"] == 1
    assert summary["verdicts"] == {"OK": 1, "FAILED": 0}
    assert summary["lines"][0].startswith("CEF:0|")
    out = tmp_path / "out.cef"
    summary = siem.export_siem(path, anchors, "hec", out=out, key=KEY)
    assert "lines" not in summary
    rows = [json.loads(l) for l in
            out.read_text(encoding="utf-8").splitlines()]
    assert rows[0]["sourcetype"] == "agenttrace:anchor"


def test_export_siem_bad_format(tmp_path):
    path, anchors, _ = _anchored_store(tmp_path)
    with pytest.raises(ValueError):
        siem.export_siem(path, anchors, "syslog", key=KEY)


class _Receiver(BaseHTTPRequestHandler):
    received = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        type(self).received.append(
            (self.headers.get("Content-Type"), body.decode("utf-8")))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


def test_webhook_posts_hec_to_real_server(tmp_path):
    _Receiver.received = []
    server = HTTPServer(("127.0.0.1", 0), _Receiver)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/hec"
        path, anchors, entry = _anchored_store(tmp_path)
        summary = siem.export_siem(path, anchors, "cef",
                                   webhook=url, key=KEY)
        assert summary["webhook_status"] == 200
    finally:
        server.shutdown()
        server.server_close()
    assert len(_Receiver.received) == 1
    content_type, body = _Receiver.received[0]
    assert content_type == "application/json"
    rows = [json.loads(l) for l in body.splitlines()]
    assert rows[0]["sourcetype"] == "agenttrace:anchor"
    assert rows[0]["event"]["head"] == entry["head"]
    assert rows[0]["event"]["verdict"] == "OK"


def test_webhook_http_failure_is_clean_runtime_error(tmp_path):
    server = HTTPServer(("127.0.0.1", 0), _Receiver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        # _Receiver answers 200; use a handler that 500s instead.
        class Fail(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(500)
                self.end_headers()

            def log_message(self, *args):
                pass
        server2 = HTTPServer(("127.0.0.1", 0), Fail)
        threading.Thread(target=server2.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server2.server_address[1]}/hec"
            path, anchors, _ = _anchored_store(tmp_path)
            with pytest.raises(RuntimeError, match="HTTP 500"):
                siem.export_siem(path, anchors, "hec",
                                 webhook=url, key=KEY)
        finally:
            server2.shutdown()
            server2.server_close()
    finally:
        server.shutdown()
        server.server_close()
