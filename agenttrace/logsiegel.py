"""Independent verification of Logsiegel single-entry receipts.

Logsiegel (logsiegel.com; PyPI `logsiegel`) is a third-party
tamper-evident event log for AI systems. Its single-entry receipt is
one log entry plus an RFC 6962 inclusion proof plus an Ed25519-signed
Merkle checkpoint, designed to be verified offline with the log's
public key alone. This module is AgentTrace's INDEPENDENT verifier for
that format — the multi-producer counterpart of verifying its own
records: an assessor holding receipts from a Logsiegel-instrumented
system can check them here, under a key they pinned themselves.

The format is implemented from the project's published primary
sources, never guessed — see ci/LOGSIEGEL_RECEIPT_SPEC.md for the
field list, the canonical form, the trust model, and the sources
(logsiegel/core.py + logsiegel/merkle.py in the project's repo, and
its published conformance fixtures, against which this implementation
is tested).

Trust rule, same as everywhere in AgentTrace: the checkpoint key is
pinned by the VERIFIER in a local trust file. A receipt carries no
key, and no key that arrives with a receipt is ever used. Without a
pinned key the verdict is UNVERIFIED — the checks are not run against
an untrusted key and reported as if they meant something.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

VERIFIED = "VERIFIED"
FAILED = "FAILED"
MALFORMED = "MALFORMED"
UNVERIFIED = "UNVERIFIED"

_HEX = set("0123456789abcdefABCDEF")


def canonical(obj) -> bytes:
    """Logsiegel's canonical JSON: sorted keys, no whitespace, raw
    UTF-8. Byte-identical to the reference `canonical()` in
    logsiegel/core.py; pinned by the project's published canonical
    test vectors (see the tests). NOT RFC 8785 — see the spec."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def _leaf_hash(data: bytes) -> bytes:
    return hashlib.sha256(b"\x00" + data).digest()


def _node_hash(left: bytes, right: bytes) -> bytes:
    return hashlib.sha256(b"\x01" + left + right).digest()


def verify_inclusion(leaf: bytes, index: int, size: int,
                     proof: list[bytes], root: bytes) -> bool:
    """RFC 9162 section 2.1.3.2 inclusion-proof check, as restated in
    logsiegel/merkle.py. AgentTrace's own merkle.py is a different
    construction (unprefixed, odd-node-duplicated), so this lives
    here rather than reusing it."""
    if index < 0 or index >= size:
        return False
    fn, sn = index, size - 1
    r = leaf
    for p in proof:
        if sn == 0:
            return False
        if fn & 1 or fn == sn:
            r = _node_hash(p, r)
            if not fn & 1:
                while fn != 0 and not fn & 1:
                    fn >>= 1
                    sn >>= 1
        else:
            r = _node_hash(r, p)
        fn >>= 1
        sn >>= 1
    return sn == 0 and r == root


@dataclass
class ReceiptVerdict:
    verdict: str                     # VERIFIED / FAILED / MALFORMED / UNVERIFIED
    check: str | None = None         # the named check that decided it
    detail: str = ""
    origin: str | None = None
    seq: int | None = None
    checkpoint_size: int | None = None
    key_fingerprint: str | None = None
    checks: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.verdict == VERIFIED

    def to_dict(self) -> dict:
        return {"verdict": self.verdict, "check": self.check,
                "detail": self.detail, "origin": self.origin,
                "seq": self.seq, "checkpoint_size": self.checkpoint_size,
                "key_fingerprint": self.key_fingerprint,
                "checks": self.checks}


