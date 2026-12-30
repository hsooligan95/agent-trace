"""Crypto-shredded erasure: GDPR Art. 17 for an append-only record.

The store is append-only and hash-chained, so an event cannot be
deleted without breaking the chain. Crypto-shredding resolves that:
a subject's payload is encrypted under a per-subject AES-256-GCM key
at capture time, and erasure destroys the key. The ciphertext stays,
the chain still verifies, and the content is computationally
unrecoverable. See ci/ERASURE_SPEC.md for the full spec and the
adversarial review this module is built to.

The keyring is a JSON file OUTSIDE the store, operator-held, mode
600: ``{subject_id: base64 key}``. Losing the keyring is losing the
data — by design. The store itself never holds a subject identifier,
only ``subject_ref``: sha256 of the subject id with a domain
separator. That is a pseudonym, not an anonymiser — a guessable
subject id can be tested against it by anyone who can compute the
hash (adversarial review point 3).

The ``cryptography`` package is the same optional dependency as
Ed25519 signing (``agenttrace[signing]``); its import is lazy so this
module imports fine without it.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from . import attest, store as store_mod
from .schema import STORE_FIELDS

ENVELOPE_VERSION = "v1"
ERASURE_METHOD = "crypto-shredding: per-subject AES-256-GCM key destroyed"
TYPE_CERTIFICATE = "erasure_certificate"


def _copy_classes(count: int, fingerprint: str) -> list[dict]:
    """Every copy class of a record, with its erasure disposition
    (backlog 60). Classes the store cannot reach are named EXTERNAL
    with the holder action required -- the 2026-12-29 gap-scan incident
    (a certified erasure, then the subject's bank details found
    verbatim in a trace export) is what happens when they go unnamed.
    """
    return [
        {"class": "store", "status": "shredded",
         "disposition": f"{count} encrypted events crypto-shredded; "
                        f"key destroyed (fingerprint {fingerprint})"},
        {"class": "anchors", "status": "retained-no-content",
         "disposition": "anchor entries carry hashes and signatures "
                        "only, no payload content; retained, chain "
                        "still verifiable"},
        {"class": "witness_log", "status": "retained-no-content",
         "disposition": "witness entries carry chain heads only, no "
                        "payload content; retained"},
        {"class": "evidence_packs", "status": "external",
         "disposition": "packs exported before this erasure are "
                        "self-contained and not enumerable from the "
                        "store; holders MUST destroy exported copies "
                        "of this subject's events"},
        {"class": "siem_otel_exports", "status": "external",
         "disposition": "events forwarded to SIEM/OTel collectors "
                        "before this erasure live outside the store; "
                        "retention there is the collector owner's "
                        "responsibility"},
    ]


def _assess_certificates(events: list[dict]) -> list[dict]:
    """Check every erasure_certificate against the receipt it cites."""
    by_seq = {e["seq"]: e for e in events}
    out = []
    for cert in (e for e in events if e.get("type") == TYPE_CERTIFICATE):
        payload = cert.get("payload") or {}
        problems: list[str] = []
        receipt = by_seq.get(payload.get("receipt_seq"))
        if receipt is None or receipt.get("type") != "erasure_receipt":
            problems.append(
                f"receipt_seq {payload.get('receipt_seq')} does not "
                f"name an erasure_receipt event")
        else:
            rp = receipt.get("payload") or {}
            for field in ("subject_ref", "events_shredded",
                          "key_fingerprint"):
                if payload.get(field) != rp.get(field):
                    problems.append(
                        f"{field} does not match the cited receipt")
        classes = [c.get("class") for c in payload.get("copies") or []]
        for required in ("store", "anchors", "witness_log",
                         "evidence_packs", "siem_otel_exports"):
            if required not in classes:
                problems.append(f"copy class {required!r} not enumerated")
        out.append({"seq": cert["seq"],
                    "subject_ref": payload.get("subject_ref"),
                    "receipt_seq": payload.get("receipt_seq"),
                    "valid": not problems, "problems": problems,
                    "copies": payload.get("copies") or []})
    return out


def erasure_certificates(store_path) -> list[dict]:
    """Assess the erasure certificates recorded in a store."""
    return _assess_certificates(store_mod.load_events(store_path))


class KeyUnavailable(Exception):
    """No key is available for a subject — it was never created, or
    it has been destroyed by erasure. After erasure this is the
    expected, permanent state."""


def _aesgcm():
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError as exc:
        raise ValueError(
            "crypto-shredded erasure needs the 'cryptography' package "
            "— pip install cryptography") from exc
    return AESGCM


def subject_ref(subject_id: str) -> str:
    """One-way reference to a subject: sha256 hex of the domain-
    separated subject id. The store holds only this, never the id."""
    return hashlib.sha256(
        ("agenttrace-subject:" + subject_id).encode("utf-8")).hexdigest()


def key_fingerprint(key_bytes: bytes) -> str:
    """Short fingerprint of a subject key: sha256(key)[:16]. Recorded
    on the erasure receipt so it proves WHICH key died without
    revealing anything about it."""
    return hashlib.sha256(key_bytes).hexdigest()[:16]


def generate_subject_key() -> bytes:
    """A fresh per-subject key: 32 random bytes from the OS CSPRNG."""
    return os.urandom(32)


# ------------------------------------------------------------------
# Keyring (operator-held JSON file, mode 600, outside the store)

def load_keyring(path) -> dict:
    """Load the keyring at ``path``; {} when the file does not exist."""
    path = Path(path)
    if not path.exists():
        return {}
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError(f"keyring at {path} is not a JSON object")
    return {str(k): str(v) for k, v in doc.items()}


def save_keyring(path, keyring: dict) -> Path:
    """Write the keyring atomically (temp file in the same directory,
    then os.replace) with file mode 600. Parent dirs are created."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent),
                                    prefix=path.name + ".", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(keyring, indent=2, sort_keys=True) + "\n")
        tmp.chmod(0o600)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    path.chmod(0o600)
    return path


