"""Rekor public transparency-log witness (ci/REKOR_WITNESS_SPEC.md).

All HTTP goes through an injected fake transport implementing the
documented Rekor v1 shapes; no test touches the network. The RFC
6962 inclusion-proof verifier is tested against Merkle trees built
locally in this file with the RFC's own 0x00/0x01 hashing and
largest-power-of-two split.
"""

import base64
import hashlib
import json
from pathlib import Path

import pytest

from agenttrace import anchor, rekor, store, witness
from agenttrace.schema import new_event

KEY = "test-signing-key-0123456789abcdef"
LOG_ID = "c0ffee254a296f39a15a2e3c8b0d4e5f60718293a4b5c6d7e8f90123456789ab"


# ------------------------------------------------------------------
# RFC 6962 tree, built from the RFC definition (test-local oracle).

def _leaf(data: bytes) -> bytes:
    return hashlib.sha256(b"\x00" + data).digest()


def _mth(leaf_hashes: list[bytes]) -> bytes:
    if len(leaf_hashes) == 1:
        return leaf_hashes[0]
    k = 1
    while k * 2 < len(leaf_hashes):
        k *= 2
    return hashlib.sha256(
        b"\x01" + _mth(leaf_hashes[:k]) + _mth(leaf_hashes[k:])).digest()


def _audit_path(index: int, leaf_hashes: list[bytes]) -> list[bytes]:
    if len(leaf_hashes) == 1:
        return []
    k = 1
    while k * 2 < len(leaf_hashes):
        k *= 2
    if index < k:
        return _audit_path(index, leaf_hashes[:k]) + [_mth(leaf_hashes[k:])]
    return _audit_path(index - k, leaf_hashes[k:]) + [_mth(leaf_hashes[:k])]


def test_inclusion_proof_against_local_rfc6962_trees():
    for size in range(1, 10):
        leaves = [_leaf(f"leaf-{size}-{i}".encode()) for i in range(size)]
        root = _mth(leaves).hex()
        for index in range(size):
            path = [h.hex() for h in _audit_path(index, leaves)]
            assert rekor.verify_inclusion_proof(
                leaves[index], index, size, path, root), (size, index)
            # A wrong root fails, and so does a wrong leaf.
            assert not rekor.verify_inclusion_proof(
                leaves[index], index, size, path, "00" * 32)
            assert not rekor.verify_inclusion_proof(
                _leaf(b"impostor"), index, size, path, root)


def test_inclusion_proof_rejects_out_of_range_and_truncated():
    leaves = [_leaf(b"a"), _leaf(b"b"), _leaf(b"c")]
    root = _mth(leaves).hex()
    path = [h.hex() for h in _audit_path(0, leaves)]
    assert not rekor.verify_inclusion_proof(leaves[0], 3, 3, path, root)
    assert not rekor.verify_inclusion_proof(leaves[0], 0, 0, [], root)
    assert not rekor.verify_inclusion_proof(leaves[0], 0, 3, path[:-1], root)
    assert not rekor.verify_inclusion_proof(leaves[0], 0, 3, path, "zz")


# ------------------------------------------------------------------
# Fake Rekor transport: the documented v1 shapes, single-leaf tree.

class FakeRekor:
    def __init__(self):
        self.entries: dict[str, dict] = {}
        self.posts = 0

    def __call__(self, method, url, body):
        if method == "POST" and url.endswith("/api/v1/log/entries"):
            self.posts += 1
            proposed = json.loads(body)
            body_bytes = store.canonical(proposed).encode()
            uuid = hashlib.sha256(body_bytes).hexdigest()
            leaf = hashlib.sha256(b"\x00" + body_bytes).digest()
            entry = {
                "body": base64.b64encode(body_bytes).decode(),
                "integratedTime": 1767225600,
                "logID": LOG_ID,
                "logIndex": 0,
                "verification": {
                    "inclusionProof": {
                        "hashes": [],
                        "logIndex": 0,
                        "rootHash": leaf.hex(),
                        "treeSize": 1,
                        "checkpoint": "fake checkpoint",
                    },
                    "signedEntryTimestamp": "Zm9v",
                },
            }
            self.entries[uuid] = entry
            return 201, json.dumps({uuid: entry}).encode()
        if method == "GET" and "/api/v1/log/entries/" in url:
            uuid = url.rsplit("/", 1)[-1]
            if uuid in self.entries:
                return 200, json.dumps({uuid: self.entries[uuid]}).encode()
            return 404, b'{"message":"entry not found"}'
        return 404, b"not found"


