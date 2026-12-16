"""Rekor checkpoint (signed tree head) verification
(ci/REKOR_CHECKPOINT_SPEC.md).

The signed-note fixtures are built in the exact C2SP format the
live public log serves — origin / tree size / base64 root hash,
blank line, "— <name> <base64(hint || signature)>" — signed with
self-generated keys (EC P-256 like the live log, and Ed25519).
No test touches the network; the live proof is a separate,
manual acceptance step recorded in the spec.
"""

import base64
import hashlib
import json

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey)

from agenttrace import anchor, rekor, store, witness
from agenttrace.schema import new_event

ORIGIN = "rekor.sigstore.dev - 4550998590437189948"
ROOT = bytes(range(32))


def _hint(public_key) -> bytes:
    spki = public_key.public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo)
    return hashlib.sha256(spki).digest()[:4]


def _pem(public_key) -> str:
    return public_key.public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo).decode()


def make_checkpoint(private_key, *, tree_size=83707468,
                    root=ROOT, extra_lines=(), name="rekor.sigstore.dev"):
    """A checkpoint signed-note in the live log's exact format."""
    body_lines = [ORIGIN, str(tree_size),
                  base64.b64encode(root).decode(), *extra_lines]
    body = "\n".join(body_lines) + "\n"
    public = private_key.public_key()
    if isinstance(private_key, Ed25519PrivateKey):
        signature = private_key.sign(body.encode())
    else:
        signature = private_key.sign(body.encode(),
                                     ec.ECDSA(hashes.SHA256()))
    blob = base64.b64encode(_hint(public) + signature).decode()
    return f"{body}\n— {name} {blob}\n"


@pytest.fixture()
def ec_key():
    return ec.generate_private_key(ec.SECP256R1())


@pytest.fixture()
def ed_key():
    return Ed25519PrivateKey.generate()


# ------------------------------------------------------------------
# parse_checkpoint

def test_parse_checkpoint_fields(ec_key):
    text = make_checkpoint(ec_key, tree_size=12345)
    parsed = rekor.parse_checkpoint(text)
    assert parsed["origin"] == ORIGIN
    assert parsed["tree_size"] == 12345
    assert parsed["root_hash"] == ROOT.hex()
    assert parsed["timestamp"] is None  # Rekor's carries none
    assert parsed["extensions"] == []
    assert parsed["body"].endswith("\n")
    assert len(parsed["signatures"]) == 1
    sig = parsed["signatures"][0]
    assert sig["name"] == "rekor.sigstore.dev"
    assert sig["hint"] == _hint(ec_key.public_key())
    assert sig["signature"][0] == 0x30  # DER SEQUENCE


def test_parse_checkpoint_timestamp_extension(ec_key):
    text = make_checkpoint(ec_key,
                           extra_lines=["Timestamp: 1797390899"])
    parsed = rekor.parse_checkpoint(text)
    assert parsed["timestamp"] == 1797390899
    assert parsed["extensions"] == ["Timestamp: 1797390899"]
    ok, _ = rekor.verify_checkpoint(text, _pem(ec_key.public_key()))
    assert ok


def test_parse_checkpoint_malformed():
    with pytest.raises(ValueError, match="no signature block"):
        rekor.parse_checkpoint("origin\n1\nAAAA\n")
    with pytest.raises(ValueError, match="not a number"):
        rekor.parse_checkpoint("origin\nNaN\nAAAA\n\n— x AAAA\n")
    with pytest.raises(ValueError, match="no signature lines"):
        rekor.parse_checkpoint("origin\n1\nAAAA\n\n")
    with pytest.raises(ValueError, match="too short"):
        rekor.parse_checkpoint("origin\n1\nAAAA\n\n— x AA==\n")


# ------------------------------------------------------------------
# verify_checkpoint

def test_verify_checkpoint_ec_valid(ec_key):
    ok, detail = rekor.verify_checkpoint(
        make_checkpoint(ec_key), _pem(ec_key.public_key()))
    assert ok, detail
    assert "tree size 83707468" in detail


def test_verify_checkpoint_ed25519_valid_pem_and_raw(ed_key):
    text = make_checkpoint(ed_key)
    ok, detail = rekor.verify_checkpoint(text, _pem(ed_key.public_key()))
    assert ok, detail
    raw = ed_key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    ok, detail = rekor.verify_checkpoint(text, raw)
    assert ok, detail