def add_subject_key(keyring_path, subject_id: str) -> str:
    """Create a fresh key for ``subject_id`` in the keyring at
    ``keyring_path`` (creating the keyring if needed) and return the
    new key's fingerprint. Refuses to overwrite an existing subject
    key: replacing a key would orphan that subject's earlier events.
    """
    keyring = load_keyring(keyring_path)
    if subject_id in keyring:
        raise ValueError(
            f"subject {subject_id!r} already has a key in this keyring; "
            "refusing to replace it (the old key's events would be "
            "orphaned)")
    key_bytes = generate_subject_key()
    keyring[subject_id] = base64.b64encode(key_bytes).decode("ascii")
    save_keyring(keyring_path, keyring)
    return key_fingerprint(key_bytes)


def _key_bytes(keyring: dict, subject_id: str) -> bytes:
    try:
        encoded = keyring[subject_id]
    except KeyError:
        raise KeyUnavailable(
            f"no key available for subject {subject_id!r} "
            "(never created, or destroyed by erasure)") from None
    return base64.b64decode(encoded.encode("ascii"))


# ------------------------------------------------------------------
# Capture: encrypt a subject's payload into an envelope

def _is_envelope(payload) -> bool:
    return (isinstance(payload, dict)
            and payload.get("__enc") == ENVELOPE_VERSION
            and isinstance(payload.get("subject_ref"), str)
            and isinstance(payload.get("nonce"), str)
            and isinstance(payload.get("ct"), str))


def encrypt_payload(payload: dict, key_bytes: bytes, subject_id: str) -> dict:
    """Encrypt ``payload`` under ``key_bytes`` into an envelope dict.

    The plaintext is the canonical JSON of the payload; the envelope's
    subject_ref is the GCM associated data, so a ciphertext cannot be
    transplanted onto another subject's envelope.
    """
    AESGCM = _aesgcm()
    ref = subject_ref(subject_id)
    nonce = os.urandom(12)
    ct = AESGCM(key_bytes).encrypt(
        nonce, store_mod.canonical(payload).encode("utf-8"),
        ref.encode("ascii"))
    return {
        "__enc": ENVELOPE_VERSION,
        "subject_ref": ref,
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ct": base64.b64encode(ct).decode("ascii"),
    }


