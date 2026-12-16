"""Evidence pack + bundle: the pack is generated from a verification
run, so a tampered record can only ever produce a NOT VERIFIED pack.
"""
import json
import zipfile

from agenttrace import anchor, evidence, store
from agenttrace.cli import main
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


def test_pack_verified(tmp_path):
    s, a = _anchored_store(tmp_path)
    report = evidence.gather(s, a, key=KEY)
    assert evidence.verified(report)
    pack = evidence.render_markdown(report)
    assert "Verdict: VERIFIED" in pack
    assert "EU AI Act Art. 12" in pack
    assert "AU-9" in pack
    assert "Failed runs" in pack
    assert "None — every recorded run" in pack


def test_pack_names_failed_runs(tmp_path):
    s = tmp_path / "store.jsonl"
    evs = _events()
    evs.append(new_event(trace_id="trace-ev", ts="2026-11-21T00:02:00Z",
                         source="agent-canary", agent="agent-canary",
                         type="run_finished", payload={"exit_code": 3}))
    store.append_events(s, evs)
    pack = evidence.render_markdown(evidence.gather(s))
    assert "| 3 |" in pack  # the exit code, in the failed-runs table


def test_tampered_store_only_produces_not_verified(tmp_path):
    s, a = _anchored_store(tmp_path)
    lines = s.read_text().splitlines()
    lines[1] = lines[1].replace('"i": 1', '"i": 99')
    s.write_text("\n".join(lines) + "\n")
    report = evidence.gather(s, a, key=KEY)
    assert not evidence.verified(report)
    pack = evidence.render_markdown(report)
    assert "NOT VERIFIED" in pack
    assert "no inventory follows" in pack


def test_cli_evidence_exit_codes(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("AGENTTRACE_SIGNING_KEY", KEY)
    s, a = _anchored_store(tmp_path)
    out = tmp_path / "pack.md"
    rc = main(["evidence", "--store", str(s), "--anchors", str(a),
               "--out", str(out)])
    assert rc == 0
    assert "Verdict: VERIFIED" in out.read_text()
    lines = s.read_text().splitlines()
    lines[0] = lines[0].replace('"i": 0', '"i": 42')
    s.write_text("\n".join(lines) + "\n")
    rc = main(["evidence", "--store", str(s), "--anchors", str(a),
               "--out", str(out)])
    assert rc == 1
    assert "NOT VERIFIED" in out.read_text()


def test_extension_state_is_verified_with_the_tail_declared(tmp_path):
    s, a = _anchored_store(tmp_path)
    store.append_events(s, _events(2, trace_id="trace-ev"))
    report = evidence.gather(s, a, key=KEY)
    assert report["anchor_state"] == "extension"
    assert evidence.verified(report)
    pack = evidence.render_markdown(report)
    assert "anchored through event 4 of 7" in pack
    assert "not yet signed" in pack


def test_pack_reports_cost_and_redaction_evidence(tmp_path):
    s = tmp_path / "store.jsonl"
    evs = _events()
    evs.append(new_event(trace_id="trace-ev", ts="2026-11-21T00:03:00Z",
                         source="agent-canary", agent="agent-canary",
                         type="llm_call",
                         payload={"cost_usd": 1.25, "total_tokens": 900,
                                  "note": "card [REDACTED:CARD] used"}))
    store.append_events(s, evs)
    pack = evidence.render_markdown(evidence.gather(s))
    assert "$1.25" in pack
    assert "fired 1 time(s)" in pack


def test_html_pack_embeds_record_and_verifier(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTTRACE_SIGNING_KEY", KEY)
    s, a = _anchored_store(tmp_path)
    out = tmp_path / "pack.html"
    rc = main(["evidence", "--store", str(s), "--anchors", str(a),
               "--format", "html", "--out", str(out)])
    assert rc == 0
    html = out.read_text()
    assert 'id="at-events"' in html and 'id="at-anchors"' in html
    assert "runVerification" in html
    assert "BROWSER VERDICT" in html
    assert "GENERATOR'S VERDICT" in html


def test_bundle_contents(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTTRACE_SIGNING_KEY", KEY)
    s, a = _anchored_store(tmp_path)
    z = tmp_path / "bundle.zip"
    rc = main(["bundle", "--store", str(s), "--anchors", str(a),
               "--out", str(z)])
    assert rc == 0
    with zipfile.ZipFile(z) as zf:
        names = set(zf.namelist())
        assert {"store.jsonl", "anchors.jsonl", "evidence-pack.md",
                "VERIFY.md", "RETENTION.md"} <= names
        retention = zf.read("RETENTION.md").decode()
        assert "Retain until at least" in retention
        assert "Verdict: VERIFIED" in zf.read("evidence-pack.md").decode()
        verify_md = zf.read("VERIFY.md").decode()
        assert "agenttrace verify" in verify_md