def test_verify_checkpoint_tampered_body_fails(ec_key):
    text = make_checkpoint(ec_key)
    tampered = text.replace("83707468", "83707469", 1)
    ok, detail = rekor.verify_checkpoint(tampered,
                                         _pem(ec_key.public_key()))
    assert not ok and "does not verify" in detail


def test_verify_checkpoint_wrong_key_fails(ec_key):
    other = ec.generate_private_key(ec.SECP256R1())
    ok, detail = rekor.verify_checkpoint(
        make_checkpoint(ec_key), _pem(other.public_key()))
    assert not ok and "no signature in the checkpoint" in detail


def test_verify_checkpoint_forged_hint_fails(ec_key):
    # A signature made by key A relabelled with key B's hint must
    # reach the signature check and fail there, not pass on hint.
    other = ec.generate_private_key(ec.SECP256R1())
    text = make_checkpoint(ec_key)
    head, _, tail = text.partition("\n\n")
    name, _, blob_b64 = tail.strip()[2:].rpartition(" ")
    blob = base64.b64decode(blob_b64)
    forged = base64.b64encode(
        _hint(other.public_key()) + blob[4:]).decode()
    ok, detail = rekor.verify_checkpoint(
        f"{head}\n\n— {name} {forged}\n", _pem(other.public_key()))
    assert not ok and "does not verify" in detail


def test_verify_checkpoint_unparseable_fails(ec_key):
    ok, detail = rekor.verify_checkpoint("fake checkpoint",
                                         _pem(ec_key.public_key()))
    assert not ok and "no signature block" in detail


# ------------------------------------------------------------------
# fetch_log_info / fetch_log_public_key

def test_fetch_log_info_and_public_key(ec_key):
    pem = _pem(ec_key.public_key())
    sth = make_checkpoint(ec_key, tree_size=99)

    def transport(method, url, body):
        if url.endswith("/api/v1/log/publicKey"):
            return 200, pem.encode()
        if url.endswith("/api/v1/log"):
            return 200, json.dumps({
                "treeSize": 99, "rootHash": ROOT.hex(),
                "signedTreeHead": sth,
                "treeID": "4550998590437189948",
                "inactiveShards": []}).encode()
        return 404, b"not found"

    info = rekor.fetch_log_info(transport=transport)
    assert info["treeSize"] == 99
    assert info["signedTreeHead"] == sth
    # The fetched STH verifies against the fetched key.
    ok, detail = rekor.verify_checkpoint(
        info["signedTreeHead"],
        rekor.fetch_log_public_key(transport=transport))
    assert ok, detail
    def refusing(method, url, body):
        return 404, b"not found"

    with pytest.raises(rekor.RekorError, match="404"):
        rekor.fetch_log_info(transport=refusing)
    with pytest.raises(rekor.RekorError, match="404"):
        rekor.fetch_log_public_key(transport=refusing)


# ------------------------------------------------------------------
# Record-level: a fake log whose entries carry real checkpoints.

LOG_ID = "c0ffee254a296f39a15a2e3c8b0d4e5f60718293a4b5c6d7e8f90123456789ab"


class CheckpointRekor:
    """Fake Rekor v1 transport; mode picks the entry checkpoint:
    "signed" (real C2SP note for the single-leaf tree), "garbage"
    (the placeholder older fakes used), or "none"."""

    def __init__(self, log_key, mode="signed"):
        self.entries: dict[str, dict] = {}
        self.log_key = log_key
        self.mode = mode

    def __call__(self, method, url, body):
        if method == "POST" and url.endswith("/api/v1/log/entries"):
            proposed = json.loads(body)
            body_bytes = store.canonical(proposed).encode()
            uuid = hashlib.sha256(body_bytes).hexdigest()
            leaf = hashlib.sha256(b"\x00" + body_bytes).digest()
            if self.mode == "signed":
                checkpoint = make_checkpoint(
                    self.log_key, tree_size=1, root=leaf)
            elif self.mode == "garbage":
                checkpoint = "fake checkpoint"
            else:
                checkpoint = None
            proof = {"hashes": [], "logIndex": 0,
                     "rootHash": leaf.hex(), "treeSize": 1}
            if checkpoint is not None:
                proof["checkpoint"] = checkpoint
            entry = {
                "body": base64.b64encode(body_bytes).decode(),
                "integratedTime": 1767225600,
                "logID": LOG_ID,
                "logIndex": 0,
                "verification": {"inclusionProof": proof,
                                 "signedEntryTimestamp": "Zm9v"},
            }
            self.entries[uuid] = entry
            return 201, json.dumps({uuid: entry}).encode()
        if method == "GET" and "/api/v1/log/entries/" in url:
            uuid = url.rsplit("/", 1)[-1]
            if uuid in self.entries:
                return 200, json.dumps({uuid: self.entries[uuid]}).encode()
            return 404, b'{"message":"entry not found"}'
        if method == "GET" and url.endswith("/api/v1/log/publicKey"):
            return 200, _pem(self.log_key.public_key()).encode()
        return 404, b"not found"


