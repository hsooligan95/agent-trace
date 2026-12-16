"""RFC 3161 timestamping, tested against a LOCAL TSA (openssl with a
throwaway timeStamping cert) — no network, and the same code path the
real FreeTSA round trip takes, with send_request swapped at the seam.
"""
import subprocess
from pathlib import Path

import pytest

from agenttrace import anchor, store, tsa
from agenttrace.schema import new_event

KEY = "test-signing-key-not-a-real-secret"

TSA_CNF = """[ tsa ]
default_tsa = tsa_config1
[ tsa_config1 ]
dir = {dir}
serial = $dir/tsaserial
signer_cert = $dir/tsa-cert.pem
signer_key = $dir/tsa-key.pem
signer_digest = sha256
default_policy = 1.2.3.4.1
digests = sha256
accuracy = secs:1
ordering = yes
tsa_name = yes
ess_cert_id_chain = no
"""


@pytest.fixture(scope="module")
def local_tsa(tmp_path_factory):
    d = tmp_path_factory.mktemp("tsa")
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048",
         "-keyout", str(d / "tsa-key.pem"), "-out", str(d / "tsa-cert.pem"),
         "-days", "3650", "-nodes", "-subj", "/CN=AgentTrace Test TSA",
         "-addext", "extendedKeyUsage=critical,timeStamping"],
        check=True, capture_output=True)
    (d / "tsaserial").write_text("01\n")
    (d / "ts.cnf").write_text(TSA_CNF.format(dir=d))

    def reply(req_bytes: bytes, url: str, timeout: int = 20) -> bytes:
        q = d / "req.tsq"
        q.write_bytes(req_bytes)
        out = d / "resp.tsr"
        r = subprocess.run(
            ["openssl", "ts", "-reply", "-config", str(d / "ts.cnf"),
             "-queryfile", str(q), "-out", str(out)],
            capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        return out.read_bytes()

    return d, reply


def test_round_trip_and_ca_verification(local_tsa, monkeypatch):
    d, reply = local_tsa
    monkeypatch.setattr(tsa, "send_request", reply)
    stamp = tsa.timestamp_signature(b"a-real-anchor-signature",
                                    "https://local-tsa.invalid/tsr")
    assert stamp["time"] and stamp["token"]
    # signature_bytes() must reproduce the stamped bytes from the hex
    # form an HMAC anchor entry stores.
    entry = {"sig_alg": "hmac",
             "signature": b"a-real-anchor-signature".hex(),
             "tsa": stamp}
    state, detail = tsa.verify_timestamp(entry, cafile=str(d / "tsa-cert.pem"))
    assert state == "verified", detail
    state, detail = tsa.verify_timestamp(entry)
    assert state == "imprint-ok", detail


def test_token_for_other_signature_is_a_mismatch(local_tsa, monkeypatch):
    d, reply = local_tsa
    monkeypatch.setattr(tsa, "send_request", reply)
    stamp = tsa.timestamp_signature(b"signature-one", "https://x/tsr")
    entry = {"sig_alg": "hmac",
             "signature": b"signature-TWO".hex(), "tsa": stamp}
    state, _ = tsa.verify_timestamp(entry)
    assert state == "mismatch"


def test_anchor_with_tsa_still_verifies(local_tsa, monkeypatch, tmp_path):
    d, reply = local_tsa
    monkeypatch.setattr(tsa, "send_request", reply)
    s, a = tmp_path / "s.jsonl", tmp_path / "a.jsonl"
    store.append_events(s, [new_event(
        trace_id="t", ts="2026-11-21T00:00:00Z", source="x", agent="x",
        type="run_started", payload={})])
    entry = anchor.anchor_store(s, a, KEY, environment="test",
                                tsa_url="https://local-tsa.invalid/tsr")
    assert "token" in entry["tsa"]
    result = anchor.verify_anchor_log(a, KEY)
    assert result.ok, result.detail
    strict = anchor.verify_against_anchors(s, a, KEY)
    assert strict.ok, strict.detail


def test_tsa_failure_is_recorded_not_fatal(monkeypatch, tmp_path):
    def dead(req, url, timeout=20):
        raise tsa.TSAError("TSA request failed: connection refused")
    monkeypatch.setattr(tsa, "send_request", dead)
    s, a = tmp_path / "s.jsonl", tmp_path / "a.jsonl"
    store.append_events(s, [new_event(
        trace_id="t", ts="2026-11-21T00:00:00Z", source="x", agent="x",
        type="run_started", payload={})])
    entry = anchor.anchor_store(s, a, KEY, environment="test",
                                tsa_url="https://dead.invalid/tsr")
    assert "connection refused" in entry["tsa"]["error"]
    assert anchor.verify_anchor_log(a, KEY).ok
    state, _ = tsa.verify_timestamp(entry)
    assert state == "error"


def test_parse_reply_text_fractional_seconds_freetsa_format():
    # Regression: real FreeTSA replies stamp fractional seconds
    # ("Dec 16 03:06:54.83 2026 GMT"); the stored time must be
    # ISO 8601, not the raw openssl string.
    from agenttrace import tsa
    info = tsa._parse_reply_text(
        "Status: Granted.\nTime stamp: Dec 16 03:06:54.83 2026 GMT\n")
    assert info["time"] == "2026-12-16T03:06:54.830000+00:00"
    whole = tsa._parse_reply_text("Time stamp: Dec 16 03:06:54 2026 GMT\n")
    assert whole["time"] == "2026-12-16T03:06:54+00:00"
