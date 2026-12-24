"""Tracekit .tkb bundle verification (assessor-boundary interop).

Verifies a Tracekit format-v2 bundle — a record AgentTrace did not
produce — under a PINNED trust config, and emits a verdict in
AgentTrace semantics: VERIFIED / TAMPERED at record N / FAILED /
UNSUPPORTED. Verification only: nothing is imported into an
AgentTrace store except, on request, an attestation ABOUT the
verdict (the attest.py pattern). See ci/TKB_VERIFY_SPEC.md for the
exact subset verified, the trust model, and what is declared
UNSUPPORTED rather than guessed at.

Construction differences from AgentTrace's own machinery, handled
here rather than by reuse: records are hashed/signed over RFC 8785
(JCS) canonical JSON, not AgentTrace's sorted-keys JSON; the
Merkle tree is RFC 6962/9162 (domain-separated leaf/node hashes),
not AgentTrace's odd-node-duplication tree in merkle.py; and the
checkpoint is a C2SP signed note, not an AgentTrace anchor. The
Ed25519 primitive itself is the same `cryptography` backend the
anchor code uses.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import struct
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

SUPPORTED_FORMAT = "tracekit.bundle.v2"
VERIFIER_BASELINE = (1, 8, 2)  # Tracekit release this subset targets
ZERO_HASH = "sha256:" + "0" * 64
_ED25519_SPKI_HEADER = bytes.fromhex("302a300506032b6570032100")
_RECORD_KEYS = {"v", "event", "hash", "alg", "kid", "sig"}
_SIG_FIELDS = ("alg", "kid", "log_id", "seq", "prev_hash", "tenant",
               "run_id", "run_seq", "run_prev_hash", "hash")
_MAX_SAFE_INT = 2 ** 53 - 1


# ---------------------------------------------------------------- JCS

def _jcs_number(f: float) -> str:
    """ECMA-262 Number::toString for a finite float (RFC 8785 3.2.2.3)."""
    if f == 0:
        return "0"
    mant, _, exp = repr(abs(f)).partition("e")
    whole, _, frac = mant.partition(".")
    digits = (whole + frac).lstrip("0")
    n = len(whole) + int(exp or 0) - (len(whole + frac) - len(digits))
    digits, sign = digits.rstrip("0"), "-" if f < 0 else ""
    if len(digits) <= n <= 21:
        return sign + digits + "0" * (n - len(digits))
    if 0 < n <= 21:
        return sign + digits[:n] + "." + digits[n:]
    if -6 < n <= 0:
        return sign + "0." + "0" * -n + digits
    e = n - 1
    return (sign + digits[0]
            + ("." + digits[1:] if len(digits) > 1 else "")
            + ("e+" if e > 0 else "e-") + str(abs(e)))


def jcs(obj) -> bytes:
    """RFC 8785 canonical JSON bytes of a parsed JSON value."""
    if obj is None or isinstance(obj, (bool, str)):
        return json.dumps(obj, ensure_ascii=False).encode("utf-8")
    if isinstance(obj, int):
        if abs(obj) > _MAX_SAFE_INT:
            raise ValueError("integer outside the JCS safe range")
        return str(obj).encode("ascii")
    if isinstance(obj, float):
        if not math.isfinite(obj):
            raise ValueError("non-finite number is not JCS-representable")
        return _jcs_number(obj).encode("ascii")
    if isinstance(obj, (list, tuple)):
        return b"[" + b",".join(jcs(x) for x in obj) + b"]"
    if isinstance(obj, dict):
        items = sorted(obj.items(),
                       key=lambda kv: kv[0].encode("utf-16be", "surrogatepass"))
        return (b"{" + b",".join(
            json.dumps(k, ensure_ascii=False).encode("utf-8") + b":" + jcs(v)
            for k, v in items) + b"}")
    raise ValueError(f"unsupported type for JCS: {type(obj)}")


class StrictJSONError(ValueError):
    pass


def loads_strict(data: bytes):
    """Parse JSON rejecting duplicate keys and non-finite numbers."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise StrictJSONError(f"invalid UTF-8: {exc}") from None

    def _object(pairs):
        out = {}
        for k, v in pairs:
            if k in out:
                raise StrictJSONError(f"duplicate key {k!r}")
            out[k] = v
        return out

    def _constant(s):
        raise StrictJSONError(f"non-finite number {s}")

    try:
        return json.loads(text, object_pairs_hook=_object,
                          parse_constant=_constant)
    except json.JSONDecodeError as exc:
        raise StrictJSONError(f"syntax: {exc}") from None


