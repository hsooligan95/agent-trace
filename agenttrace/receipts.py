"""External receipt verification: receipts produced by SOMEONE ELSE.

AgentTrace's store verifies records AgentTrace produced. This module
verifies third-party agent receipts offline — the Nobulex /
Microsoft agent-governance-toolkit bilateral format and the two
shapes the shared conformance suite actually ships — against keys
pinned out-of-band in a local trust file. A key embedded in a
receipt is never trusted. See ci/RECEIPT_VERIFY_SPEC.md for the
format definitions, the bilateral signing-payload profile, and the
honest limits (signatures + linkage are proven; that the action
happened, or the covenant was wise, is not).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

GENESIS = "0" * 64
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


class ReceiptError(ValueError):
    """The input cannot be read as receipts at all (MALFORMED)."""


# ------------------------------------------------------------------
# RFC 8785 JCS canonicalization. store.canonical() is NOT JCS (see
# the spec): JCS sorts keys by UTF-16 code unit, formats numbers the
# ECMAScript way, and escapes only what JCS escapes.

def _jcs_string(s: str) -> str:
    out = ['"']
    for ch in s:
        o = ord(ch)
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif ch == "\b":
            out.append("\\b")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\f":
            out.append("\\f")
        elif ch == "\r":
            out.append("\\r")
        elif o < 0x20 or 0xD800 <= o <= 0xDFFF:
            out.append(f"\\u{o:04x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _jcs_number(v) -> str:
    if isinstance(v, bool):
        raise ReceiptError("boolean is not a number")
    if isinstance(v, int):
        return str(v)
    if not math.isfinite(v):
        raise ReceiptError("non-finite numbers have no JCS form")
    if v == 0:
        return "0"
    sign = "-" if v < 0 else ""
    # Shortest round-trip digits from repr(), re-rendered the
    # ECMAScript way (decimal in [1e-6, 1e21), exponent outside).
    mant, _, exp_s = repr(abs(v)).partition("e")
    exp = int(exp_s) if exp_s else 0
    mant = mant.rstrip("0").rstrip(".") if "." in mant else mant
    intpart, _, fracpart = mant.partition(".")
    digits = (intpart + fracpart).lstrip("0")
    # ECMAScript's n: the decimal-point position such that the value
    # is digits * 10^(n-k), k = len(digits).
    raw = (intpart + fracpart)
    first_sig = next(i for i, c in enumerate(raw) if c != "0")
    n = exp + len(intpart) - first_sig
    digits = digits.rstrip("0") or "0"
    k = len(digits)
    if k <= n <= 21:
        body = digits + "0" * (n - k)
    elif 0 < n <= 21:
        body = digits[:n] + "." + digits[n:]
    elif -6 < n <= 0:
        body = "0." + "0" * (-n) + digits
    elif k == 1:
        body = f"{digits}e{'+' if n - 1 >= 0 else '-'}{abs(n - 1)}"
    else:
        body = (f"{digits[0]}.{digits[1:]}e"
                f"{'+' if n - 1 >= 0 else '-'}{abs(n - 1)}")
    return sign + body


def jcs_canonicalize(obj) -> bytes:
    """The RFC 8785 canonical form of a parsed JSON value, as bytes."""
    if obj is None:
        return b"null"
    if obj is True:
        return b"true"
    if obj is False:
        return b"false"
    if isinstance(obj, str):
        return _jcs_string(obj).encode("utf-8")
    if isinstance(obj, (int, float)):
        return _jcs_number(obj).encode()
    if isinstance(obj, list):
        return b"[" + b",".join(jcs_canonicalize(v) for v in obj) + b"]"
    if isinstance(obj, dict):
        items = sorted(obj.items(),
                       key=lambda kv: kv[0].encode("utf-16-be",
                                                    "surrogatepass"))
        return b"{" + b",".join(
            _jcs_string(k).encode("utf-8") + b":" + jcs_canonicalize(v)
            for k, v in items) + b"}"
    raise ReceiptError(f"value of type {type(obj).__name__} has no JCS form")


def receipt_hash(receipt: dict) -> str:
    """sha256 hex of the JCS form of the complete receipt."""
    return hashlib.sha256(jcs_canonicalize(receipt)).hexdigest()


# ------------------------------------------------------------------
# Loading

def load_receipts(path) -> list[dict]:
    """Load a receipt file: one object, a JSON array, or JSONL.

    Raises ReceiptError (MALFORMED) on anything else."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ReceiptError(f"file is not valid UTF-8: {exc}") from None
    if not text.strip():
        raise ReceiptError("file is empty")
    try:
        doc = json.loads(text)
    except json.JSONDecodeError:
        doc = None
    if doc is not None:
        receipts = doc if isinstance(doc, list) else [doc]
    else:
        receipts = []
        for i, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                receipts.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ReceiptError(f"line {i} is not valid JSON: {exc}")
    if not receipts or not all(isinstance(r, dict) for r in receipts):
        raise ReceiptError("no receipt objects found")
    return receipts