# ------------------------------------------------------------------
# Store / anchor fixtures, mirroring test_ed25519_anchors.py.

def _events(n, trace_id="trace-rekor"):
    return [new_event(trace_id=trace_id, ts=f"2026-12-15T00:00:0{i}Z",
                      source="rekor", agent="rekor", type="run_started",
                      payload={"i": i}) for i in range(n)]


def _anchored(tmp_path, alg="ed25519"):
    path = tmp_path / "store.jsonl"
    store.append_events(path, _events(3))
    anchors = tmp_path / "anchors.jsonl"
    if alg == "ed25519":
        key = anchor.generate_ed25519_key()
        entry = anchor.anchor_store(path, anchors, alg="ed25519",
                                    ed25519_key=key, environment="test")
    else:
        entry = anchor.anchor_store(path, anchors, KEY, environment="test")
    return anchors, entry


@pytest.fixture()
def ed_anchor(tmp_path):
    return _anchored(tmp_path)


# ------------------------------------------------------------------
# proposed_entry

def test_proposed_entry_shape_and_pem(ed_anchor):
    _, entry = ed_anchor
    proposed = rekor.proposed_entry(entry)
    assert proposed["kind"] == "rekord"
    assert proposed["apiVersion"] == "0.0.1"
    spec = proposed["spec"]
    payload = json.loads(base64.b64decode(spec["data"]["content"]))
    expected = anchor._signature_payload(entry)
    assert payload == expected
    assert base64.b64decode(spec["data"]["content"]) == \
        store.canonical(expected).encode()
    assert spec["signature"]["content"] == entry["signature"]
    assert spec["signature"]["format"] == "x509"
    # The PEM public key decodes back to the anchor's raw key bytes.
    from cryptography.hazmat.primitives import serialization
    pem = base64.b64decode(spec["signature"]["publicKey"]["content"])
    public = serialization.load_pem_public_key(pem)
    raw = public.public_bytes(serialization.Encoding.Raw,
                              serialization.PublicFormat.Raw)
    assert raw == base64.b64decode(entry["public_key"])


def test_proposed_entry_refuses_hmac(tmp_path):
    _, entry = _anchored(tmp_path, alg="hmac")
    with pytest.raises(ValueError, match="HMAC"):
        rekor.proposed_entry(entry)


# ------------------------------------------------------------------
# publish / verify round trip

def test_publish_appends_chained_rekor_record(ed_anchor, tmp_path):
    anchors, entry = ed_anchor
    wpath = tmp_path / "witness.jsonl"
    fake = FakeRekor()
    record = rekor.publish_anchor(anchors, wpath, transport=fake)
    assert fake.posts == 1
    assert record["kind"] == "rekor"
    assert record["anchor_digest"] == witness.anchor_digest(entry)
    assert record["head"] == entry["head"]
    assert record["event_count"] == entry["event_count"]
    assert record["key_id"] == entry["key_id"]
    assert record["log_index"] == 0
    assert record["log_id"] == LOG_ID
    assert record["integrated_time"] == 1767225600
    assert record["rekor_uuid"] in fake.entries
    assert record["inclusion_proof"]["treeSize"] == 1
    assert record["prev_witness_hash"] is None
    # The witness chain (which verify_witness checks end to end,
    # including every record's anchor_digest) accepts the record.
    ok, detail = witness.verify_witness(anchors, wpath)
    assert ok, detail
    # And the record verifies against the (fake) live log.
    ok, detail = rekor.verify_rekor_record(record, anchors, transport=fake)
    assert ok, detail


