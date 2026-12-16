"""Logsiegel single-entry receipt verification (agenttrace/logsiegel.py).

The receipts and keys below are REAL artifacts of the Logsiegel
project, transcribed verbatim from its published conformance fixtures
(verifier/fixtures/receipts.json in github.com/logsiegel/logsiegel,
generated from the project's Python reference implementation; see
ci/LOGSIEGEL_RECEIPT_SPEC.md and
~/workspace/proactivity/agenttrace-cycle4/scratch/logsiegel/PROVENANCE.md).
Each case carries the reference's own verdict (`python_report.ok` in
the fixture); this suite asserts AgentTrace's independent verifier
agrees with the reference on every one of them — and that no receipt
is ever VERIFIED without a verifier-pinned key.
"""
import copy
import hashlib
import json

import pytest

from agenttrace import logsiegel
from agenttrace.cli import main

PUB_PEM = ("-----BEGIN PUBLIC KEY-----\n"
           "MCowBQYDK2VwAyEAxPJojU0Pp7aEOmndXhrkBaQ3sa4uoORCJmRhBPRpE90=\n"
           "-----END PUBLIC KEY-----\n")
PUB_RAW_HEX = ("c4f2688d4d0fa7b6843a69dd5e1ae405a437b1ae2ea0e442"
               "26646104f46913dd")
WRONG_PUB_PEM = ("-----BEGIN PUBLIC KEY-----\n"
                 "MCowBQYDK2VwAyEAL4XFST3lAetiFk6vfMI3a2frfuLXX/hydyRW16AoAzc=\n"
                 "-----END PUBLIC KEY-----\n")

ROOT13 = "bb44abb463b1ab1ce0f3f57bcbccea54ca6cb7f80e6d21119cbc759873b0ddbb"
SIG13 = ("17cf6521836bef9a82eb9575cf2e36e23d3786202d552111fa503a5e0523d87d7"
         "99a7783d3d7193d47cbcfa500b176821c91e9caed126bd8c6ced6b0be9dc300")
CP13 = {"origin": "stadt.example/buergerservice-assistent", "root": ROOT13,
        "sig": SIG13, "size": 13, "ts": "2026-07-29T22:46:31.236784+00:00"}
PROOF7 = ["085b25c8f3839440bb10b38134ab4c208936ffbb0f7b9850693ba8b8fb53c962",
          "dba8f4670a35ef872ffa0470c4887c746f608f33eab0b7a2a2504631be98eb72",
          "57d240546eafd06734272928606d41b7b8f8917e432f5433d4b5028c900636da",
          "8ec70aea685d71b309f16438b4e96da613a5774eaf9f8a5fcc4e00239d66311a"]
ENTRY7 = {"attrs": {"i": 2}, "event": "inference",
          "prev": "sha256:8cc4d84b0c07d79c8e5a4421e0fcdc6d511b6da7662c74024570fc15c8f7a540",
          "seq": 7, "ts": "2026-07-29T22:46:31.236366+00:00", "v": 0}

VALID_SEQ7 = {"v": 0, "origin": "stadt.example/buergerservice-assistent",
              "seq": 7, "entry": ENTRY7, "inclusion_proof": PROOF7,
              "checkpoint": CP13}
VALID_SEQ0_SIZE1 = {
    "v": 0, "origin": "stadt.example/buergerservice-assistent", "seq": 0,
    "entry": {"attrs": {"model": "demo-1", "note": "boot"},
              "event": "system_start",
              "prev": "sha256:ed9f449af01267f754bc3d03bf1c8978faa763caf3e783d2f082101d1006b40b",
              "seq": 0, "ts": "2026-07-29T22:46:31.233703+00:00", "v": 0},
    "inclusion_proof": [],
    "checkpoint": {"origin": "stadt.example/buergerservice-assistent",
                   "root": "5e240762d20466b0612d4de4ed56eb75feb3a139a6767b77fd926770056a085b",
                   "sig": "32445c6ce275543d088b654beb6bbd0f93e20e97a25139d0f41cd20cfe9ac92e2cb1a17ae7c3f951a453cc34ba2575cdd42d29c4cf9a56832a9119796afc950e",
                   "size": 1, "ts": "2026-07-29T22:46:31.234017+00:00"}}