# ------------------------------------------------------- crypto helpers

def _ed25519_verify(spki_der: bytes, message: bytes, sig: bytes) -> bool:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.serialization import load_der_public_key
    try:
        key = load_der_public_key(spki_der)
        key.verify(sig, message)
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def _spki_kid(spki_der: bytes) -> str:
    return "sha256:" + hashlib.sha256(spki_der).hexdigest()


def _spki_alg(spki_der: bytes):
    if len(spki_der) == 44 and spki_der.startswith(_ED25519_SPKI_HEADER):
        return "ed25519"
    return None


def _b64decode(s) -> bytes:
    if not isinstance(s, str):
        raise ValueError("not a base64 string")
    raw = base64.b64decode(s, validate=True)
    if base64.b64encode(raw).decode("ascii") != s:
        raise ValueError("non-canonical base64")
    return raw


# ------------------------------------------------------------- C2SP note

_TYPE_ED25519 = 0x01
_TYPE_COSIGNATURE = 0x04
_TYPE_HYBRID = 0xFF


def _note_key_id(name: str, type_: int, public: bytes) -> bytes:
    return hashlib.sha256(
        name.encode("utf-8") + b"\n" + bytes([type_]) + public).digest()[:4]


def parse_vkey(text: str):
    """(name, key_id, type, public) of a C2SP verifier key string."""
    if not isinstance(text, str):
        raise ValueError("a vkey is name+id+key")
    parts = text.split("+", 2)
    if len(parts) != 3:
        raise ValueError("a vkey is name+id+key")
    name, hid, key = parts
    if not name or any(c.isspace() for c in name):
        raise ValueError(f"bad key name {name!r}")
    raw = _b64decode(key)
    if not raw:
        raise ValueError("empty vkey key")
    kid = _note_key_id(name, raw[0], raw[1:])
    if hid != kid.hex():
        raise ValueError("vkey id does not match the key")
    return name, kid, raw[0], raw[1:]


@dataclass
class _Note:
    origin: str
    size: int
    root: bytes
    text: str  # the signed text: origin\nsize\nroot_b64\n
    lines: list  # [(name, raw_signature_blob)]


def _parse_note(data: bytes) -> _Note:
    try:
        note = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("checkpoint note is not UTF-8") from None
    if not note.endswith("\n"):
        raise ValueError("malformed checkpoint note")
    i = note.find("\n\n")
    if i < 0:
        raise ValueError("checkpoint note has no signature block")
    text, rest = note[:i + 1], note[i + 2:-1]
    head = text[:-1].split("\n")
    if len(head) != 3:
        raise ValueError("a checkpoint is origin, size and root")
    origin, size_s, root_s = head
    if not size_s.isdigit() or not size_s.isascii() \
            or (size_s != "0" and size_s[0] == "0"):
        raise ValueError("bad checkpoint tree size")
    root = _b64decode(root_s)
    if len(root) != 32:
        raise ValueError("bad checkpoint root hash")
    lines = []
    for line in rest.split("\n") if rest else []:
        if not line.startswith("— "):
            raise ValueError("malformed checkpoint signature line")
        name, _, blob = line[2:].partition(" ")
        if not blob:
            raise ValueError("malformed checkpoint signature line")
        lines.append((name, _b64decode(blob)))
    return _Note(origin, int(size_s), root, text, lines)


# ------------------------------------------------------- RFC 6962 tree

def _leaf_hash(record_hash_hex: str) -> bytes:
    return hashlib.sha256(b"\x00" + bytes.fromhex(record_hash_hex)).digest()


def _verify_inclusion(index: int, size: int, leaf: bytes,
                      proof: list, root: bytes) -> bool:
    """RFC 9162 section 2.1.3.2 inclusion-proof verification."""
    if not 0 <= index < size:
        return False
    fn, sn, r = index, size - 1, leaf
    for p in proof:
        if sn == 0:
            return False
        if fn & 1 or fn == sn:
            r = hashlib.sha256(b"\x01" + p + r).digest()
            if not fn & 1:
                while fn and not fn & 1:
                    fn >>= 1
                    sn >>= 1
        else:
            r = hashlib.sha256(b"\x01" + r + p).digest()
        fn >>= 1
        sn >>= 1
    return sn == 0 and r == root


