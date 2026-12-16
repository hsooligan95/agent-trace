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

ENVELOPE_VERSION = "v1"
ERASURE_METHOD = "crypto-shredding: per-subject AES-256-GCM key destroyed"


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
            "— pip install \"agenttrace[signing]\"") from exc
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
    count = sum(1 for e in events
                if _is_envelope(e.get("payload"))
                and e["payload"]["subject_ref"] == ref)
    if count == 0:
        raise ValueError(
            "no encrypted events for this subject — nothing to shred; "
            "plaintext events are not erasable this way")
    # (3) The key must exist; fingerprint it before destroying it.
    keyring = load_keyring(keyring_path)
    key_bytes = _key_bytes(keyring, subject_id)
    fingerprint = key_fingerprint(key_bytes)
    # (4) Destroy the key: remove the subject and save the keyring.
    del keyring[subject_id]
    save_keyring(keyring_path, keyring)
    # (5) Append the receipt — an ordinary chained event carrying no
    # subject identifier and no payload content.
    attest._record(store_path, "erasure_receipt", {
        "subject_ref": ref,
        "events_shredded": count,
        "key_fingerprint": fingerprint,
        "method": ERASURE_METHOD,
        "erased_at": datetime.now(timezone.utc).isoformat(),
    })
    return store_mod.load_events(store_path)[-1]