VALID_UNICODE = {
    "v": 0, "origin": "stadt.example/buergerservice-assistent", "seq": 4,
    "entry": {"attrs": {"note": "Umlaute äöü, Emoji 🔏, Backslash \\ und\nZeilenumbruch"},
              "event": "inference",
              "prev": "sha256:d141f55dbf6dcc46356e68cf7a2d8de7a19d03a82c1d955617c712d5340a216d",
              "seq": 4, "ts": "2026-07-29T22:46:31.235813+00:00", "v": 0},
    "inclusion_proof": ["edde7e34abe4ef34284166cda7a80474601cad57d5d774d47a8291f41e524e81",
                        "b3e4973e6b7049b03bed122df242d9c0c10f580e6ea1a5dc8313ca51c66c0fae",
                        "57d240546eafd06734272928606d41b7b8f8917e432f5433d4b5028c900636da",
                        "8ec70aea685d71b309f16438b4e96da613a5774eaf9f8a5fcc4e00239d66311a"],
    "checkpoint": CP13}


@pytest.fixture()
def pubkey(tmp_path):
    p = tmp_path / "trust.pem"
    p.write_text(PUB_PEM)
    key, origin = logsiegel.load_trust_file(p)
    assert origin is None
    return key


def _verify(receipt, pubkey, **kw):
    return logsiegel.verify_logsiegel_receipt(receipt, pubkey, **kw)


# -- canonical form: the project's published vectors --------------------

def test_canonical_vectors_from_the_project():
    # verifier/fixtures/canonical_vectors.json (name, value, canonical hex)
    vectors = [
        ({}, "7b7d"),
        ({"z": 1, "a": 2, "m": {"y": 0, "b": [3, 2, 1]}},
         "7b2261223a322c226d223a7b2262223a5b332c322c315d2c2279223a307d2c227a223a317d"),
        ({"s": "äöü ß € 🔏 中文"},
         "7b2273223a22c3a4c3b6c3bc20c39f20e282ac20f09f948f20e4b8ade69687227d"),
        ({"a": None, "b": True, "c": False},
         "7b2261223a6e756c6c2c2262223a747275652c2263223a66616c73657d"),
    ]
    for value, canonical_hex in vectors:
        assert logsiegel.canonical(value).hex() == canonical_hex
    # and the fixture's leaf hash for the empty object
    leaf = hashlib.sha256(b"\x00" + logsiegel.canonical({})).hexdigest()
    assert leaf == "28a3a18f6cd6406b086e9ffda1f9b8a13dbcf44b0f3f32cb9031a11fd053acf9"


# -- positives: agreement with the reference on its valid fixtures ------

def test_valid_seq7_size13_verifies(pubkey):
    v = _verify(copy.deepcopy(VALID_SEQ7), pubkey)
    assert v.verdict == logsiegel.VERIFIED and v.ok
    assert v.origin == "stadt.example/buergerservice-assistent"
    assert v.seq == 7 and v.checkpoint_size == 13
    assert [c["check"] for c in v.checks] == [
        "checkpoint_signature", "origin_consistency",
        "entry_seq_consistency", "inclusion_proof"]
    assert all(c["ok"] for c in v.checks)


def test_valid_single_leaf_tree_verifies(pubkey):
    v = _verify(copy.deepcopy(VALID_SEQ0_SIZE1), pubkey)
    assert v.verdict == logsiegel.VERIFIED


def test_valid_unicode_entry_verifies(pubkey):
    # canonical-JSON parity on umlauts / emoji / backslash / newline
    v = _verify(copy.deepcopy(VALID_UNICODE), pubkey)
    assert v.verdict == logsiegel.VERIFIED


def test_fixture_leaf_hash_reproduced(pubkey):
    leaf = hashlib.sha256(
        b"\x00" + logsiegel.canonical(ENTRY7)).hexdigest()
    assert leaf == "23e86a6b2527ab3268b9c0f4c1b858b8125df3bedb2de07af16356a0f8273cad"


# -- negatives: each names the check that must fail ----------------------

