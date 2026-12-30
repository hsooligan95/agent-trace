"""Crypto-shredded erasure (ci/ERASURE_SPEC.md): per-subject
AES-256-GCM keys at capture, key destruction as erasure, an in-band
receipt — and the chain intact throughout."""
import hashlib
import os
import stat
from datetime import datetime, timezone

import pytest

from agenttrace import erasure, store
from agenttrace.schema import new_event

DISTINCTIVE = "ZQXW-distinctive-secret-payload-9182"


def _event(payload, type="run_started"):
    now = datetime.now(timezone.utc).isoformat()
    return new_event(trace_id="t", ts=now, source="alpha", agent="x",
                     type=type, payload=payload)


def _setup(tmp_path, subject="alice"):
    s = tmp_path / "s.jsonl"
    k = tmp_path / "keyring.json"
    fp = erasure.add_subject_key(k, subject)
    return s, k, fp


def test_subject_ref_is_domain_separated_sha256():
    expect = hashlib.sha256(
        "agenttrace-subject:alice".encode("utf-8")).hexdigest()
    assert erasure.subject_ref("alice") == expect
    assert erasure.subject_ref("alice") != erasure.subject_ref("bob")


def test_key_fingerprint_is_sha256_prefix():
    key = bytes(range(32))
    assert erasure.key_fingerprint(key) == \
        hashlib.sha256(key).hexdigest()[:16]


def test_load_keyring_missing_file_is_empty(tmp_path):
    assert erasure.load_keyring(tmp_path / "nope.json") == {}


def test_keyring_file_mode_is_600(tmp_path):
    k = tmp_path / "sub" / "keyring.json"
    erasure.add_subject_key(k, "alice")
    assert stat.S_IMODE(os.stat(k).st_mode) == 0o600
    # Still 600 after a rewrite (second subject added).
    erasure.add_subject_key(k, "bob")
    assert stat.S_IMODE(os.stat(k).st_mode) == 0o600


def test_add_subject_key_refuses_overwrite(tmp_path):
    k = tmp_path / "keyring.json"
    erasure.add_subject_key(k, "alice")
    with pytest.raises(ValueError):
        erasure.add_subject_key(k, "alice")


def test_append_without_key_raises_key_unavailable(tmp_path):
    s = tmp_path / "s.jsonl"
    with pytest.raises(erasure.KeyUnavailable):
        erasure.append_subject_event(
            s, _event({"note": DISTINCTIVE}), "ghost",
            tmp_path / "keyring.json")


def test_encrypted_event_round_trips_through_decrypt(tmp_path):
    s, k, _ = _setup(tmp_path)
    original = _event({"note": DISTINCTIVE, "amount": 42})
    stored = erasure.append_subject_event(s, original, "alice", k)
    # The caller's event was not mutated.
    assert original["payload"] == {"note": DISTINCTIVE, "amount": 42}
    # The stored payload is an envelope, not the plaintext.
    assert stored["payload"]["__enc"] == "v1"
    assert stored["payload"]["subject_ref"] == erasure.subject_ref("alice")
    keyring = erasure.load_keyring(k)
    restored = erasure.decrypt_event(stored, keyring)
    assert restored["payload"] == {"note": DISTINCTIVE, "amount": 42}
    restored_all = erasure.decrypt_events([stored], keyring)
    assert restored_all[0]["payload"]["amount"] == 42


def test_store_file_never_contains_the_plaintext(tmp_path):
    s, k, _ = _setup(tmp_path)
    erasure.append_subject_event(
        s, _event({"note": DISTINCTIVE}), "alice", k)
    raw = s.read_text(encoding="utf-8")
    assert DISTINCTIVE not in raw
    assert "alice" not in raw


def test_chain_verifies_with_envelopes_in_it(tmp_path):
    s, k, _ = _setup(tmp_path)
    erasure.append_subject_event(s, _event({"n": 1}), "alice", k)
    store.append_events(s, [_event({"plain": True})])
    erasure.append_subject_event(s, _event({"n": 2}), "alice", k)
    assert store.verify(s).ok


def test_decrypt_leaves_plaintext_events_unchanged(tmp_path):
    s, k, _ = _setup(tmp_path)
    store.append_events(s, [_event({"plain": True})])
    ev = store.load_events(s)[-1]
    assert erasure.decrypt_event(ev, erasure.load_keyring(k)) is ev


def test_tampered_ciphertext_raises(tmp_path):
    s, k, _ = _setup(tmp_path)
    stored = erasure.append_subject_event(
        s, _event({"note": DISTINCTIVE}), "alice", k)
    ct = stored["payload"]["ct"]
    flipped = ("A" if ct[0] != "A" else "B") + ct[1:]
    stored["payload"] = {**stored["payload"], "ct": flipped}
    with pytest.raises(Exception):
        erasure.decrypt_event(stored, erasure.load_keyring(k))