def load_trust(path) -> dict:
    """Load a trust file: {"keys": {kid: key-spec}, ...}. A key-spec
    is a hex/base64 string or {"public_key_hex"|"public_key": ...}.
    Returns {kid: raw public key bytes}. Missing file / no keys
    yields {} — which pins nothing, so nothing verifies."""
    if not path:
        return {}
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except UnicodeDecodeError as exc:
        raise ReceiptError(f"trust file is not valid UTF-8: {exc}") from None
    if not isinstance(doc, dict):
        raise ReceiptError("trust file is not a JSON object")
    keys = doc.get("keys", doc)
    if not isinstance(keys, dict):
        raise ReceiptError("trust file's keys are not a JSON object")
    out = {}
    for kid, spec in keys.items():
        if isinstance(spec, dict):
            spec = spec.get("public_key_hex") or spec.get("public_key") or ""
        out[kid] = _decode_key(str(spec))
    return out


def trust_covenant(path):
    if not path:
        return None
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except UnicodeDecodeError as exc:
        raise ReceiptError(f"trust file is not valid UTF-8: {exc}") from None
    value = doc.get("expected_covenant_hash") if isinstance(doc, dict) else None
    return _bare_hash(value) if value else None


def _decode_key(text: str) -> bytes:
    text = text.strip()
    if re.fullmatch(r"[0-9a-fA-F]{64}", text):
        return bytes.fromhex(text)
    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        pass
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):
        return b""


def _decode_sig(text) -> bytes | None:
    if not isinstance(text, str):
        return None
    text = text.strip()
    if re.fullmatch(r"[0-9a-fA-F]{128}", text):
        return bytes.fromhex(text)
    try:
        raw = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        try:
            raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
        except (binascii.Error, ValueError):
            return None
    return raw if len(raw) == 64 else None


def _bare_hash(value) -> str | None:
    if not isinstance(value, str):
        return None
    v = value.strip().lower()
    return v[7:] if v.startswith("sha256:") else v


def _verify_sig(public: bytes, sig: bytes, msg: bytes) -> bool:
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PublicKey)
    except ImportError as exc:
        raise ReceiptError(
            "Ed25519 verification needs the 'cryptography' package") from exc
    try:
        Ed25519PublicKey.from_public_bytes(public).verify(sig, msg)
    except (InvalidSignature, ValueError):
        return False
    return True


# ------------------------------------------------------------------
# Verification

@dataclass
class ReceiptResult:
    index: int
    shape: str = ""
    ok: bool = False
    failed_check: str = ""
    detail: str = ""


@dataclass
class ReceiptReport:
    verdict: str  # VERIFIED | FAILED | MALFORMED
    results: list = field(default_factory=list)
    detail: str = ""


def _shape(r: dict) -> str:
    if r.get("type") == "decision_receipt" and "payload" in r:
        return "decision_receipt"
    if isinstance(r.get("signature"), dict) and "payload" in r:
        return "acta"
    if "receiptId" in r or "signerKeyId" in r or "authorizationSignature" in r:
        return "bilateral"
    return ""


def _fail(res: ReceiptResult, check: str, detail: str) -> ReceiptResult:
    res.failed_check, res.detail = check, detail
    return res