def _is_hex(value, length: int) -> bool:
    return (isinstance(value, str) and len(value) == length
            and all(c in _HEX for c in value))


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _structure_problem(receipt) -> str | None:
    """Stage 1: shape, types, hex fields, version. Returns a problem
    string, or None when the receipt is shaped like a v0 receipt."""
    if not isinstance(receipt, dict):
        return "receipt is not a JSON object"
    if receipt.get("v") != 0:
        return f"unsupported receipt version {receipt.get('v')!r} (only v0 is defined)"
    if not isinstance(receipt.get("origin"), str) or not receipt["origin"]:
        return "receipt origin missing or not a string"
    if not _is_int(receipt.get("seq")) or receipt["seq"] < 0:
        return "receipt seq missing or not a non-negative integer"
    if not isinstance(receipt.get("entry"), dict):
        return "receipt entry missing or not an object"
    proof = receipt.get("inclusion_proof")
    if not isinstance(proof, list) or not all(_is_hex(p, 64) for p in proof):
        return "inclusion_proof missing or not a list of 64-char hex hashes"
    cp = receipt.get("checkpoint")
    if not isinstance(cp, dict):
        return "checkpoint missing or not an object"
    if not isinstance(cp.get("origin"), str) or not cp["origin"]:
        return "checkpoint origin missing or not a string"
    if not _is_int(cp.get("size")) or cp["size"] < 1:
        return "checkpoint size missing or not a positive integer"
    if not _is_hex(cp.get("root"), 64):
        return "checkpoint root missing or not a 64-char hex hash"
    if not isinstance(cp.get("ts"), str) or not cp["ts"]:
        return "checkpoint ts missing or not a string"
    if not _is_hex(cp.get("sig"), 128):
        return "checkpoint sig missing or not a 128-char hex Ed25519 signature"
    return None


def _ed25519():
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PublicKey)
        return Ed25519PublicKey
    except ImportError:
        raise ValueError(
            "verifying a Logsiegel receipt needs the 'cryptography' "
            "package (the agenttrace signing extra) — it is not "
            "installed, so no verdict can be given")


def _public_key_from_bytes(data: bytes):
    """An Ed25519 public key from PEM (SubjectPublicKeyInfo, the form
    Logsiegel writes as keys/signing_key.pub) or a raw 32-byte key
    given as 64 hex chars."""
    Ed25519PublicKey = _ed25519()
    text = data.decode("utf-8", errors="strict").strip()
    if "BEGIN PUBLIC KEY" in text:
        from cryptography.hazmat.primitives import serialization
        key = serialization.load_pem_public_key(text.encode())
        if not isinstance(key, Ed25519PublicKey):
            raise ValueError("trust file's PEM key is not an Ed25519 key")
        return key
    if _is_hex(text, 64):
        return Ed25519PublicKey.from_public_bytes(bytes.fromhex(text))
    raise ValueError("trust file is neither a PEM public key nor a "
                     "64-char raw Ed25519 public key in hex")


def load_trust_file(path) -> tuple[object, str | None]:
    """Load a pinned checkpoint key from a local trust file.

    Returns (public_key, expected_origin_or_None). Accepted forms:
    a PEM public-key file; a bare raw-key hex file; or JSON
    {"origin": ..., "public_key": "<PEM text or raw hex>"} — the only
    form that also pins the expected origin."""
    raw = Path(path).read_bytes()
    try:
        parsed = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        parsed = None
    if isinstance(parsed, dict) and "public_key" in parsed:
        pub = parsed["public_key"]
        if not isinstance(pub, str):
            raise ValueError("trust file's public_key is not a string")
        origin = parsed.get("origin")
        if origin is not None and not isinstance(origin, str):
            raise ValueError("trust file's origin is not a string")
        return _public_key_from_bytes(pub.encode()), origin
    return _public_key_from_bytes(raw), None


def key_fingerprint(public_key) -> str:
    """Same fingerprint shape Logsiegel prints in its dossier:
    'ed25519:' + first 16 hex of sha256(raw key)."""
    from cryptography.hazmat.primitives import serialization
    raw = public_key.public_bytes(serialization.Encoding.Raw,
                                  serialization.PublicFormat.Raw)
    return "ed25519:" + hashlib.sha256(raw).hexdigest()[:16]