# --------------------------------------------------------------- verdict

@dataclass
class BundleVerdict:
    verdict: str  # VERIFIED | TAMPERED | FAILED | UNSUPPORTED
    detail: str = ""
    tampered_seq: int | None = None
    checks: list = field(default_factory=list)  # [(name, ok, detail)]
    records: int = 0
    runs: int = 0
    tree_size: int | None = None
    origin: str = ""
    isolation: str = ""
    open_run: bool = False
    gaps: int = 0
    bundle_sha256: str = ""
    unchecked: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.verdict == "VERIFIED"

    def headline(self) -> str:
        if self.verdict == "TAMPERED":
            return f"TAMPERED at record {self.tampered_seq}"
        return self.verdict

    def as_dict(self) -> dict:
        return {
            "verdict": self.verdict, "detail": self.detail,
            "tampered_seq": self.tampered_seq,
            "checks": [{"name": n, "ok": ok, "detail": d}
                       for n, ok, d in self.checks],
            "records": self.records, "runs": self.runs,
            "tree_size": self.tree_size, "origin": self.origin,
            "signer_isolation": self.isolation,
            "open_run": self.open_run, "gaps": self.gaps,
            "bundle_sha256": self.bundle_sha256,
            "unchecked": list(self.unchecked),
        }


class _Fail(Exception):
    """A FAILED verdict in progress (check name + detail)."""

    def __init__(self, check, detail, verdict="FAILED", tampered_seq=None):
        super().__init__(detail)
        self.check, self.detail = check, detail
        self.verdict, self.tampered_seq = verdict, tampered_seq


def _version_tuple(s):
    try:
        return tuple(int(x) for x in str(s).split(".") if x.isdigit())
    except ValueError:
        return ()


def _sig_message(record) -> bytes:
    body = {k: record["event"].get(k) for k in _SIG_FIELDS}
    body["alg"], body["kid"], body["hash"] = \
        record["alg"], record["kid"], record["hash"]
    body["t"] = "tracekit.record.v2"
    return jcs(body)


def _check_record_crypto(record, keys_at, algs):
    """Hash + signature of one record. Raises _Fail (TAMPERED/FAILED)."""
    if not isinstance(record, dict) or set(record.keys()) != _RECORD_KEYS \
            or record.get("v") != 2 or not isinstance(record.get("event"), dict) \
            or not all(isinstance(record[k], str)
                       for k in ("hash", "alg", "kid", "sig")):
        seq = record.get("event", {}).get("seq") \
            if isinstance(record, dict) else None
        raise _Fail("signatures", f"record at seq {seq!r} is not a v2 record",
                    tampered_seq=seq if isinstance(seq, int) else None)
    event, seq = record["event"], record["event"].get("seq")
    try:
        recomputed = "sha256:" + hashlib.sha256(jcs(event)).hexdigest()
    except ValueError as exc:
        raise _Fail("signatures", f"seq {seq!r}: event is not canonical "
                                  f"JSON: {exc}") from None
    if record["hash"] != recomputed:
        raise _Fail("signatures",
                    f"seq {seq}: hash does not match the event "
                    f"(record changed after signing)",
                    verdict="TAMPERED",
                    tampered_seq=seq if isinstance(seq, int) else None)
    if record["alg"] not in algs:
        raise _Fail("signatures",
                    f"seq {seq}: algorithm {record['alg']!r} is not in "
                    f"the trust file's allow-list")
    spki = keys_at(seq, record["kid"])
    if spki is None:
        declared = getattr(keys_at, "declared_kids", None)
        if declared is not None and record["kid"] in declared:
            raise _Fail("signatures",
                        f"seq {seq}: signed by key {record['kid']}, "
                        f"which is not valid at that seq (outside the "
                        f"window its signer.epoch / key.retire records "
                        f"declare)")
        raise _Fail("signatures",
                    f"seq {seq}: unknown kid {record['kid']} — no "
                    f"included signer.epoch declares it and the trust "
                    f"file does not pin it")
    if _spki_alg(spki) != record["alg"]:
        raise _Fail("signatures",
                    f"seq {seq}: algorithm {record['alg']!r} is not the "
                    f"declared key's algorithm")
    try:
        sig = _b64decode(record["sig"])
    except (ValueError, binascii.Error):
        raise _Fail("signatures", f"seq {seq}: sig is not canonical base64",
                    verdict="TAMPERED",
                    tampered_seq=seq if isinstance(seq, int) else None) from None
    if not _ed25519_verify(spki, _sig_message(record), sig):
        raise _Fail("signatures",
                    f"seq {seq}: signature does not verify under the "
                    f"declared key",
                    verdict="TAMPERED",
                    tampered_seq=seq if isinstance(seq, int) else None)