def _check_bilateral(r, idx, trust, expected_covenant):
    res = ReceiptResult(idx, "bilateral")
    action = r.get("action") if isinstance(r.get("action"), dict) else {}
    input_hash = _bare_hash(r.get("inputHash") or action.get("inputHash"))
    prev = _bare_hash(r.get("previousReceiptHash")) \
        if r.get("previousReceiptHash") is not None else None
    required = {"receiptId": r.get("receiptId"),
                "agentDid": r.get("agentDid"),
                "timestamp": r.get("timestamp"),
                "covenantHash": r.get("covenantHash"),
                "decision": r.get("decision"),
                "authorizationHash": r.get("authorizationHash"),
                "authorizationSignature": r.get("authorizationSignature"),
                "signerKeyId": r.get("signerKeyId")}
    missing = [k for k, v in required.items() if v is None]
    if input_hash is None:
        missing.append("inputHash")
    if missing:
        return None, f"missing required field(s): {', '.join(missing)}"
    if not _HEX64.match(_bare_hash(r["covenantHash"]) or ""):
        return _fail(res, "structure", "covenantHash is not a sha256 hex digest"), prev
    decision = str(r["decision"]).lower()
    if decision not in ("permit", "deny", "allow"):
        return _fail(res, "structure", f"unknown decision: {r['decision']}"), prev
    kid = r["signerKeyId"]
    public = trust.get(kid)
    if public is None:
        return _fail(res, "trust_pin",
                     f"signerKeyId {kid} is not pinned in the trust file"), prev
    core = {"agentDid": r["agentDid"], "covenantHash": r["covenantHash"],
            "decision": r["decision"], "inputHash": r.get("inputHash")
            or action.get("inputHash"),
            "previousReceiptHash": r.get("previousReceiptHash"),
            "timestamp": r["timestamp"]}
    auth_hash = hashlib.sha256(jcs_canonicalize(core)).hexdigest()
    if _bare_hash(r["authorizationHash"]) != auth_hash:
        return _fail(res, "authorization_hash",
                     "authorizationHash does not recompute from the "
                     "receipt core"), prev
    if _bare_hash(r["receiptId"]) != auth_hash:
        return _fail(res, "receipt_id",
                     "receiptId is not the authorization hash of the "
                     "receipt core"), prev
    sig = _decode_sig(r["authorizationSignature"])
    if sig is None or not _verify_sig(public, sig, jcs_canonicalize(core)):
        return _fail(res, "authorization_signature",
                     "authorizationSignature does not verify under the "
                     "pinned key"), prev
    if decision in ("permit", "allow"):
        result_hash = _bare_hash(r.get("resultHash"))
        if result_hash is None or r.get("resultSignature") is None:
            return _fail(res, "structure",
                         "a permit receipt needs resultHash and "
                         "resultSignature"), prev
        if not _HEX64.match(result_hash):
            return _fail(res, "result_hash",
                         "resultHash is not a sha256 hex digest"), prev
        if isinstance(r.get("result"), dict):
            actual = hashlib.sha256(
                jcs_canonicalize(r["result"])).hexdigest()
            if actual != result_hash:
                return _fail(res, "result_hash",
                             "resultHash does not match the receipt's "
                             "result object"), prev
        payload = {"authorizationHash": r["authorizationHash"],
                   "receiptId": r["receiptId"], "resultHash": r["resultHash"]}
        sig = _decode_sig(r["resultSignature"])
        if sig is None or not _verify_sig(public, sig,
                                           jcs_canonicalize(payload)):
            return _fail(res, "result_signature",
                         "resultSignature does not verify under the "
                         "pinned key"), prev
    if expected_covenant and _bare_hash(r["covenantHash"]) != expected_covenant:
        return _fail(res, "covenant_hash",
                     "covenantHash does not match the pinned expected "
                     "covenant hash"), prev
    res.ok, res.detail = True, f"receipt {str(r['receiptId'])[:16]}..."
    return res, prev


def _check_decision_receipt(r, idx, trust):
    res = ReceiptResult(idx, "decision_receipt")
    kid, sig_text = r.get("kid"), r.get("signature")
    if not kid or not isinstance(r.get("payload"), dict) or not sig_text:
        return None, "decision_receipt lacks kid, payload or signature"
    public = trust.get(kid)
    if public is None:
        return _fail(res, "trust_pin",
                     f"kid {kid} is not pinned in the trust file")
    sig = _decode_sig(sig_text)
    body = {k: v for k, v in r.items() if k != "signature"}
    if sig is None or not _verify_sig(public, sig, jcs_canonicalize(body)):
        return _fail(res, "signature",
                     "signature does not verify over the JCS form of "
                     "the envelope without its signature")
    res.ok, res.detail = True, f"{r.get('issuer', '?')} " \
        f"{r['payload'].get('decision', '?')}"
    return res