def append_subject_event(store_path, event: dict, subject_id: str,
                         keyring_path) -> dict:
    """Append ``event`` to the store with its payload encrypted under
    the subject's key. The caller's event is not mutated. Returns the
    stored event (with seq / prev_hash / hash). Raises KeyUnavailable
    if the subject has no key in the keyring."""
    keyring = load_keyring(keyring_path)
    key_bytes = _key_bytes(keyring, subject_id)
    sealed = copy.deepcopy(event)
    # A source event loaded from a store carries that store's
    # store-assigned fields (seq / prev_hash / hash). They belong to
    # the old store: append_events assigns fresh ones, and a stale
    # hash left in the copy would be hashed into the new event,
    # sealing a record that fails verification at its own seq.
    # Strip them here so callers never have to.
    for field in STORE_FIELDS:
        sealed.pop(field, None)
    sealed["payload"] = encrypt_payload(event.get("payload", {}),
                                        key_bytes, subject_id)
    store_mod.append_events(store_path, [sealed])
    return store_mod.load_events(store_path)[-1]


# ------------------------------------------------------------------
# Read: restore envelope payloads in memory (nothing is written back)

def decrypt_event(event: dict, keyring: dict) -> dict:
    """Return a copy of ``event`` with an encrypted payload restored.

    A non-envelope event is returned unchanged. An envelope whose
    subject has no key in ``keyring`` raises KeyUnavailable — after
    erasure, that is the expected, permanent state. A tampered
    ciphertext raises ValueError (GCM authentication failure).
    """
    payload = event.get("payload")
    if not _is_envelope(payload):
        return event
    ref = payload["subject_ref"]
    match = None
    for candidate_id, encoded in keyring.items():
        if subject_ref(candidate_id) == ref:
            match = encoded
            break
    if match is None:
        raise KeyUnavailable(
            f"no key available for subject_ref {ref} "
            "(never created, or destroyed by erasure)")
    AESGCM = _aesgcm()
    key_bytes = base64.b64decode(match.encode("ascii"))
    nonce = base64.b64decode(payload["nonce"].encode("ascii"))
    ct = base64.b64decode(payload["ct"].encode("ascii"))
    try:
        plaintext = AESGCM(key_bytes).decrypt(
            nonce, ct, ref.encode("ascii"))
    except Exception as exc:
        raise ValueError(
            "encrypted payload failed AES-256-GCM decryption "
            "(tampered ciphertext or wrong key)") from exc
    out = copy.deepcopy(event)
    out["payload"] = json.loads(plaintext.decode("utf-8"))
    return out


def decrypt_events(events: list[dict], keyring: dict) -> list[dict]:
    """Decrypt a list of events (see decrypt_event)."""
    return [decrypt_event(e, keyring) for e in events]


# ------------------------------------------------------------------
# Erasure verification: re-verify every receipt in a store

def _keyring_fingerprints(keyring: dict) -> set:
    """Fingerprints of every key currently in ``keyring``. The
    receipt names the destroyed key by fingerprint, so presence is
    checked against THAT key, not just the subject slot: a fresh key
    created for the same subject after erasure is a different key
    and does not resurrect the shredded ciphertext."""
    prints = set()
    for encoded in keyring.values():
        try:
            prints.add(key_fingerprint(
                base64.b64decode(str(encoded).encode("ascii"))))
        except Exception:
            continue
    return prints