def test_tampered_entry_fails_inclusion(pubkey):
    r = copy.deepcopy(VALID_SEQ7)
    r["entry"]["attrs"]["i"] = 99          # fixture case tampered_entry
    v = _verify(r, pubkey)
    assert v.verdict == logsiegel.FAILED and v.check == "inclusion_proof"


def test_reordered_proof_fails_inclusion(pubkey):
    r = copy.deepcopy(VALID_SEQ7)
    r["inclusion_proof"] = [PROOF7[1], PROOF7[0]] + PROOF7[2:]
    v = _verify(r, pubkey)
    assert v.verdict == logsiegel.FAILED and v.check == "inclusion_proof"


def test_truncated_proof_fails_inclusion(pubkey):
    r = copy.deepcopy(VALID_SEQ7)
    r["inclusion_proof"] = PROOF7[:3]
    v = _verify(r, pubkey)
    assert v.verdict == logsiegel.FAILED and v.check == "inclusion_proof"


def test_index_beyond_size_fails_inclusion(pubkey):
    r = copy.deepcopy(VALID_SEQ7)
    r["seq"] = 13
    r["entry"] = {"attrs": {}, "event": "system_stop",
                  "prev": "sha256:69339546d946b7248d23b84a6f59ad3bf98ad5d83db33ecbb64dc15c63b8a8ba",
                  "seq": 13, "ts": "2026-07-29T22:46:31.236688+00:00", "v": 0}
    r["inclusion_proof"] = ["a84a54c7300e4d6d9d27c3436ea284b15bae7a7716d2e3bea42ff8a0aafade39",
                            "940c79f40a8e603b5e090ea5a9e652771da5b92c6bc47b125fb407d0fe7e2f2a"]
    v = _verify(r, pubkey)
    assert v.verdict == logsiegel.FAILED and v.check == "inclusion_proof"


def test_bad_signature_fails_checkpoint_signature(pubkey):
    r = copy.deepcopy(VALID_SEQ7)
    r["checkpoint"] = dict(CP13, sig="27" + SIG13[2:])
    v = _verify(r, pubkey)
    assert v.verdict == logsiegel.FAILED
    assert v.check == "checkpoint_signature"


def test_wrong_root_fails_checkpoint_signature(pubkey):
    # the root is inside the signed body, so editing it breaks the sig
    r = copy.deepcopy(VALID_SEQ7)
    r["checkpoint"] = dict(CP13, root="1b" + ROOT13[2:])
    v = _verify(r, pubkey)
    assert v.verdict == logsiegel.FAILED
    assert v.check == "checkpoint_signature"


def test_wrong_pinned_key_fails_checkpoint_signature(tmp_path):
    p = tmp_path / "wrong.pem"
    p.write_text(WRONG_PUB_PEM)
    wrong_key, _ = logsiegel.load_trust_file(p)
    v = _verify(copy.deepcopy(VALID_SEQ7), wrong_key)
    assert v.verdict == logsiegel.FAILED
    assert v.check == "checkpoint_signature"


def test_origin_mismatch_fails_origin_consistency(pubkey):
    r = copy.deepcopy(VALID_SEQ7)
    r["origin"] = "evil.example/impostor"   # fixture case origin_mismatch
    v = _verify(r, pubkey)
    assert v.verdict == logsiegel.FAILED
    assert v.check == "origin_consistency"


def test_pinned_origin_mismatch_fails_origin_consistency(pubkey):
    v = _verify(copy.deepcopy(VALID_SEQ7), pubkey,
                expected_origin="other.example/log")
    assert v.verdict == logsiegel.FAILED
    assert v.check == "origin_consistency"


def test_seq_mismatch_fails_entry_seq_consistency(pubkey):
    r = copy.deepcopy(VALID_SEQ7)
    r["seq"] = 8                            # fixture case seq_mismatch
    v = _verify(r, pubkey)
    assert v.verdict == logsiegel.FAILED
    assert v.check == "entry_seq_consistency"


# -- malformed: structure stage, no crypto verdict -----------------------