def verify_logsiegel_receipt(receipt, public_key=None,
                             expected_origin: str | None = None
                             ) -> ReceiptVerdict:
    """Verify one Logsiegel receipt dict. `public_key` must be a key
    the VERIFIER pinned out-of-band (see load_trust_file); pass None
    and the verdict is UNVERIFIED — never a key from the receipt."""
    problem = _structure_problem(receipt)
    if problem is not None:
        return ReceiptVerdict(MALFORMED, check="structure", detail=problem)
    origin, seq = receipt["origin"], receipt["seq"]
    cp = receipt["checkpoint"]
    base = {"origin": origin, "seq": seq, "checkpoint_size": cp["size"]}
    if public_key is None:
        return ReceiptVerdict(
            UNVERIFIED, check="trust",
            detail="no pinned checkpoint key — pass a trust file with "
                   "the log's public key, obtained out-of-band; a "
                   "receipt is never verified against a key that "
                   "arrived with it", **base)
    fingerprint = key_fingerprint(public_key)
    checks: list[dict] = []

    def fail(check: str, detail: str) -> ReceiptVerdict:
        checks.append({"check": check, "ok": False, "detail": detail})
        return ReceiptVerdict(FAILED, check=check, detail=detail,
                              key_fingerprint=fingerprint,
                              checks=checks, **base)

    # checkpoint_signature: Ed25519 over canonical({origin,size,root,ts})
    from cryptography.exceptions import InvalidSignature
    body = {k: cp[k] for k in ("origin", "size", "root", "ts")}
    try:
        public_key.verify(bytes.fromhex(cp["sig"]), canonical(body))
    except InvalidSignature:
        return fail("checkpoint_signature",
                    "checkpoint signature does not verify under the "
                    "pinned key")
    except (ValueError, TypeError, RecursionError):
        return fail("checkpoint_signature",
                    "checkpoint body cannot be canonicalised, so its "
                    "signature cannot be checked")
    checks.append({"check": "checkpoint_signature", "ok": True,
                   "detail": "Ed25519 signature over the canonical "
                             "checkpoint body verifies"})

    # origin_consistency: checkpoint vs receipt, and vs the pinned origin
    if cp["origin"] != origin:
        return fail("origin_consistency",
                    f"checkpoint origin {cp['origin']!r} != receipt "
                    f"origin {origin!r}")
    if expected_origin is not None and origin != expected_origin:
        return fail("origin_consistency",
                    f"receipt origin {origin!r} != the trust file's "
                    f"pinned origin {expected_origin!r}")
    checks.append({"check": "origin_consistency", "ok": True,
                   "detail": "receipt and checkpoint origins agree"
                             + (" and match the pinned origin"
                                if expected_origin is not None else "")})

    # entry_seq_consistency
    if receipt["entry"].get("seq") != seq:
        return fail("entry_seq_consistency",
                    f"entry claims seq={receipt['entry'].get('seq')!r}, "
                    f"receipt claims seq={seq!r}")
    checks.append({"check": "entry_seq_consistency", "ok": True,
                   "detail": "entry seq matches the receipt seq"})

    # inclusion_proof: RFC 6962 / RFC 9162 section 2.1.3.2
    try:
        leaf = _leaf_hash(canonical(receipt["entry"]))
    except (ValueError, TypeError, RecursionError):
        return fail("inclusion_proof",
                    "entry cannot be canonicalised, so its leaf hash "
                    "cannot be computed")
    proof = [bytes.fromhex(p) for p in receipt["inclusion_proof"]]
    if not verify_inclusion(leaf, seq, cp["size"], proof,
                            bytes.fromhex(cp["root"])):
        return fail("inclusion_proof",
                    f"entry at seq {seq} is not included in the "
                    f"signed tree of size {cp['size']} under the "
                    f"checkpoint root")
    checks.append({"check": "inclusion_proof", "ok": True,
                   "detail": "entry leaf folds to the signed checkpoint "
                             "root via the audit path"})
    return ReceiptVerdict(
        VERIFIED, check=None,
        detail=f"entry {seq} of {origin!r} is included in the tree of "
               f"size {cp['size']} whose checkpoint the pinned key "
               f"signed — inclusion only; it says nothing about the "
               f"entry's truth",
        key_fingerprint=fingerprint, checks=checks, **base)


def verify_logsiegel_receipt_file(receipt_path, trust_path=None
                                  ) -> ReceiptVerdict:
    """File-level wrapper for the CLI: reads the receipt JSON and, if
    given, the trust file. A missing/unparsable receipt is MALFORMED;
    a missing trust file raises FileNotFoundError (a usage error the
    CLI reports as exit 2), and an unparsable one ValueError."""
    try:
        receipt = json.loads(Path(receipt_path).read_bytes())
    except FileNotFoundError:
        raise
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:
        return ReceiptVerdict(MALFORMED, check="structure",
                              detail=f"receipt file is not valid JSON: {exc}")
    except OSError as exc:
        return ReceiptVerdict(MALFORMED, check="structure",
                              detail=f"receipt file could not be read: {exc}")
    if trust_path is None:
        return verify_logsiegel_receipt(receipt, None)
    public_key, expected_origin = load_trust_file(trust_path)
    return verify_logsiegel_receipt(receipt, public_key, expected_origin)