def erasure_report(store_path, keyring_path=None) -> dict:
    """Re-verify every erasure recorded in the store at ``store_path``.

    For each ``erasure_receipt`` event, this checks: (1) the store's
    hash chain verifies end-to-end; (2) the destroyed key — named on
    the receipt by fingerprint — is absent from the keyring at
    ``keyring_path`` (when one is given); (3) every still-sealed
    envelope event for the receipt's subject_ref fails decryption
    with the current keyring, i.e. no payload recovers; and (4) the
    number of sealed envelope events found matches the receipt's
    ``events_shredded`` count. A store with no receipts is a plain
    finding (verdict ``NO ERASURES RECORDED``), never an error and
    never a pass. Without a keyring the key's absence cannot be
    confirmed, so receipts are ``UNCONFIRMABLE``, not verified.
    """
    report = {
        "store": str(store_path),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "chain_ok": False,
        "chain_detail": "",
        "broken_seq": None,
        "event_count": 0,
        "head_hash": store_mod.GENESIS,
        "keyring_provided": keyring_path is not None,
        "keyring": str(keyring_path) if keyring_path is not None else None,
        "receipts": [],
        "receipt_count": 0,
        "verdict": "FAILED",
    }
    try:
        chain = store_mod.verify(store_path)
    except Exception as exc:  # unreadable / unsupported store
        report["chain_detail"] = f"verification error: {exc}"
        return report
    report["chain_ok"] = bool(chain.ok)
    report["chain_detail"] = chain.detail
    report["broken_seq"] = chain.broken_seq
    report["event_count"] = chain.count
    try:
        events = store_mod.load_events(store_path)
    except Exception as exc:
        if chain.ok:
            report["chain_ok"] = False
            report["chain_detail"] = f"could not load events: {exc}"
        return report
    if events:
        report["head_hash"] = events[-1].get("hash", store_mod.GENESIS)
    keyring: dict = {}
    if keyring_path is not None:
        keyring = load_keyring(keyring_path)
    live_fingerprints = _keyring_fingerprints(keyring)
    receipt_events = [e for e in events
                      if e.get("type") == "erasure_receipt"]
    for receipt in receipt_events:
        payload = receipt.get("payload") or {}
        ref = payload.get("subject_ref", "")
        fingerprint = payload.get("key_fingerprint", "")
        claimed = payload.get("events_shredded")
        findings: list[str] = []
        sealed = [e for e in events
                  if _is_envelope(e.get("payload"))
                  and e["payload"]["subject_ref"] == ref]
        sealed_found = len(sealed)
        # (2) Is the destroyed key absent?
        if keyring_path is None:
            key_status = "KEYRING NOT PROVIDED"
            findings.append(
                "no keyring was provided, so the destroyed key's "
                "absence cannot be confirmed")
        elif fingerprint and fingerprint in live_fingerprints:
            key_status = "KEY STILL PRESENT"
            findings.append(
                f"the key with fingerprint {fingerprint} named on "
                "the receipt is still present in the keyring — the "
                "shred claim does not hold while the key lives")
        else:
            key_status = "KEY ABSENT"
            # A different key for the same subject_ref is not the
            # destroyed key, but an attestation should name it.
            for candidate_id in keyring:
                if subject_ref(candidate_id) == ref:
                    findings.append(
                        "a key for this subject exists in the keyring "
                        "but its fingerprint differs from the receipt "
                        "— it is not the destroyed key (it may have "
                        "been created after the erasure)")
                    break
        # (3) Ciphertext unrecoverable: no sealed event may decrypt.
        attempts_failed = 0
        decrypted = 0
        for sealed_event in sealed:
            try:
                decrypt_event(sealed_event, keyring)
                decrypted += 1
            except Exception:
                # KeyUnavailable (no key) or a GCM failure under a
                # different key: either way the payload did not
                # recover.
                attempts_failed += 1
        if decrypted:
            findings.append(
                f"{decrypted} of {sealed_found} sealed envelope "
                "event(s) for this subject still decrypt with the "
                "current keyring — their payloads are recoverable")
        # (4) Count check: sealed envelopes vs the receipt's claim.
        if claimed is not None and sealed_found != claimed:
            findings.append(
                f"count mismatch: receipt claims {claimed} events "
                f"shredded but {sealed_found} sealed envelope "
                "event(s) for this subject were found in the store")
        # Status: a broken chain fails every receipt with the report.
        if not chain.ok:
            status = "FAILED"
            findings.append(
                f"the store's hash chain does not verify "
                f"(broken at seq {chain.broken_seq}: {chain.detail})"
                " — no receipt in a broken record can be relied on")
        elif key_status == "KEY STILL PRESENT" or decrypted:
            status = "FAILED"
        elif claimed is not None and sealed_found != claimed:
            status = "FAILED"
        elif key_status == "KEYRING NOT PROVIDED":
            status = "UNCONFIRMABLE"
        else:
            status = "VERIFIED"
        report["receipts"].append({
            "seq": receipt.get("seq"),
            "subject_ref": ref,
            "key_fingerprint": fingerprint,
            "method": payload.get("method", ""),
            "erased_at": payload.get("erased_at", ""),
            "events_shredded": claimed,
            "sealed_events_found": sealed_found,
            "key_status": key_status,
            "decrypt_attempts": sealed_found,
            "decrypt_attempts_failed": attempts_failed,
            "decrypt_succeeded": decrypted,
            "status": status,
            "findings": findings,
        })
    report["receipt_count"] = len(report["receipts"])
    report["receipts_count"] = report["receipt_count"]
    # Certificates (backlog 60) ride along additively: assessed, and an
    # invalid certificate fails the verdict like a failed receipt.
    report["certificates"] = _assess_certificates(events)
    if not report["receipts"]:
        report["verdict"] = ("NO ERASURES RECORDED" if chain.ok
                             else "FAILED")
    elif not chain.ok:
        report["verdict"] = "FAILED"
    elif any(r["status"] == "FAILED" for r in report["receipts"]):
        report["verdict"] = "FAILED"
    elif any(not c["valid"] for c in report["certificates"]):
        report["verdict"] = "FAILED"
    elif any(r["status"] == "UNCONFIRMABLE" for r in report["receipts"]):
        report["verdict"] = "UNCONFIRMABLE"
    else:
        report["verdict"] = "VERIFIED"
    return report