def _check_acta(r, idx, trust):
    res = ReceiptResult(idx, "acta")
    sig_obj = r.get("signature") or {}
    kid, sig_text = sig_obj.get("kid"), sig_obj.get("sig")
    if not kid or not isinstance(r.get("payload"), dict) or not sig_text:
        return None, "acta envelope lacks payload or signature.kid/sig"
    public = trust.get(kid)
    if public is None:
        return _fail(res, "trust_pin",
                     f"kid {kid} is not pinned in the trust file")
    sig = _decode_sig(sig_text)
    if sig is None or not _verify_sig(public, sig,
                                       jcs_canonicalize(r["payload"])):
        return _fail(res, "signature",
                     "signature does not verify over the JCS form of "
                     "the payload")
    res.ok, res.detail = True, f"{r['payload'].get('type', '?')} " \
        f"{r['payload'].get('decision', '?')}"
    return res


def _link_of(r: dict, shape: str):
    """The receipt's declared previousReceiptHash (bare hex), or
    None when absent/null."""
    if shape == "acta":
        return _bare_hash(r["payload"].get("previousReceiptHash"))
    if shape == "decision_receipt":
        return _bare_hash(r["payload"].get("previousReceiptHash"))
    return _bare_hash(r.get("previousReceiptHash"))


def verify_receipts(receipts: list[dict], trust: dict,
                    expected_covenant: str | None = None) -> ReceiptReport:
    results = []
    prev_receipt = None
    for idx, r in enumerate(receipts):
        shape = _shape(r)
        if not shape:
            return ReceiptReport(
                "MALFORMED", results,
                f"receipt {idx}: unrecognized shape (no bilateral, "
                "decision_receipt or acta fields)")
        if shape == "bilateral":
            checked = _check_bilateral(r, idx, trust, expected_covenant)
            if checked is None or checked[0] is None:
                return ReceiptReport("MALFORMED", results,
                                     f"receipt {idx}: {checked[1]}")
            res = checked[0]
        elif shape == "decision_receipt":
            checked = _check_decision_receipt(r, idx, trust)
            if isinstance(checked, tuple):
                # (None, detail): the envelope is too broken to check
                return ReceiptReport("MALFORMED", results,
                                     f"receipt {idx}: {checked[1]}")
            res = checked
            if res is None:
                return ReceiptReport("MALFORMED", results,
                                     f"receipt {idx}: malformed "
                                     "decision_receipt")
        else:
            checked = _check_acta(r, idx, trust)
            if isinstance(checked, tuple):
                return ReceiptReport("MALFORMED", results,
                                     f"receipt {idx}: {checked[1]}")
            res = checked
            if res is None:
                return ReceiptReport("MALFORMED", results,
                                     f"receipt {idx}: malformed acta "
                                     "envelope")
        # Chain linkage, once the receipt itself checks out.
        if res.ok:
            link = _link_of(r, shape)
            if prev_receipt is None:
                if link not in (None, GENESIS) and shape != "acta":
                    res = _fail(res, "chain_link",
                                "first receipt links to a predecessor "
                                "that was not supplied")
            elif link != receipt_hash(prev_receipt):
                res = _fail(res, "chain_link",
                            "previousReceiptHash does not match the "
                            "hash of the previous receipt")
        results.append(res)
        prev_receipt = r
        if not res.ok:
            return ReceiptReport(
                "FAILED", results,
                f"receipt {idx} failed check {res.failed_check}: "
                f"{res.detail}")
    return ReceiptReport("VERIFIED", results,
                         f"{len(results)} receipt(s) verified")


def verify_file(path, trust_path=None) -> ReceiptReport:
    try:
        receipts = load_receipts(path)
        trust = load_trust(trust_path)
        covenant = trust_covenant(trust_path)
    except (ReceiptError, OSError, ValueError, TypeError,
            RecursionError) as exc:
        return ReceiptReport("MALFORMED", [], str(exc))
    try:
        return verify_receipts(receipts, trust, covenant)
    except (ReceiptError, ValueError, TypeError, KeyError,
            AttributeError, RecursionError) as exc:
        # A receipt field of an unexpected shape (a non-finite number,
        # an unhashable key, nesting past the interpreter limit) is
        # malformed input, not a verifier crash.
        return ReceiptReport("MALFORMED", [], str(exc))