def test_erase_subject_shreds_and_records_a_receipt(tmp_path):
    s, k, fp = _setup(tmp_path)
    erasure.append_subject_event(
        s, _event({"note": DISTINCTIVE}), "alice", k)
    erasure.append_subject_event(s, _event({"n": 2}), "alice", k)
    receipt = erasure.erase_subject(s, k, "alice")
    # Chain still verifies; the receipt is followed by the erasure
    # certificate (backlog 60) as the stored last event.
    assert store.verify(s).ok
    assert receipt["type"] == "erasure_receipt"
    assert receipt["trace_id"] == "attest"
    assert receipt["hash"] == store.load_events(s)[-2]["hash"]
    assert store.load_events(s)[-1]["type"] == "erasure_certificate"
    assert receipt["payload"]["subject_ref"] == \
        erasure.subject_ref("alice")
    assert receipt["payload"]["events_shredded"] == 2
    assert receipt["payload"]["key_fingerprint"] == fp
    assert receipt["payload"]["method"] == (
        "crypto-shredding: per-subject AES-256-GCM key destroyed")
    assert "erased_at" in receipt["payload"]
    # The receipt carries no subject identifier.
    assert "alice" not in s.read_text(encoding="utf-8")
    # The key is gone from the keyring, on disk and in memory.
    assert "alice" not in k.read_text(encoding="utf-8")
    assert erasure.load_keyring(k) == {}
    # And the shredded events are permanently undecryptable.
    sealed = store.load_events(s)[0]
    with pytest.raises(erasure.KeyUnavailable):
        erasure.decrypt_event(sealed, erasure.load_keyring(k))


def test_zero_match_erasure_is_refused(tmp_path):
    s, k, _ = _setup(tmp_path)
    store.append_events(s, [_event({"note": DISTINCTIVE})])
    with pytest.raises(ValueError, match="nothing to shred"):
        erasure.erase_subject(s, k, "alice")
    # The refusal happened before any destruction: key intact,
    # no receipt appended.
    assert "alice" in erasure.load_keyring(k)
    assert [e["type"] for e in store.load_events(s)] == ["run_started"]


def test_erasure_of_one_subject_leaves_another_decryptable(tmp_path):
    s = tmp_path / "s.jsonl"
    k = tmp_path / "keyring.json"
    erasure.add_subject_key(k, "alice")
    erasure.add_subject_key(k, "bob")
    erasure.append_subject_event(
        s, _event({"note": "alice-secret-9182"}), "alice", k)
    bob_ev = erasure.append_subject_event(
        s, _event({"note": "bob-secret-9182"}), "bob", k)
    erasure.erase_subject(s, k, "alice")
    assert store.verify(s).ok
    keyring = erasure.load_keyring(k)
    assert set(keyring) == {"bob"}
    restored = erasure.decrypt_event(bob_ev, keyring)
    assert restored["payload"] == {"note": "bob-secret-9182"}
    alice_ev = store.load_events(s)[0]
    with pytest.raises(erasure.KeyUnavailable):
        erasure.decrypt_event(alice_ev, keyring)


def test_append_subject_event_from_store_loaded_event(tmp_path):
    """Regression (2026-12-29): re-capturing an event that had been
    loaded from a store carried its stale seq / prev_hash / hash into
    append_subject_event; the new store's hash was computed with the
    stale hash still in the entry, sealing an event that failed
    verification at its own seq. append_subject_event must strip the
    store-assigned fields so store-loaded sources just work."""
    src = tmp_path / "src.jsonl"
    store.append_events(src, [_event({"n": 1}), _event({"n": 2})])
    loaded = store.load_events(src)
    assert "hash" in loaded[0] and "seq" in loaded[0]  # store-assigned
    dst, k, _ = _setup(tmp_path)
    stored = erasure.append_subject_event(dst, loaded[0], "alice", k)
    result = store.verify(dst)
    assert result.ok, result.detail
    assert stored["seq"] == 1
    # The re-captured event decrypts normally...
    keyring = erasure.load_keyring(k)
    restored = erasure.decrypt_event(stored, keyring)
    assert restored["payload"] == {"n": 1}
    # ...and erases normally, chain intact throughout.
    erasure.erase_subject(dst, k, "alice")
    assert store.verify(dst).ok
    with pytest.raises(erasure.KeyUnavailable):
        erasure.decrypt_event(store.load_events(dst)[0],
                              erasure.load_keyring(k))
