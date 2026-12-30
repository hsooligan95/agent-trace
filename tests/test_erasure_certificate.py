"""Backlog 60: the erasure certificate.

erase_subject has always appended an erasure_receipt. It now also
appends an erasure_certificate: a chained event citing the receipt by
seq and enumerating EVERY copy class of the record -- store, anchors,
witness log, evidence packs, SIEM/OTel exports -- with each class's
disposition. Classes outside the store are named EXTERNAL with the
holder action required, instead of the certificate pretending the
store was the only copy. Certificates are re-derived and checked by
erasure.erasure_certificates and surface in erasure_report, where an
invalid certificate fails the verdict.
"""
from datetime import datetime, timezone

import pytest

from agenttrace import erasure, store
from agenttrace.schema import new_event


def _setup_with_subject(tmp_path, subject="alice"):
    s = tmp_path / "s.jsonl"
    k = tmp_path / "keyring.json"
    erasure.add_subject_key(k, subject)
    now = datetime.now(timezone.utc).isoformat()
    event = new_event(trace_id="t", ts=now, source="alpha", agent="x",
                      type="run_started", payload={"note": "secret"})
    erasure.append_subject_event(s, event, subject, k)
    return s, k


def test_erase_emits_certificate_citing_the_receipt(tmp_path):
    s, k = _setup_with_subject(tmp_path)
    receipt = erasure.erase_subject(s, k, "alice")
    certs = erasure.erasure_certificates(s)
    assert len(certs) == 1
    cert = certs[0]
    assert cert["valid"], cert["problems"]
    assert cert["receipt_seq"] == receipt["seq"]
    assert cert["subject_ref"] == receipt["payload"]["subject_ref"]
    classes = {c["class"]: c for c in cert["copies"]}
    assert set(classes) == {"store", "anchors", "witness_log",
                            "evidence_packs", "siem_otel_exports"}
    assert classes["store"]["status"] == "shredded"
    assert classes["anchors"]["status"] == "retained-no-content"
    assert classes["evidence_packs"]["status"] == "external"
    assert "MUST destroy" in classes["evidence_packs"]["disposition"]
    assert store.verify(s).ok


def test_certificate_event_follows_receipt_in_chain(tmp_path):
    s, k = _setup_with_subject(tmp_path)
    receipt = erasure.erase_subject(s, k, "alice")
    events = store.load_events(s)
    cert_event = events[receipt["seq"]]  # seq is 1-based; next position
    assert cert_event["type"] == erasure.TYPE_CERTIFICATE
    assert cert_event["seq"] == receipt["seq"] + 1


def test_forged_certificate_is_flagged(tmp_path):
    """A certificate citing a receipt that does not exist (or whose
    fields disagree) must not assess as valid."""
    s, k = _setup_with_subject(tmp_path)
    erasure.erase_subject(s, k, "alice")
    from agenttrace import attest
    attest._record(s, erasure.TYPE_CERTIFICATE, {
        "subject_ref": "0" * 64, "receipt_seq": 999,
        "events_shredded": 1, "key_fingerprint": "deadbeef",
        "copies": erasure._copy_classes(1, "deadbeef"),
        "certified_at": datetime.now(timezone.utc).isoformat(),
    })
    certs = erasure.erasure_certificates(s)
    assert len(certs) == 2
    forged = [c for c in certs if c["receipt_seq"] == 999][0]
    assert not forged["valid"]
    assert any("does not name an erasure_receipt" in p
               for p in forged["problems"])


def test_certificate_missing_copy_class_is_flagged(tmp_path):
    s, k = _setup_with_subject(tmp_path)
    receipt = erasure.erase_subject(s, k, "alice")
    from agenttrace import attest
    attest._record(s, erasure.TYPE_CERTIFICATE, {
        "subject_ref": receipt["payload"]["subject_ref"],
        "receipt_seq": receipt["seq"],
        "events_shredded": receipt["payload"]["events_shredded"],
        "key_fingerprint": receipt["payload"]["key_fingerprint"],
        "copies": [{"class": "store", "status": "shredded",
                    "disposition": "only the store is mentioned"}],
        "certified_at": datetime.now(timezone.utc).isoformat(),
    })
    certs = erasure.erasure_certificates(s)
    incomplete = [c for c in certs if not c["valid"]]
    assert len(incomplete) == 1
    assert any("evidence_packs" in p for p in incomplete[0]["problems"])


def test_report_carries_certificates(tmp_path):
    s, k = _setup_with_subject(tmp_path)
    erasure.erase_subject(s, k, "alice")
    report = erasure.erasure_report(s, k)
    assert report["verdict"] == "VERIFIED"
    assert len(report["certificates"]) == 1
    assert report["certificates"][0]["valid"]