def render_erasure_report(report: dict) -> str:
    """Render an erasure_report dict as a standalone Markdown
    attestation an operator / DPO can sign. The wording is kept
    honest on purpose: this is evidence FOR an erasure attestation,
    not a declaration of GDPR compliance (see the limits section)."""
    lines = ["# AgentTrace erasure verification report", ""]
    lines.append(f"**Verdict: {report.get('verdict', 'FAILED')}**")
    lines.append("")
    lines += ["## Record identification", "",
              f"- Store: `{report.get('store', '')}`",
              f"- Store head hash: `{report.get('head_hash', '')}`",
              f"- Events in store: {report.get('event_count', 0)}",
              f"- Hash chain: "
              f"{'OK — every hash verified' if report.get('chain_ok') else 'BROKEN'}"
              + ("" if report.get("chain_ok") else
                 f" at seq {report.get('broken_seq')}: "
                 f"{report.get('chain_detail', '')}"),
              f"- Erasure receipts found: "
              f"{report.get('receipt_count', len(report.get('receipts', [])))}",
              f"- Keyring checked: "
              f"`{report['keyring']}`" if report.get("keyring")
              else "- Keyring checked: none provided — key absence "
                   "could not be confirmed",
              f"- Generated: {report.get('generated_at', '')}",
              ""]
    lines += ["## Erasure receipts", ""]
    receipts = report.get("receipts") or []
    if not receipts:
        lines += ["No erasures recorded: this store contains no "
                  "erasure_receipt events. This report makes no "
                  "erasure claim for any subject.", ""]
    else:
        lines += ["| Receipt seq | Subject ref | Key fingerprint | "
                  "Events shredded (receipt) | Sealed events found | "
                  "Key status | Decrypt attempts failed | Status |",
                  "| --- | --- | --- | --- | --- | --- | --- | --- |"]
        for r in receipts:
            lines.append(
                f"| {r.get('seq')} | `{str(r.get('subject_ref', ''))[:16]}…` "
                f"| `{r.get('key_fingerprint', '')}` "
                f"| {r.get('events_shredded')} "
                f"| {r.get('sealed_events_found')} "
                f"| {r.get('key_status')} "
                f"| {r.get('decrypt_attempts_failed')} "
                f"| {r.get('status')} |")
        lines.append("")
        for r in receipts:
            if r.get("findings"):
                lines.append(f"Findings for receipt at seq {r.get('seq')}:")
                for finding in r["findings"]:
                    lines.append(f"- {finding}")
                lines.append("")
    lines += ["## Method", "",
              "Erasure was performed by crypto-shredding as specified "
              "in `ci/ERASURE_SPEC.md`: each subject's payloads were "
              "encrypted at capture under a per-subject AES-256-GCM "
              "key, and erasure destroyed that key and appended an "
              "in-band `erasure_receipt` event to the hash-chained "
              "record. This report re-verified, for every receipt: "
              "that the hash chain verifies end-to-end; that the "
              "destroyed key (named on the receipt by fingerprint) "
              "is absent from the operator keyring; that every "
              "still-sealed envelope event for the subject fails "
              "decryption with the current keyring; and that the "
              "number of sealed envelope events found matches the "
              "receipt's shredded count. The ciphertext remains in "
              "the record, so the chain — and every other subject's "
              "evidence — still verifies.", ""]
    lines += ["## Honest limits", "",
              "- This report is evidence FOR an erasure attestation. "
              "It is not a declaration of GDPR compliance: whether "
              "crypto-shredding satisfies a given regulator's reading "
              "of GDPR Art. 17 is a legal judgement for the operator.",
              "- Metadata is not erased: timestamps, source, agent, "
              "trace_id, and the fact that encrypted events exist all "
              "remain in the record. For many subjects the metadata "
              "is itself personal data.",
              "- Plaintext events are not erased: only payloads "
              "captured as encrypted envelopes under a subject key "
              "are shredded. Events captured without encryption are "
              "untouched and unshreddable by this method.",
              "- `subject_ref` is a pseudonym, not an anonymiser: a "
              "guessable subject identifier can be tested against it "
              "by anyone who can compute the hash.",
              "- Keyring backups defeat erasure: a backed-up copy of "
              "the destroyed key would resurrect the data. Rotating "
              "or destroying keyring backups with the key is an "
              "operator duty this tool cannot perform or verify.",
              "- Copies of the store made before erasure hold the "
              "same ciphertext; it is equally unrecoverable without "
              "the key, but this report verifies only the store "
              "named above.", ""]
    lines += ["## Signature", "",
              "Operator: ______________________________  "
              "Date: ______________", "",
              "Data Protection Officer: ______________________________  "
              "Date: ______________", ""]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------
