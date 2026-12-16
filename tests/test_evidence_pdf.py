"""Signable PDF evidence pack: the bytes must be a parseable PDF
(correct xref, real page objects), the signature block must print the
cross-check values, and a broken record must produce a prominently
NOT VERIFIED pack -- never a clean-looking one.
"""
import re

from agenttrace import anchor, evidence, store
from agenttrace.pdf import render_pdf
from agenttrace.schema import new_event

KEY = "test-signing-key-not-a-real-secret"


def _events(n=3, trace_id="trace-ev"):
    evs = [new_event(trace_id=trace_id, ts=f"2026-11-21T00:00:0{i}Z",
                     source="agent-canary", agent="agent-canary",
                     type="run_started", payload={"i": i}) for i in range(n)]
    evs.append(new_event(trace_id=trace_id, ts="2026-11-21T00:01:00Z",
                         source="agent-canary", agent="agent-canary",
                         type="run_finished", payload={"exit_code": 0}))
    return evs


def _anchored_store(tmp_path):
    s = tmp_path / "store.jsonl"
    a = tmp_path / "anchors.jsonl"
    store.append_events(s, _events())
    anchor.anchor_store(s, a, KEY, environment="test")
    return s, a


def _assert_valid_pdf(data: bytes) -> int:
    """Minimal structural parse: header/EOF, and every xref offset
    actually points at its object. Returns the page count."""
    assert data.startswith(b"%PDF-1.4")
    assert data.rstrip().endswith(b"%%EOF")
    xref_at = int(re.search(rb"startxref\s+(\d+)", data).group(1))
    assert data[xref_at:xref_at + 4] == b"xref"
    lines = data[xref_at:].split(b"\n")
    first, count = lines[1].split()
    assert int(first) == 0
    count = int(count)
    assert lines[2].strip() == b"0000000000 65535 f"
    for num in range(1, count):
        entry = lines[2 + num]
        offset = int(entry.split()[0])
        header = f"{num} 0 obj".encode()
        assert data[offset:offset + len(header)] == header, (
            f"xref offset for object {num} does not point at it")
    trailer = re.search(rb"<< /Size (\d+) /Root 1 0 R >>", data)
    assert trailer and int(trailer.group(1)) == count
    pages = len(re.findall(rb"/Type /Page[^s]", data))
    assert pages >= 1
    return pages


def test_pdf_is_parseable_and_multipage(tmp_path):
    s, a = _anchored_store(tmp_path)
    report = evidence.gather(s, a, key=KEY)
    data = render_pdf(report)
    pages = _assert_valid_pdf(data)
    assert pages >= 2  # pack body + signature page


def test_pdf_carries_pack_substance_and_signature_block(tmp_path):
    s, a = _anchored_store(tmp_path)
    report = evidence.gather(s, a, key=KEY)
    data = render_pdf(report)
    # Content streams are uncompressed: the text is greppable.
    for needle in (b"AgentTrace evidence pack", b"VERIFIED",
                   b"CONTROL MAPPING", b"EU AI Act Art. 12",
                   b"SOC 2 CC7.3", b"AUDITOR SIGNATURE BLOCK",
                   b"Auditor name:", b"Organization:", b"Date:",
                   # parens are escaped in PDF literal strings
                   b"Verdict \\(accept / accept with findings / reject\\):",
                   b"Signature:"):
        assert needle in data, needle
    head = report["events"][-1]["hash"]
    assert head.encode() in data  # full head hash printed for cross-check
    assert f"Event count: {report['event_count']}".encode() in data
    anchor_head = report["anchor"]["head"]
    assert anchor_head.encode() in data  # latest anchor's signed head
    assert report["generated_at"].encode() in data


def test_not_verified_pack_is_prominently_labelled(tmp_path):
    s, a = _anchored_store(tmp_path)
    lines = s.read_text().splitlines()
    lines[1] = lines[1].replace('"i": 1', '"i": 99')
    s.write_text("\n".join(lines) + "\n")
    report = evidence.gather(s, a, key=KEY)
    assert not evidence.verified(report)
    data = render_pdf(report)
    _assert_valid_pdf(data)
    assert data.count(b"NOT VERIFIED") >= 3  # banner + watermark + block
    assert b"DO NOT SIGN AS VERIFIED" in data


def test_pdf_prints_witness_and_tsa_references(tmp_path):
    s, a = _anchored_store(tmp_path)
    report = evidence.gather(s, a, key=KEY)
    report["witness_records"] = [{
        "kind": "rekor", "log_index": 12345678,
        "rekor_uuid": "24296fb24b8ad77aabc123",
        "anchor_digest": "ab" * 32, "witness_hash": "cd" * 32,
        "witnessed_at": "2026-11-21T00:05:00Z",
    }]
    report["anchor"] = dict(report["anchor"], tsa={
        "time": "2026-11-21 00:04:00 UTC", "url": "https://freetsa.org/tsr"})
    data = render_pdf(report)
    _assert_valid_pdf(data)
    assert b"Rekor transparency log: log index 12345678" in data
    assert b"RFC 3161 trusted timestamp" in data
    assert b"Independent verification references:" in data
