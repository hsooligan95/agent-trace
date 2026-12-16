"""External receipt verification (agenttrace/receipts.py).

The acceptance proof is external: published receipts from the
shared agent-governance conformance suite (the shapes the Nobulex
driver emits) must verify under their published keys, the shipped
canonical.txt must be reproduced byte-for-byte by the JCS
canonicalizer, and tampering with a signature, a hash or a chain
link must FAIL naming the check. Bilateral (AGT proposal) receipts
round-trip with a fresh key — no cross-implementation claim is
made for that shape; see ci/RECEIPT_VERIFY_SPEC.md and
tests/fixtures/receipts/SOURCE.md.
"""

import base64
import copy
import hashlib
import json
from pathlib import Path

import pytest

from agenttrace import anchor, receipts
from agenttrace.cli import main as cli_main

FIXTURES = Path(__file__).parent / "fixtures" / "receipts"
TRUST = FIXTURES / "trust.json"
APS_KID = "3iR-H6Xx_3rpt7eNMUVNazSZkUclb_cekBJZZL4mlUs"


def _load(name):
    return receipts.load_receipts(FIXTURES / name)


def _trust():
    return receipts.load_trust(TRUST)


# ------------------------------------------------------------------
# JCS canonicalization

def test_jcs_reproduces_published_canonical_bytes():
    vec = json.loads((FIXTURES / "aps-vec2.json").read_text())
    body = {k: v for k, v in vec.items() if k != "signature"}
    want = (FIXTURES / "aps-vec2-canonical.txt").read_bytes()
    assert receipts.jcs_canonicalize(body) == want
    assert len(want) == 588


def test_jcs_number_formatting_is_ecmascript():
    cases = {4.5: "4.5", 0.002: "0.002", 1e30: "1e+30",
             1e-27: "1e-27", 333333333.33333329: "333333333.3333333",
             0.000001: "0.000001", 1e21: "1e+21", 100.0: "100",
             1.5e-7: "1.5e-7", -0.0: "0"}
    for value, want in cases.items():
        assert receipts.jcs_canonicalize(value).decode() == want


def test_jcs_sorts_keys_and_escapes_minimally():
    assert receipts.jcs_canonicalize({"b": 1, "a": "é"}) == \
        '{"a":"é","b":1}'.encode("utf-8")
    assert receipts.jcs_canonicalize({"x": "a\x01b"}) == \
        b'{"x":"a\\u0001b"}'


# ------------------------------------------------------------------
# Published vectors verify

@pytest.mark.parametrize("name", ["aps-vec2.json", "aps-vec3.json",
                                  "aps-vec4.json"])
def test_published_decision_receipts_verify(name):
    report = receipts.verify_file(FIXTURES / name, TRUST)
    assert report.verdict == "VERIFIED", report.detail


def test_published_acta_chain_verifies_with_linkage():
    report = receipts.verify_file(FIXTURES / "acta-chain-linked.jsonl",
                                  TRUST)
    assert report.verdict == "VERIFIED", report.detail
    assert len(report.results) == 2


def test_acta_chain_link_value_matches_published_digest():
    first, _ = _load("acta-chain-linked.jsonl")
    assert receipts.receipt_hash(first) == \
        "d419f940b2f99735fd827fe6b4586b8a7b786fdb7fe9ceb21240be976fef358c"


# ------------------------------------------------------------------
# Tampering fails, naming the check

def test_tampered_signature_fails():
    vec = _load("aps-vec2.json")[0]
    vec["signature"] = "0" + vec["signature"][1:]
    report = receipts.verify_receipts([vec], _trust())
    assert report.verdict == "FAILED"
    assert report.results[0].failed_check == "signature"


def test_tampered_payload_fails_signature():
    vec = _load("aps-vec2.json")[0]
    vec["payload"]["decision"] = "deny"
    report = receipts.verify_receipts([vec], _trust())
    assert report.verdict == "FAILED"
    assert report.results[0].failed_check == "signature"


def test_broken_chain_link_fails():
    chain = _load("acta-chain-linked.jsonl")
    chain[1]["payload"]["previousReceiptHash"] = "sha256:" + "f" * 64
    # Re-signing is impossible without the key, so the signature
    # check fires first; assert it does not pass either way.
    report = receipts.verify_receipts(chain, _trust())
    assert report.verdict == "FAILED"
    # A linkage-only break: swap the two receipts' order.
    swapped = receipts.verify_receipts(chain[::-1], _trust())
    assert swapped.verdict == "FAILED"


def test_unpinned_key_is_never_verified():
    vec = _load("aps-vec2.json")
    report = receipts.verify_receipts(vec, {})
    assert report.verdict == "FAILED"
    assert report.results[0].failed_check == "trust_pin"
    other = receipts.verify_receipts(vec, {"someone-else": b"\x00" * 32})
    assert other.verdict == "FAILED"
    assert other.results[0].failed_check == "trust_pin"


def test_no_trust_file_verifies_nothing(tmp_path):
    target = tmp_path / "r.json"
    target.write_text((FIXTURES / "aps-vec2.json").read_text())
    report = receipts.verify_file(target, None)
    assert report.verdict == "FAILED"