# Erasure: destroy the key, record the receipt in-band

def erase_subject(store_path, keyring_path, subject_id: str) -> dict:
    """Erase ``subject_id`` by crypto-shredding: destroy its key and
    append an erasure_receipt event to the store. Returns the stored
    receipt event.

    Refuses (ValueError) on a broken chain, and when the subject has
    zero encrypted events — a receipt claiming an erasure that
    shredded nothing would be a false statement in the record.
    Plaintext events are not erasable this way. Raises KeyUnavailable
    when the subject has encrypted events but no key in the keyring.
    """
    # (1) Verify the chain first; refuse to touch a broken record.
    result = store_mod.verify(store_path)
    if not result.ok:
        raise ValueError(
            f"refusing to erase: store fails verification "
            f"at seq {result.broken_seq} ({result.detail})")
    # (2) Count the subject's encrypted events; refuse when zero.
    ref = subject_ref(subject_id)
    events = store_mod.load_events(store_path)
    subject_events = [e for e in events
                      if _is_envelope(e.get("payload"))
                      and e["payload"]["subject_ref"] == ref]
    count = len(subject_events)
    if count == 0:
        raise ValueError(
            "no encrypted events for this subject — nothing to shred; "
            "plaintext events are not erasable this way")
    # (2b) Legal holds gate erasure (backlog 58): an active hold
    # covering any of the subject's events refuses the erasure, and
    # the refusal names the hold.
    from . import holds as holds_mod
    blocking = holds_mod.holds_covering(events, subject_events)
    if blocking:
        hold = blocking[0]
        raise ValueError(
            f"refusing to erase: legal hold {hold['payload']['matter']!r} "
            f"(placed by {hold['payload']['by']}, seq {hold['seq']}) "
            f"covers this erasure; lift the hold first")
    # (3) The key must exist; fingerprint it before destroying it.
    keyring = load_keyring(keyring_path)
    key_bytes = _key_bytes(keyring, subject_id)
    fingerprint = key_fingerprint(key_bytes)
    # (4) Destroy the key: remove the subject and save the keyring.
    del keyring[subject_id]
    save_keyring(keyring_path, keyring)
    # (5) Append the receipt — an ordinary chained event carrying no
    # subject identifier and no payload content.
    receipt = attest._record(store_path, "erasure_receipt", {
        "subject_ref": ref,
        "events_shredded": count,
        "key_fingerprint": fingerprint,
        "method": ERASURE_METHOD,
        "erased_at": datetime.now(timezone.utc).isoformat(),
    })
    # (6) Append the erasure certificate (backlog 60): a chained event
    # enumerating every copy class of the record and its disposition,
    # citing the receipt by seq, so "erased" is a checkable claim
    # (erasure_certificates re-derives the citation) instead of an
    # assertion about the store alone.
    attest._record(store_path, TYPE_CERTIFICATE, {
        "subject_ref": ref,
        "receipt_seq": receipt["seq"],
        "events_shredded": count,
        "key_fingerprint": fingerprint,
        "copies": _copy_classes(count, fingerprint),
        "certified_at": datetime.now(timezone.utc).isoformat(),
    })
    return receipt