def _anchored(tmp_path):
    path = tmp_path / "store.jsonl"
    store.append_events(path, [new_event(
        trace_id="trace-checkpoint", ts=f"2026-12-15T00:00:0{i}Z",
        source="rekor", agent="rekor", type="run_started",
        payload={"i": i}) for i in range(3)])
    anchors = tmp_path / "anchors.jsonl"
    key = anchor.generate_ed25519_key()
    anchor.anchor_store(path, anchors, alg="ed25519",
                        ed25519_key=key, environment="test")
    return anchors


def _published(tmp_path, fake):
    anchors = _anchored(tmp_path)
    record = rekor.publish_anchor(anchors, tmp_path / "witness.jsonl",
                                  transport=fake)
    return anchors, record


def test_verify_checkpoint_for_record_signed(tmp_path, ec_key):
    fake = CheckpointRekor(ec_key)
    _, record = _published(tmp_path, fake)
    result = rekor.verify_checkpoint_for_record(record, transport=fake)
    assert result["checkpoint_ok"], result
    assert result["checkpoint_tree_size"] == 1
    assert result["checkpoint_timestamp"] is None
    assert result["checkpoint_root_hash"] == result["proof_root_hash"]
    assert result["proof_tree_size"] == 1


def test_verify_checkpoint_for_record_proof_mismatch(tmp_path, ec_key):
    fake = CheckpointRekor(ec_key)
    _, record = _published(tmp_path, fake)
    entry = fake.entries[record["rekor_uuid"]]
    entry["verification"]["inclusionProof"]["treeSize"] = 2
    result = rekor.verify_checkpoint_for_record(record, transport=fake)
    assert not result["checkpoint_ok"]
    assert "do not match" in result["checkpoint_detail"]


def test_detailed_record_signed_checkpoint_ok(tmp_path, ec_key):
    fake = CheckpointRekor(ec_key)
    anchors, record = _published(tmp_path, fake)
    result = rekor.verify_rekor_record_detailed(
        record, anchors, transport=fake)
    assert result["ok"], result
    assert result["body_ok"] and result["inclusion_ok"]
    assert result["checkpoint_ok"]
    assert result["checkpoint_tree_size"] == 1
    # The lenient (bool, str) contract agrees and says so.
    ok, detail = rekor.verify_rekor_record(record, anchors,
                                           transport=fake)
    assert ok and "checkpoint signature verified" in detail


def test_detailed_strict_garbage_checkpoint_fails_lenient_passes(
        tmp_path, ec_key):
    fake = CheckpointRekor(ec_key, mode="garbage")
    anchors, record = _published(tmp_path, fake)
    # Back-compat: the old contract cannot check an unparseable
    # checkpoint and still passes, noting it was not checked.
    ok, detail = rekor.verify_rekor_record(record, anchors,
                                           transport=fake)
    assert ok and "not checked" in detail
    # Strict: inclusion passes, checkpoint does not, ok is False.
    result = rekor.verify_rekor_record_detailed(
        record, anchors, transport=fake)
    assert not result["ok"]
    assert result["inclusion_ok"] and not result["checkpoint_ok"]


def test_record_bad_checkpoint_signature_fails_both(tmp_path, ec_key):
    fake = CheckpointRekor(ec_key)
    anchors, record = _published(tmp_path, fake)
    entry = fake.entries[record["rekor_uuid"]]
    proof = entry["verification"]["inclusionProof"]
    # Tree size 1 -> 7 in the body after signing: signature breaks.
    proof["checkpoint"] = proof["checkpoint"].replace("\n1\n", "\n7\n", 1)
    ok, detail = rekor.verify_rekor_record(record, anchors,
                                           transport=fake)
    assert not ok and "checkpoint" in detail
    result = rekor.verify_rekor_record_detailed(
        record, anchors, transport=fake)
    assert not result["ok"] and not result["checkpoint_ok"]
    assert result["inclusion_ok"]