def test_malformed_inputs(tmp_path):
    for text in ("not json", "", "[1,2]", '{"hello": 1}'):
        p = tmp_path / "bad.json"
        p.write_text(text)
        assert receipts.verify_file(p, TRUST).verdict == "MALFORMED", text


# ------------------------------------------------------------------
# Bilateral profile: round-trip with a fresh key (spec-defined
# signed bytes; no external vector exists for this shape)

def _bilateral_chain(key, n=2):
    kid = anchor.ed25519_key_id(key)
    out, prev = [], None
    for i in range(n):
        core = {"agentDid": "did:example:agent-1",
                "covenantHash": "a" * 64,
                "decision": "permit",
                "inputHash": hashlib.sha256(f"in-{i}".encode()).hexdigest(),
                "previousReceiptHash": prev,
                "timestamp": f"2026-12-15T00:00:0{i}Z"}
        auth_hash = hashlib.sha256(
            receipts.jcs_canonicalize(core)).hexdigest()
        result_hash = hashlib.sha256(f"out-{i}".encode()).hexdigest()
        result_payload = {"authorizationHash": auth_hash,
                          "receiptId": auth_hash,
                          "resultHash": result_hash}
        receipt = {**core, "receiptId": auth_hash,
                   "authorizationHash": auth_hash,
                   "authorizationSignature": base64.b64encode(
                       key.sign(receipts.jcs_canonicalize(core))).decode(),
                   "resultHash": result_hash,
                   "resultSignature": base64.b64encode(key.sign(
                       receipts.jcs_canonicalize(result_payload))).decode(),
                   "signerKeyId": kid}
        out.append(receipt)
        prev = receipts.receipt_hash(receipt)
    return out, kid


@pytest.fixture()
def bilateral():
    key = anchor.generate_ed25519_key()
    chain, kid = _bilateral_chain(key)
    raw = base64.b64decode(anchor.ed25519_public_b64(key))
    return chain, {kid: raw}, kid


def test_bilateral_chain_verifies(bilateral):
    chain, trust, _ = bilateral
    report = receipts.verify_receipts(chain, trust)
    assert report.verdict == "VERIFIED", report.detail


def test_bilateral_tampered_result_signature_fails(bilateral):
    chain, trust, _ = bilateral
    bad = copy.deepcopy(chain)
    bad[0]["resultSignature"] = base64.b64encode(b"\x00" * 64).decode()
    report = receipts.verify_receipts(bad, trust)
    assert report.verdict == "FAILED"
    assert report.results[0].failed_check == "result_signature"


def test_bilateral_broken_link_fails_chain_link(bilateral):
    chain, trust, _ = bilateral
    bad = copy.deepcopy(chain)
    # Forge a second receipt whose link names the wrong predecessor:
    # its own signatures still verify (the link is outside the
    # result signature but inside `core` — so instead break the link
    # on a copy and accept whichever named check catches it, as long
    # as it is a hash/linkage check, never a pass).
    bad[1]["previousReceiptHash"] = "e" * 64
    report = receipts.verify_receipts(bad, trust)
    assert report.verdict == "FAILED"
    assert report.results[1].failed_check in (
        "authorization_hash", "chain_link")


def test_bilateral_unpinned_signer_fails(bilateral):
    chain, _, _ = bilateral
    report = receipts.verify_receipts(chain, {})
    assert report.verdict == "FAILED"
    assert report.results[0].failed_check == "trust_pin"


def test_bilateral_missing_fields_are_malformed(bilateral):
    chain, trust, _ = bilateral
    bad = copy.deepcopy(chain)
    del bad[0]["authorizationSignature"]
    report = receipts.verify_receipts(bad, trust)
    assert report.verdict == "MALFORMED"


def test_bilateral_covenant_pin(bilateral):
    chain, trust, _ = bilateral
    ok = receipts.verify_receipts(chain, trust,
                                  expected_covenant="a" * 64)
    assert ok.verdict == "VERIFIED"
    bad = receipts.verify_receipts(chain, trust,
                                   expected_covenant="b" * 64)
    assert bad.verdict == "FAILED"
    assert bad.results[0].failed_check == "covenant_hash"


# ------------------------------------------------------------------
# CLI

def test_cli_verify_receipt_positive(capsys):
    code = cli_main(["verify-receipt", str(FIXTURES / "aps-vec2.json"),
                     "--trust", str(TRUST)])
    out = capsys.readouterr().out
    assert code == 0
    assert "receipt 0: OK" in out
    assert "verdict: VERIFIED" in out


def test_cli_verify_receipt_negative(tmp_path, capsys):
    vec = _load("aps-vec2.json")[0]
    vec["payload"]["tool"] = "http.post"
    p = tmp_path / "tampered.json"
    p.write_text(json.dumps(vec))
    code = cli_main(["verify-receipt", str(p), "--trust", str(TRUST)])
    out = capsys.readouterr().out
    assert code == 1
    assert "verdict: FAILED" in out and "signature" in out