def test_publish_chains_after_local_witness_record(ed_anchor, tmp_path):
    anchors, _ = ed_anchor
    wpath = tmp_path / "witness.jsonl"
    local = witness.witness_latest(anchors, wpath)
    record = rekor.publish_anchor(anchors, wpath, transport=FakeRekor())
    assert record["prev_witness_hash"] == local["witness_hash"]
    ok, detail = witness.verify_witness(anchors, wpath)
    assert ok, detail


def test_publish_duplicate_refused(ed_anchor, tmp_path):
    anchors, _ = ed_anchor
    wpath = tmp_path / "witness.jsonl"
    fake = FakeRekor()
    rekor.publish_anchor(anchors, wpath, transport=fake)
    with pytest.raises(ValueError, match="already published"):
        rekor.publish_anchor(anchors, wpath, transport=fake)
    assert fake.posts == 1  # refused before any second submission


def test_publish_hmac_anchor_refused(tmp_path):
    anchors, _ = _anchored(tmp_path, alg="hmac")
    wpath = tmp_path / "witness.jsonl"
    with pytest.raises(ValueError, match="HMAC"):
        rekor.publish_anchor(anchors, wpath, KEY, transport=FakeRekor())
    assert not wpath.exists()


def test_publish_server_rejection_raises_rekor_error(ed_anchor, tmp_path):
    anchors, _ = ed_anchor
    wpath = tmp_path / "witness.jsonl"

    def refusing(method, url, body):
        return 400, b'{"message":"invalid signature"}'

    with pytest.raises(rekor.RekorError, match="invalid signature"):
        rekor.publish_anchor(anchors, wpath, transport=refusing)
    assert not wpath.exists()


def test_publish_refuses_tampered_anchor_log(ed_anchor, tmp_path):
    anchors, _ = ed_anchor
    lines = anchors.read_text(encoding="utf-8").splitlines()
    entry = json.loads(lines[0])
    entry["event_count"] = 999
    anchors.write_text(json.dumps(entry) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="refusing to publish"):
        rekor.publish_anchor(anchors, tmp_path / "witness.jsonl",
                             transport=FakeRekor())


# ------------------------------------------------------------------
# fetch_entry + verify_rekor_record failures

def test_fetch_entry_roundtrip_and_missing(ed_anchor, tmp_path):
    anchors, _ = ed_anchor
    fake = FakeRekor()
    record = rekor.publish_anchor(anchors, tmp_path / "witness.jsonl",
                                  transport=fake)
    fetched = rekor.fetch_entry(record["rekor_uuid"], transport=fake)
    assert fetched["logIndex"] == 0 and fetched["logID"] == LOG_ID
    with pytest.raises(rekor.RekorError, match="404"):
        rekor.fetch_entry("0" * 64, transport=fake)


def test_verify_rekor_record_tampered_body_fails(ed_anchor, tmp_path):
    anchors, _ = ed_anchor
    fake = FakeRekor()
    record = rekor.publish_anchor(anchors, tmp_path / "witness.jsonl",
                                  transport=fake)
    # Rewrite the body Rekor holds: same envelope, different payload.
    stored = fake.entries[record["rekor_uuid"]]
    integrated = json.loads(base64.b64decode(stored["body"]))
    integrated["spec"]["data"]["content"] = base64.b64encode(
        b'{"forged":true}').decode()
    stored["body"] = base64.b64encode(
        store.canonical(integrated).encode()).decode()
    ok, detail = rekor.verify_rekor_record(record, anchors, transport=fake)
    assert not ok and "payload" in detail


