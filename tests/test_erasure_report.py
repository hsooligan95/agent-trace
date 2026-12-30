"""Erasure verification report: re-verify every erasure_receipt in a
store — chain intact, destroyed key absent, ciphertext still sealed,
counts matching — and render a signable Markdown attestation."""
import json
import shutil
from datetime import datetime, timezone

from agenttrace import erasure, store
from agenttrace.schema import new_event


def _event(payload, type="run_started"):
    now = datetime.now(timezone.utc).isoformat()
    return new_event(trace_id="t", ts=now, source="alpha", agent="x",
                     type=type, payload=payload)


def _erased_store(tmp_path, subject="alice", n=3):
    s = tmp_path / "s.jsonl"
    k = tmp_path / "keyring.json"
    fp = erasure.add_subject_key(k, subject)
    for i in range(n):
        erasure.append_subject_event(
            s, _event({"note": f"secret-{i}"}), subject, k)
    receipt = erasure.erase_subject(s, k, subject)
    return s, k, fp, receipt


def test_report_verifies_a_completed_erasure(tmp_path):
    s, k, fp, receipt = _erased_store(tmp_path)
    report = erasure.erasure_report(s, k)
    assert report["chain_ok"] is True
    assert report["verdict"] == "VERIFIED"
    assert report["receipt_count"] == 1
    assert report["event_count"] == 5  # +1: the erasure certificate (backlog 60)
    assert report["head_hash"] == store.load_events(s)[-1]["hash"]
    (entry,) = report["receipts"]
    assert entry["seq"] == receipt["seq"]
    assert entry["subject_ref"] == erasure.subject_ref("alice")
    assert entry["key_fingerprint"] == fp
    assert entry["events_shredded"] == 3
    assert entry["sealed_events_found"] == 3
    assert entry["key_status"] == "KEY ABSENT"
    assert entry["decrypt_attempts_failed"] == 3
    assert entry["decrypt_succeeded"] == 0
    assert entry["status"] == "VERIFIED"
    assert entry["findings"] == []


def test_report_without_keyring_is_unconfirmable(tmp_path):
    s, k, _, _ = _erased_store(tmp_path)
    report = erasure.erasure_report(s)
    assert report["verdict"] == "UNCONFIRMABLE"
    (entry,) = report["receipts"]
    assert entry["key_status"] == "KEYRING NOT PROVIDED"
    assert entry["status"] == "UNCONFIRMABLE"
    # Ciphertext still fails to decrypt with no key at all.
    assert entry["decrypt_attempts_failed"] == 3
    assert any("keyring" in f for f in entry["findings"])


def test_report_fails_when_the_destroyed_key_still_lives(tmp_path):
    s = tmp_path / "s.jsonl"
    k = tmp_path / "keyring.json"
    backup = tmp_path / "keyring-backup.json"
    erasure.add_subject_key(k, "alice")
    for i in range(2):
        erasure.append_subject_event(
            s, _event({"note": f"secret-{i}"}), "alice", k)
    shutil.copy(k, backup)  # a surviving copy of the key
    erasure.erase_subject(s, k, "alice")
    report = erasure.erasure_report(s, backup)
    assert report["verdict"] == "FAILED"
    (entry,) = report["receipts"]
    assert entry["key_status"] == "KEY STILL PRESENT"
    assert entry["status"] == "FAILED"
    # With the key alive the payloads decrypt again.
    assert entry["decrypt_succeeded"] == 2
    assert entry["decrypt_attempts_failed"] == 0


def test_store_with_no_receipts_is_a_plain_finding(tmp_path):
    s = tmp_path / "s.jsonl"
    store.append_events(s, [_event({"plain": True})])
    report = erasure.erasure_report(s, tmp_path / "keyring.json")
    assert report["chain_ok"] is True
    assert report["receipts"] == []
    assert report["receipt_count"] == 0
    assert report["verdict"] == "NO ERASURES RECORDED"
    text = erasure.render_erasure_report(report)
    assert "NO ERASURES RECORDED" in text
    assert "No erasures recorded" in text


def test_broken_chain_fails_the_whole_report(tmp_path):
    s, k, _, _ = _erased_store(tmp_path)
    lines = s.read_text(encoding="utf-8").splitlines()
    tampered = json.loads(lines[0])
    tampered["payload"]["ct"] = "AAAA" + tampered["payload"]["ct"][4:]
    lines[0] = json.dumps(tampered)
    s.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert not store.verify(s).ok
    report = erasure.erasure_report(s, k)
    assert report["chain_ok"] is False
    assert report["verdict"] == "FAILED"
    (entry,) = report["receipts"]
    assert entry["status"] == "FAILED"
    assert any("chain" in f for f in entry["findings"])


def test_count_mismatch_is_a_finding_not_silence(tmp_path):
    s, k, _, _ = _erased_store(tmp_path, n=3)
    # A fresh key for the same subject, then one more sealed event:
    # the store now holds 4 sealed events against a receipt claiming 3.
    erasure.add_subject_key(k, "alice")
    erasure.append_subject_event(s, _event({"note": "late"}), "alice", k)
    report = erasure.erasure_report(s, k)
    (entry,) = report["receipts"]
    assert entry["events_shredded"] == 3
    assert entry["sealed_events_found"] == 4
    assert entry["status"] == "FAILED"
    assert any("count mismatch" in f for f in entry["findings"])


def test_other_subjects_erasure_does_not_block_verification(tmp_path):
    s = tmp_path / "s.jsonl"
    k = tmp_path / "keyring.json"
    erasure.add_subject_key(k, "alice")
    erasure.add_subject_key(k, "bob")
    erasure.append_subject_event(s, _event({"n": 1}), "alice", k)
    bob_ev = erasure.append_subject_event(s, _event({"n": 2}), "bob", k)
    erasure.erase_subject(s, k, "alice")
    report = erasure.erasure_report(s, k)
    assert report["verdict"] == "VERIFIED"
    # Bob's data is untouched by alice's verified erasure.
    restored = erasure.decrypt_event(bob_ev, erasure.load_keyring(k))
    assert restored["payload"] == {"n": 2}


def test_rendered_report_is_a_signable_attestation(tmp_path):
    s, k, fp, _ = _erased_store(tmp_path)
    report = erasure.erasure_report(s, k)
    text = erasure.render_erasure_report(report)
    assert text.startswith("# AgentTrace erasure verification report")
    # Record identification.
    assert report["head_hash"] in text
    assert "Events in store: 5" in text  # +1: the erasure certificate (backlog 60)
    # Per-receipt table.
    assert "| Receipt seq |" in text
    assert fp in text
    assert "KEY ABSENT" in text
    assert "VERIFIED" in text
    # Method statement, per the spec.
    assert "crypto-shredding" in text
    assert "ci/ERASURE_SPEC.md" in text
    assert "AES-256-GCM" in text
    # Honest limits, no overclaim.
    assert "evidence FOR an erasure attestation" in text
    assert "not a declaration of GDPR compliance" in text
    assert "Metadata is not erased" in text
    assert "Plaintext events are not erased" in text
    assert "Keyring backups defeat erasure" in text
    # Timestamp and signature block.
    assert report["generated_at"] in text
    assert "Operator:" in text
    assert "Data Protection Officer:" in text
    assert text.endswith("\n")
    assert "\r" not in text