def test_entry_not_object_is_malformed(pubkey):
    r = copy.deepcopy(VALID_SEQ7)
    r["entry"] = "not-an-object"
    v = _verify(r, pubkey)
    assert v.verdict == logsiegel.MALFORMED and v.check == "structure"


def test_proof_not_hex_is_malformed(pubkey):
    r = copy.deepcopy(VALID_SEQ7)
    r["inclusion_proof"] = ["zz" + PROOF7[0][2:]] + PROOF7[1:]
    v = _verify(r, pubkey)
    assert v.verdict == logsiegel.MALFORMED and v.check == "structure"


def test_checkpoint_missing_root_is_malformed(pubkey):
    r = copy.deepcopy(VALID_SEQ7)
    r["checkpoint"] = {k: v for k, v in CP13.items() if k != "root"}
    v = _verify(r, pubkey)
    assert v.verdict == logsiegel.MALFORMED and v.check == "structure"


def test_unknown_version_is_malformed(pubkey):
    r = copy.deepcopy(VALID_SEQ7)
    r["v"] = 1
    v = _verify(r, pubkey)
    assert v.verdict == logsiegel.MALFORMED and v.check == "structure"


# -- trust model: unpinned is never VERIFIED ------------------------------

def test_no_pinned_key_is_unverified_not_verified():
    v = logsiegel.verify_logsiegel_receipt(copy.deepcopy(VALID_SEQ7), None)
    assert v.verdict == logsiegel.UNVERIFIED and not v.ok
    assert v.check == "trust"


def test_trust_file_forms(tmp_path):
    raw = tmp_path / "trust.hex"
    raw.write_text(PUB_RAW_HEX + "\n")
    key, origin = logsiegel.load_trust_file(raw)
    assert origin is None
    assert _verify(copy.deepcopy(VALID_SEQ7), key).verdict == logsiegel.VERIFIED

    js = tmp_path / "trust.json"
    js.write_text(json.dumps(
        {"origin": "stadt.example/buergerservice-assistent",
         "public_key": PUB_RAW_HEX}))
    key, origin = logsiegel.load_trust_file(js)
    assert origin == "stadt.example/buergerservice-assistent"
    v = logsiegel.verify_logsiegel_receipt(
        copy.deepcopy(VALID_SEQ7), key, origin)
    assert v.verdict == logsiegel.VERIFIED
    assert v.key_fingerprint.startswith("ed25519:")


# -- CLI ------------------------------------------------------------------

def _write(tmp_path, name, obj):
    p = tmp_path / name
    p.write_text(obj if isinstance(obj, str) else json.dumps(obj))
    return p


def test_cli_verified_failed_unverified_malformed(tmp_path, capsys):
    receipt = _write(tmp_path, "receipt.json", VALID_SEQ7)
    trust = _write(tmp_path, "trust.pem", PUB_PEM)
    assert main(["verify-logsiegel-receipt", str(receipt),
                 "--trust", str(trust)]) == 0
    assert "VERIFIED" in capsys.readouterr().out

    # no --trust: UNVERIFIED, non-zero, never VERIFIED
    assert main(["verify-logsiegel-receipt", str(receipt)]) == 1
    assert "UNVERIFIED" in capsys.readouterr().out

    bad = copy.deepcopy(VALID_SEQ7)
    bad["entry"]["attrs"]["i"] = 99
    badf = _write(tmp_path, "bad.json", bad)
    assert main(["verify-logsiegel-receipt", str(badf),
                 "--trust", str(trust)]) == 1
    out = capsys.readouterr().out
    assert "FAILED" in out and "inclusion_proof" in out

    malformed = _write(tmp_path, "junk.json", "{not json")
    assert main(["verify-logsiegel-receipt", str(malformed),
                 "--trust", str(trust)]) == 2
    assert "MALFORMED" in capsys.readouterr().out


def test_cli_json_output(tmp_path, capsys):
    receipt = _write(tmp_path, "receipt.json", VALID_SEQ0_SIZE1)
    trust = _write(tmp_path, "trust.pem", PUB_PEM)
    assert main(["verify-logsiegel-receipt", str(receipt),
                 "--trust", str(trust), "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["verdict"] == "VERIFIED" and doc["seq"] == 0
    assert doc["checkpoint_size"] == 1