def test_verify_rekor_record_log_index_mismatch_fails(ed_anchor, tmp_path):
    anchors, _ = ed_anchor
    fake = FakeRekor()
    record = rekor.publish_anchor(anchors, tmp_path / "witness.jsonl",
                                  transport=fake)
    forged = dict(record, log_index=7)
    ok, detail = rekor.verify_rekor_record(forged, anchors, transport=fake)
    assert not ok and "log index" in detail


def test_verify_rekor_record_unknown_anchor_fails(ed_anchor, tmp_path):
    anchors, _ = ed_anchor
    fake = FakeRekor()
    record = rekor.publish_anchor(anchors, tmp_path / "witness.jsonl",
                                  transport=fake)
    forged = dict(record, anchor_digest="0" * 64)
    ok, detail = rekor.verify_rekor_record(forged, anchors, transport=fake)
    assert not ok and "anchor_digest" in detail


def test_verify_accepts_rekors_canonical_hashed_form(tmp_path):
    # Observed on the live public log (2026-12-15): Rekor stores the
    # entry with spec.data.hash = sha256(artifact) INSTEAD of the
    # submitted spec.data.content. Verification must accept that
    # form — and still reject a hash for different data.
    import base64 as _b64
    import hashlib as _hl
    import json as _json
    anchors = tmp_path / "a.jsonl"
    witness_log = tmp_path / "w.jsonl"
    store_path = tmp_path / "s.jsonl"
    store.append_events(store_path, [new_event(
        trace_id="t", ts="2026-12-15T00:00:00+00:00", source="x",
        agent="x", type="run_started", payload={})])
    key = anchor.generate_ed25519_key()
    anchor.anchor_store(store_path, anchors, alg="ed25519",
                            ed25519_key=key)
    proposed = rekor.proposed_entry(
        anchor.load_anchor_entries(anchors)[-1])
    artifact = _b64.b64decode(proposed["spec"]["data"]["content"])
    body = {"kind": "hashedrekord", "apiVersion": "0.0.1", "spec": {
        "data": {"hash": {"algorithm": "sha256",
                          "value": _hl.sha256(artifact).hexdigest()}},
        "signature": proposed["spec"]["signature"]}}
    body_bytes = _json.dumps(body).encode()
    leaf = _hl.sha256(b"\x00" + body_bytes).digest()
    root = _hl.sha256(b"\x01" + leaf + leaf).hexdigest()
    fetched = {"logIndex": 0, "logID": "x",
               "body": _b64.b64encode(body_bytes).decode(),
               "verification": {"inclusionProof": {
                   "logIndex": 0, "rootHash": root, "treeSize": 2,
                   "hashes": [leaf.hex()]}}}
    record = {"rekor_uuid": "u" * 8, "log_index": 0,
              "anchor_digest": witness.anchor_digest(
                  anchor.load_anchor_entries(anchors)[-1])}

    def transport(method, url, body_):
        return 200, _json.dumps({"u" * 8: fetched}).encode()

    ok, detail = rekor.verify_rekor_record(record, anchors,
                                           transport=transport)
    assert ok, detail
    body["spec"]["data"]["hash"]["value"] = "0" * 64
    fetched["body"] = _b64.b64encode(_json.dumps(body).encode()).decode()
    ok, detail = rekor.verify_rekor_record(record, anchors,
                                           transport=transport)
    assert not ok and "hash does not match" in detail


def test_default_transport_connection_failure_names_endpoint():
    # Backlog 54: an offline Rekor call must name the endpoint and
    # the likely cause, mirroring the TSA message shape.
    import urllib.error
    import urllib.request

    from agenttrace import rekor as rekor_mod

    def _boom(request, timeout=None):
        raise urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))

    orig = urllib.request.urlopen
    urllib.request.urlopen = _boom
    try:
        try:
            rekor_mod.fetch_log_info(base_url="https://rekor.example.test")
            raise AssertionError("expected RekorError")
        except rekor_mod.RekorError as e:
            msg = str(e)
    finally:
        urllib.request.urlopen = orig
    assert "https://rekor.example.test/api/v1/log" in msg
    assert "firewall" in msg