def _jsonl_records(data: bytes, what: str):
    records = []
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _Fail("signatures", f"{what}: not valid UTF-8: {exc}") from None
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            record = loads_strict(line.encode("utf-8"))
        except StrictJSONError as exc:
            raise _Fail("signatures", f"{what}: {exc}") from None
        if not isinstance(record, dict):
            raise _Fail("signatures",
                        f"{what}: a line is not a JSON object")
        records.append(record)
    return records


def verify_bundle(bundle_path, trust_path) -> BundleVerdict:
    """Verify a .tkb under a pinned trust config. See the spec."""
    bundle_path = Path(bundle_path)
    result = BundleVerdict(verdict="FAILED")
    data = bundle_path.read_bytes()
    result.bundle_sha256 = hashlib.sha256(data).hexdigest()

    # ---- trust config (pinned, out-of-band; never from the bundle)
    try:
        trust = loads_strict(Path(trust_path).read_bytes())
    except (OSError, StrictJSONError) as exc:
        raise ValueError(f"trust config unusable: {exc}") from None
    if not isinstance(trust, dict) or not trust.get("logs"):
        raise ValueError("trust config unusable: it pins no log keys")
    if not isinstance(trust["logs"], list) or \
            not all(isinstance(v, str) for v in trust["logs"]):
        raise ValueError("trust config unusable: its log keys are "
                         "not a list of vkey strings")
    if not isinstance(trust.get("witnesses", []), list):
        raise ValueError("trust config unusable: its witnesses are "
                         "not a list")
    if trust.get("record_keys") is not None and \
            not isinstance(trust["record_keys"], list):
        raise ValueError("trust config unusable: its record_keys "
                         "are not a list")
    log_keys, witness_keys = [], []
    for vkey in trust["logs"]:
        name, kid, type_, public = parse_vkey(vkey)
        if type_ == _TYPE_HYBRID:
            result.verdict = "UNSUPPORTED"
            result.detail = ("trust pins a hybrid SLH-DSA log key; "
                             "SLH-DSA checkpoint signatures are outside "
                             "the verified subset")
            return result
        if type_ != _TYPE_ED25519:
            raise ValueError(f"trust config: log key {name} has the "
                             f"wrong signature type")
        log_keys.append((name, kid, public))
    for w in trust.get("witnesses", []):
        if not isinstance(w, dict) or not isinstance(w.get("vkey"), str):
            raise ValueError("trust config unusable: a witness entry "
                             "has no vkey string")
        name, kid, type_, public = parse_vkey(w["vkey"])
        if type_ != _TYPE_COSIGNATURE:
            raise ValueError(f"trust config: witness key {name} has "
                             f"the wrong signature type")
        witness_keys.append((w["vkey"], name, kid, public))
    algs = trust.get("algs", ["ed25519"])
    if not isinstance(algs, list):
        raise ValueError("trust config unusable: its algs are not "
                         "a list")
    witnesses_required = trust.get("witnesses_required", 0)
    if not isinstance(witnesses_required, int) or \
            isinstance(witnesses_required, bool):
        raise ValueError("trust config unusable: its "
                         "witnesses_required is not an integer")
    if witnesses_required < 0:
        raise ValueError("trust config unusable: its "
                         "witnesses_required is negative")
    pinned_record_keys = None
    if trust.get("record_keys") is not None:
        pinned_record_keys = {}
        for spki_b64 in trust["record_keys"]:
            der = _b64decode(spki_b64)
            pinned_record_keys[_spki_kid(der)] = der

    def fail(check, detail, verdict="FAILED", tampered_seq=None):
        result.checks.append((check, False, detail))
        result.verdict, result.detail = verdict, detail
        result.tampered_seq = tampered_seq
        return result

    try:
        # ---- container + manifest (an index, never trusted)
        try:
            zf = zipfile.ZipFile(bundle_path)
        except zipfile.BadZipFile:
            return fail("bundle readable", "not a readable bundle: "
                                           "not a ZIP archive")
        names = zf.namelist()
        if len(names) != len(set(names)):
            return fail("bundle readable", "not a readable bundle: "
                                           "duplicate ZIP entries")
        for n in names:
            if n.startswith("/") or ".." in Path(n).parts:
                return fail("bundle readable",
                            f"not a readable bundle: unsafe entry {n!r}")
        if "manifest.json" not in names:
            return fail("bundle readable", "not a readable bundle: "
                                           "no manifest.json")
        try:
            files = {n: zf.read(n) for n in names if n != "manifest.json"}
            manifest_raw = zf.read("manifest.json")
        except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
            return fail("bundle readable",
                        f"not a readable bundle: {exc}")
        try:
            manifest = loads_strict(manifest_raw)
        except StrictJSONError as exc:
            return fail("manifest", f"manifest is not strict JSON: {exc}")
        if not isinstance(manifest, dict):
            return fail("manifest", "the manifest is not a JSON object")
        if manifest.get("format") != SUPPORTED_FORMAT:
            result.verdict = "UNSUPPORTED"
            result.detail = (f"bundle format {manifest.get('format')!r} "
                             f"is outside the verified subset "
                             f"({SUPPORTED_FORMAT} only)")
            return result
        min_ver = _version_tuple(manifest.get("verifier_min_version", "0"))
        if min_ver > VERIFIER_BASELINE:
            result.verdict = "UNSUPPORTED"
            result.detail = (f"bundle needs verifier >= "
                             f"{manifest.get('verifier_min_version')}; "
                             f"this verifier's subset baseline is "
                             f"{'.'.join(map(str, VERIFIER_BASELINE))}")
            return result
        if any(n.startswith("registry/") for n in files):
            result.verdict = "UNSUPPORTED"
            result.detail = ("run-set / registry bundles are outside "
                             "the verified subset")
            return result
        if any("/part-" in n for n in files):
            result.verdict = "UNSUPPORTED"
            result.detail = ("multi-part run files are outside the "
                             "verified subset")
            return result
        listed = manifest.get("files")
        if not isinstance(listed, dict):
            return fail("manifest", "the manifest lists no files")
        bad = sorted(n for n in set(listed) | set(files)
                     if n not in listed or n not in files
                     or listed[n] != hashlib.sha256(files[n]).hexdigest())
        if bad:
            return fail("manifest",
                        f"files differ from the manifest: "
                        f"{', '.join(bad[:5])}")
        result.checks.append(("manifest", True,
                              "every file is listed with its SHA-256 "
                              "and nothing else is in the bundle"))

        # ---- checkpoint note against the PINNED log key
        if "proofs/records.json" not in files:
            return fail("checkpoint", "bundle carries no "
                                      "proofs/records.json")
        try:
            proofs = loads_strict(files["proofs/records.json"])
        except StrictJSONError as exc:
            return fail("checkpoint", f"proofs are not strict JSON: {exc}")
        if not isinstance(proofs, dict):
            return fail("checkpoint", "proofs/records.json is not a "
                                      "JSON object")
        note_name = proofs.get("checkpoint")
        if not (isinstance(note_name, str)
                and note_name.startswith("checkpoints/")
                and note_name.endswith(".note") and note_name in files):
            return fail("checkpoint", "proofs name no checkpoint note "
                                      "in the bundle")
        try:
            note = _parse_note(files[note_name])
        except ValueError as exc:
            return fail("checkpoint", str(exc))
        pinned_log = {(name, kid): public for name, kid, public in log_keys}
        logged, cosigs = False, []
        seen_sigs = set()
        for name, blob in note.lines:
            if len(blob) < 5 or (name, blob[:4]) in seen_sigs:
                return fail("checkpoint",
                            "malformed or duplicated checkpoint "
                            "signature line")
            seen_sigs.add((name, blob[:4]))
            if (name, blob[:4]) in pinned_log:
                public = pinned_log[(name, blob[:4])]
                spki = _ED25519_SPKI_HEADER + public
                if not _ed25519_verify(spki, note.text.encode("utf-8"),
                                       blob[4:]):
                    return fail("checkpoint",
                                f"bad signature from pinned log key "
                                f"{name}")
                logged = logged or name == note.origin
                continue
            for vkey, wname, wkid, wpublic in witness_keys:
                if (wname, wkid) == (name, blob[:4]):
                    sig = blob[4:]
                    if len(sig) != 72:
                        return fail("checkpoint",
                                    f"malformed cosignature from pinned "
                                    f"witness {wname}")
                    ts = struct.unpack(">Q", sig[:8])[0]
                    msg = (f"cosignature/v1\ntime {ts}\n"
                           f"{note.text}").encode("utf-8")
                    spki = _ED25519_SPKI_HEADER + wpublic
                    if not _ed25519_verify(spki, msg, sig[8:]):
                        return fail("checkpoint",
                                    f"bad cosignature from pinned "
                                    f"witness {wname}")
                    cosigs.append(vkey)
        if not logged:
            return fail("checkpoint",
                        f"no signature from a pinned log key for "
                        f"origin {note.origin} — keys inside the "
                        f"bundle are never self-trusted")
        if note.size != proofs.get("tree_size"):
            return fail("checkpoint",
                        f"checkpoint tree size {note.size} but the "
                        f"proofs are for tree size "
                        f"{proofs.get('tree_size')}")
        result.origin, result.tree_size = note.origin, note.size
        result.checks.append(("checkpoint", True,
                              f"{note.origin} at tree size {note.size}, "
                              f"signed by its pinned log key"))
        if len(cosigs) < witnesses_required:
            return fail("witness quorum",
                        f"{len(cosigs)} pinned cosignature(s), "
                        f"{witnesses_required} required")
        result.checks.append(("witness quorum", True,
                              f"{len(cosigs)} pinned cosignature(s), "
                              f"{witnesses_required} required"))
        for n in sorted(files):
            if n.startswith(("rekor/", "tsa/")):
                result.unchecked.append(
                    f"{n}: present in the bundle, not verified "
                    f"(outside the verified subset)")

        inclusion = proofs.get("inclusion")
        if not isinstance(inclusion, dict):
            return fail("inclusion", "proofs carry no inclusion map")

        def included(record) -> bool:
            seq = record["event"].get("seq")
            path = inclusion.get(str(seq))
            if not isinstance(path, list):
                return False
            try:
                nodes = [_b64decode(p) for p in path]
            except (ValueError, binascii.Error):
                return False
            leaf = _leaf_hash(record["hash"][7:])
            return _verify_inclusion(seq, note.size, leaf, nodes, note.root)

        # ---- key records: the record-key timeline
        if "keys/records.jsonl" not in files:
            return fail("keys", "bundle carries no keys/records.jsonl")
        key_records = _jsonl_records(files["keys/records.jsonl"],
                                     "keys/records.jsonl")
        if not key_records:
            return fail("keys", "no key records in the bundle")
        timeline: dict[str, dict] = {}  # kid -> {spki, from, until}
        log_id = key_records[0]["event"].get("log_id")

        def keys_at(seq, kid):
            if pinned_record_keys is not None:
                return pinned_record_keys.get(kid)
            slot = timeline.get(kid)
            if slot is None or not isinstance(seq, int):
                return None
            if slot["from"] <= seq and (slot["until"] is None
                                        or seq <= slot["until"]):
                return slot["spki"]
            return None



        key_problems = []
        last_key_seq = -1
        for r in key_records:
            e = r.get("event")
            if not isinstance(e, dict):
                key_problems.append(
                    "a key record's event is not a JSON object")
                continue
            if e.get("type") not in ("signer.epoch", "key.retire") \
                    or e.get("log_id") != log_id \
                    or not isinstance(e.get("seq"), int) \
                    or e["seq"] <= last_key_seq:
                key_problems.append(
                    f"seq {e.get('seq')!r}: not a key record of this "
                    f"log, in chain order")
                continue
            last_key_seq = e["seq"]
            declared = {}
            if e["type"] == "signer.epoch":
                epoch_data = e.get("data")
                epoch_keys = epoch_data.get("keys", []) \
                    if isinstance(epoch_data, dict) else []
                if not isinstance(epoch_keys, list):
                    key_problems.append(
                        f"seq {e['seq']}: signer.epoch keys are not "
                        f"a list")
                    epoch_keys = []
                for k in epoch_keys:
                    if not isinstance(k, dict):
                        key_problems.append(
                            f"seq {e['seq']}: a signer.epoch key "
                            f"entry is not a JSON object")
                        continue
                    if "cert" in k:
                        result.verdict = "UNSUPPORTED"
                        result.detail = ("key certificates (cert in a "
                                         "signer.epoch key entry) are "
                                         "outside the verified subset")
                        return result
                    try:
                        der = _b64decode(k.get("spki"))
                    except (ValueError, binascii.Error):
                        key_problems.append(
                            f"seq {e['seq']}: key {k.get('kid')} has a "
                            f"bad SPKI")
                        continue
                    if _spki_kid(der) != k.get("kid") \
                            or _spki_alg(der) != k.get("alg"):
                        key_problems.append(
                            f"seq {e['seq']}: key {k.get('kid')} does "
                            f"not match its SPKI")
                        continue
                    declared[k["kid"]] = {"spki": der, "from": e["seq"],
                                          "until": None}
            if e["type"] == "key.retire":
                retire_data = e.get("data")
                target = retire_data.get("kid") \
                    if isinstance(retire_data, dict) else None
                if not isinstance(target, str) or target not in timeline:
                    key_problems.append(
                        f"seq {e['seq']}: retires an unknown key")
                elif retire_data.get("last_seq") is not None and \
                        not isinstance(retire_data.get("last_seq"), int):
                    key_problems.append(
                        f"seq {e['seq']}: retires key {target} with a "
                        f"last_seq that is not an integer")
                else:
                    timeline[target]["until"] = retire_data.get("last_seq")
            # the record itself: valid under a key live at its seq,
            # counting the keys its own epoch declares (self-signed
            # epoch, as in Tracekit's own verifier)
            merged = dict(timeline)
            merged.update(declared)

            def _merged_keys(s, kid, m=merged):
                if pinned_record_keys is not None:
                    return pinned_record_keys.get(kid)
                slot = m.get(kid)
                if slot is None or not isinstance(s, int):
                    return None
                if slot["from"] <= s and (slot["until"] is None
                                          or s <= slot["until"]):
                    return slot["spki"]
                return None

            _merged_keys.declared_kids = set(merged)
            try:
                _check_record_crypto(r, _merged_keys, algs)
            except _Fail as f:
                if f.verdict == "TAMPERED":
                    raise
                key_problems.append(f.detail)
            timeline.update(declared)
            if not included(r):
                key_problems.append(
                    f"seq {e['seq']}: key record is not included in "
                    f"the checkpointed tree")
        if key_problems or not timeline:
            return fail("keys", "; ".join(key_problems[:5]) or
                        "no key record declares a record key")
        keys_at.declared_kids = set(pinned_record_keys) \
            if pinned_record_keys is not None else set(timeline)
        result.checks.append(("keys", True,
                              f"{len(timeline)} record key(s) from "
                              f"{len(key_records)} key record(s), each "
                              f"included in the checkpointed tree"))

        # ---- runs
        run_names = sorted(n for n in files
                           if n.startswith("runs/")
                           and n.endswith(".jsonl"))
        if not run_names:
            return fail("run chain", "bundle carries no run files")
        by_seq = {r["event"]["seq"]: r for r in key_records
                  if isinstance(r.get("event"), dict)
                  and isinstance(r["event"].get("seq"), int)}
        total, gaps = 0, 0
        for name in run_names:
            records = _jsonl_records(files[name], name)
            if not records:
                return fail("run chain", f"{name}: a run has no records")
            if not isinstance(records[0].get("event"), dict):
                return fail("run chain",
                            f"{name}: a record's event is not a "
                            f"JSON object")
            head = records[0]["event"]
            for i, r in enumerate(records):
                e = r.get("event")
                if not isinstance(e, dict):
                    return fail("run chain",
                                f"{name}: a record's event is not a "
                                f"JSON object")
                if not isinstance(e.get("seq"), int) or \
                        isinstance(e.get("seq"), bool):
                    return fail("run chain",
                                f"{name}: a record's seq is not an "
                                f"integer")
                if e.get("run_seq") != i \
                        or e.get("run_prev_hash") != (
                            records[i - 1]["hash"] if i else ZERO_HASH) \
                        or (e.get("tenant"), e.get("run_id")) != (
                            head.get("tenant"), head.get("run_id")) \
                        or e.get("log_id") != log_id \
                        or (i and e.get("seq", 0)
                            <= records[i - 1]["event"].get("seq", 0)) \
                        or (i and records[i - 1]["event"].get("type")
                            == "run.final"):
                    return fail("run chain",
                                f"run {head.get('run_id')!r} run_seq {i} "
                                f"(seq {e.get('seq')!r}) does not "
                                f"continue the run",
                                verdict="TAMPERED",
                                tampered_seq=e.get("seq")
                                if isinstance(e.get("seq"), int) else None)
                if (e.get("type") == "run.registered") != (
                        i == 0 and head.get("run_id") != "tracekit/signer"):
                    return fail("run chain",
                                f"run {head.get('run_id')!r} run_seq {i} "
                                f"(seq {e.get('seq')!r}): run.registered "
                                f"must be a run's first and only "
                                f"registration",
                                verdict="TAMPERED",
                                tampered_seq=e.get("seq")
                                if isinstance(e.get("seq"), int) else None)
                predecessor = by_seq.get(e.get("seq", 0) - 1) \
                    if isinstance(e.get("seq"), int) else None
                if predecessor is not None \
                        and e.get("prev_hash") != predecessor["hash"]:
                    return fail("run chain",
                                f"seq {e['seq']}: prev_hash does not "
                                f"match the previous record in the "
                                f"bundle (seq {e['seq'] - 1})",
                                verdict="TAMPERED", tampered_seq=e["seq"])
                _check_record_crypto(r, keys_at, algs)
                by_seq[e["seq"]] = r
                if e.get("type") == "capture.gap":
                    gaps += 1
                if i == 0 and e.get("type") == "run.registered":
                    result.isolation = str(
                        e.get("data", {}).get("signer_isolation", ""))
            for edge in (records[0], records[-1]):
                if not included(edge):
                    return fail("inclusion",
                                f"seq {edge['event']['seq']}: the "
                                f"record's inclusion proof does not "
                                f"reach the checkpoint root")
            if records[-1]["event"].get("type") != "run.final":
                result.open_run = True
            total += len(records)
        result.records, result.runs, result.gaps = total, len(run_names), gaps
        result.checks.append(("signatures", True,
                              f"{total + len(key_records)} record(s), "
                              f"keys valid at their position"))
        result.checks.append(("run chain", True,
                              f"{len(run_names)} run(s), each "
                              f"contiguous from run_seq 0"))
        result.checks.append(("inclusion", True,
                              f"first and last records of "
                              f"{len(run_names)} run(s) are in the "
                              f"checkpointed tree of size {note.size}"))
    except _Fail as f:
        return fail(f.check, f.detail, verdict=f.verdict,
                    tampered_seq=f.tampered_seq)

    # global prev_hash, wherever the predecessor is in the bundle
    # (records of other runs are elided, so an absent predecessor is
    # not a failure — the run chain and inclusion proofs bind those)
    for seq in sorted(by_seq):
        pred = by_seq.get(seq - 1)
        if pred is not None \
                and by_seq[seq]["event"].get("prev_hash") != pred["hash"]:
            return fail("run chain",
                        f"seq {seq}: prev_hash does not match the "
                        f"previous record in the bundle (seq {seq - 1})",
                        verdict="TAMPERED", tampered_seq=seq)

    result.verdict = "VERIFIED"
    detail = (f"{result.records} record(s) across {result.runs} run(s), "
              f"checkpoint {result.origin} at tree size {result.tree_size}")
    if result.open_run:
        detail += "; open run (no run.final), verified to its last record"
    if gaps:
        detail += f"; {gaps} signed capture.gap record(s)"
    if result.isolation:
        detail += f"; signer isolation: {result.isolation}"
    result.detail = detail
    return result


def record_bundle_verdict(store_path, verdict: BundleVerdict,
                          bundle_name: str) -> dict:
    """Append a .tkb verdict to an AgentTrace store as an ordinary
    chained event (the attest.py pattern): the verdict ABOUT the
    bundle enters the record; the bundle's records never do."""
    from . import store as store_mod
    from .schema import new_event
    payload = verdict.as_dict()
    payload["bundle"] = bundle_name
    event = new_event(trace_id="attest",
                      ts=datetime.now(timezone.utc).isoformat(),
                      source="agenttrace", agent="agenttrace-cli",
                      type="tkb_verdict", payload=payload)
    store_mod.append_events(store_path, [event])
    return store_mod.load_events(store_path)[-1]
