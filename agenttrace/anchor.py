"""Signed chain heads and the external anchor log (Red Team F1 fix).

The hash chain in store.py proves internal consistency only: anyone
who can write the store can rewrite it wholesale, recompute every
hash, and produce a store that verifies "Chain OK" -- the chain is
anchored to nothing outside itself (Red Team Audit Run #1, F1).

This module adds the missing provenance:

* The chain head (trace ID + event count + head hash) is signed with
  HMAC-SHA256 under a key that lives OUTSIDE the trace data -- the
  AGENTTRACE_SIGNING_KEY environment variable (a repository secret in
  CI). Store writers never see the key, so a rewritten history cannot
  produce a valid signature for its new head.
* Signed heads are appended to an anchor log (ci/chain-anchors.jsonl
  in the nightly drill) that lives outside the store and is committed
  back by CI, so git history witnesses it. Each anchor also signs the
  previous anchor's signature, chaining the log itself: editing or
  deleting a past anchor breaks every later signature.
* Anchored verification FAILS -- it does not merely flag -- when the
  chain is broken, when the store's head matches no anchor, when an
  anchor's signature does not check out under the current key, or
  when the anchor log itself was tampered with.

Plain store.verify() is unchanged: existing histories keep verifying
exactly as before. Anchored verification is the strict mode the
nightly drill gates on.

Anchor entries are version 1 for single-trace stores (a `trace_id`)
and version 2 for multi-trace stores (a sorted `trace_ids` list --
operational stores such as the swarm pilot's, one trace per unit of
work). Both versions sign the whole entry the same way, so one log
can chain v1 and v2 anchors together. See
ci/MULTITRACE_ANCHOR_SPEC.md.

Version 3 entries sign with Ed25519 instead of HMAC: the public key
travels in the entry and anyone can verify without a shared secret
(an assessor pins the key fingerprint out-of-band). One log may mix
all three versions. See ci/ASYMMETRIC_ANCHOR_SPEC.md.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import store as store_mod
from .schema import parse_record

ENV_VAR = "AGENTTRACE_SIGNING_KEY"
REQUIRE_ENV_VAR = "AGENTTRACE_REQUIRE_KEY"
MIN_KEY_CHARS = 16


@dataclass
class AnchorResult:
    ok: bool
    detail: str = ""
    anchors_checked: int = 0
    last_good_anchor: dict | None = None
    # Machine-readable outcome. Callers branch on this, never on
    # `detail`: detail can echo text from the file being judged.
    # verified / extension / signer_mismatch / needs_key / failed
    state: str = ""
    # key_ids whose signatures verified, in first-seen order
    signers: tuple[str, ...] = ()

    def __post_init__(self):
        if not self.state:
            self.state = "verified" if self.ok else "failed"


def required_signers(value=None) -> frozenset[str] | None:
    """Normalise the key(s) a verifier insists on; None means no pin.

    Each key is a 16-hex key_id, or the full Ed25519 public key as
    base64 or 64 hex. The full key is the stronger pin: a key_id is
    only 64 bits of its hash. Anything else raises -- a pin that
    cannot be read must never act like no pin.
    """
    if value is None:
        return None
    if isinstance(value, frozenset):
        return value
    out = set()
    for raw in ([value] if isinstance(value, str) else value):
        text = raw.strip()
        if re.fullmatch(r"[0-9a-fA-F]{16}|[0-9a-fA-F]{64}", text):
            out.add(text.lower())
            continue
        try:
            public = base64.b64decode(text, validate=True)
        except ValueError:
            public = b""
        if len(public) != 32:
            raise ValueError(
                f"required key {text!r} is not a 16-character key id "
                f"or an Ed25519 public key (base64 or 64 hex)")
        out.add(public.hex())
    if not out:
        raise ValueError("no required key given")
    return frozenset(out)


def required_signers_from_env() -> frozenset[str] | None:
    """The ambient pin: AGENTTRACE_REQUIRE_KEY, comma-separated."""
    raw = os.environ.get(REQUIRE_ENV_VAR, "")
    return required_signers(raw.split(",")) if raw.strip() else None


def signer_allowed(entry: dict, required: frozenset[str] | None) -> bool:
    """Whether an entry whose signature ALREADY verified was signed by
    a required key. No pin allows everything."""
    if required is None or entry.get("key_id") in required:
        return True
    return (entry.get("sig_alg") == "ed25519" and
            base64.b64decode(entry["public_key"]).hex() in required)


def signer_status(result: AnchorResult, required) -> str:
    """One line saying whether anyone checked WHO signed."""
    who = ", ".join(result.signers) or "none"
    if required is None:
        return (f"NOT AUTHENTICATED — signed by key {who}, but no required "
                f"key was given, so a record re-signed by someone else "
                f"would also pass. Get the key id from the operator by "
                f"another route and pass --require-key.")
    return f"OK — every anchor is signed by a required key ({who})."


def key_from_env() -> str:
    """Read and validate the signing key.

    Resolution order: the AGENTTRACE_SIGNING_KEY environment variable
    (CI and scripts), then the key file the setup wizard created at
    ~/.agenttrace/signing-key (interactive use — the file is mode
    600 and never enters the repo, the store, or the anchor log).
    Only a short fingerprint (key_id) is ever recorded, so a reader
    can tell WHICH key signed an anchor without learning anything
    about the key itself.
    """
    key = os.environ.get(ENV_VAR, "")
    if not key:
        from . import config as config_mod
        key_file = config_mod.key_path()
        if key_file.exists():
            key = key_file.read_text(encoding="utf-8").strip()
    if not key:
        raise ValueError(f"{ENV_VAR} is not set and no saved signing "
                         "key exists (run `agenttrace setup`)")
    if len(key) < MIN_KEY_CHARS:
        raise ValueError(
            f"signing key is too short ({len(key)} chars); "
            f"use at least {MIN_KEY_CHARS}")
    return key


def key_id(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def _sign(key: str, payload: dict) -> str:
    msg = store_mod.canonical(payload).encode()
    return hmac.new(key.encode(), msg, hashlib.sha256).hexdigest()


# ------------------------------------------------------------------
# Ed25519 (version 3 entries): public-key signatures an assessor can
# verify with no shared secret. The `cryptography` package is an
# optional dependency (agenttrace[signing]); imports are lazy so the
# HMAC path stays stdlib-only.

def _ed25519():
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PrivateKey, Ed25519PublicKey)
    except ImportError as exc:
        raise ValueError(
            "Ed25519 signing needs the 'cryptography' package — "
            "install it with: pip install cryptography") from exc
    return Ed25519PrivateKey, Ed25519PublicKey


def generate_ed25519_key():
    """A fresh Ed25519 private key object."""
    Ed25519PrivateKey, _ = _ed25519()
    return Ed25519PrivateKey.generate()


def save_ed25519_key(private_key, path) -> Path:
    """Write the private key as PKCS8 PEM, mode 600. Refuses to
    overwrite an existing key file."""
    _ed25519()  # clean ValueError when the signing extra is absent
    from cryptography.hazmat.primitives import serialization
    path = Path(path)
    if path.exists():
        raise ValueError(f"refusing to overwrite existing key: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption())
    path.write_bytes(pem)
    path.chmod(0o600)
    return path


def load_ed25519_key(path):
    """Load an Ed25519 private key from a PKCS8 PEM file, or None
    when the file does not exist.

    The existence check comes FIRST, before any cryptography
    import: on a base install (no agenttrace[signing] extra) a
    missing key file must read as "no Ed25519 key" so callers fall
    back to HMAC, not die with ModuleNotFoundError. When a key
    file DOES exist but the package is missing, _ed25519() raises
    the plain-language ValueError — an explicitly configured
    Ed25519 setup is never silently downgraded."""
    path = Path(path)
    if not path.exists():
        return None
    Ed25519PrivateKey, _ = _ed25519()
    from cryptography.hazmat.primitives import serialization
    key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError(f"{path} does not hold an Ed25519 private key")
    return key


def ed25519_public_b64(private_key) -> str:
    import base64
    from cryptography.hazmat.primitives import serialization
    raw = private_key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode()


def ed25519_key_id(private_key) -> str:
    """Fingerprint of the public key: first 16 hex of its sha256.
    This is the value an assessor pins out-of-band."""
    import base64
    raw = base64.b64decode(ed25519_public_b64(private_key))
    return hashlib.sha256(raw).hexdigest()[:16]


def _sign_ed25519(private_key, payload: dict) -> str:
    import base64
    msg = store_mod.canonical(payload).encode()
    return base64.b64encode(private_key.sign(msg)).decode()


def _verify_ed25519(public_b64: str, signature_b64: str, payload: dict) -> bool:
    import base64
    _, Ed25519PublicKey = _ed25519()  # before the exceptions import,
    # so a missing package raises the clean ValueError, not a traceback
    from cryptography.exceptions import InvalidSignature
    if not isinstance(public_b64, str) or not isinstance(signature_b64, str):
        return False
    try:
        public = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_b64))
        public.verify(base64.b64decode(signature_b64),
                      store_mod.canonical(payload).encode())
    except (InvalidSignature, ValueError, TypeError):
        return False
    return True


def _signature_payload(entry: dict) -> dict:
    # "tsa" is excluded alongside "signature": the RFC 3161 token can
    # only be requested after signing, and it is self-authenticating
    # (the TSA signs the imprint of the signature itself), so it does
    # not need — and cannot have — the anchor signature's coverage.
    return {k: v for k, v in entry.items()
            if k not in ("signature", "tsa")}


def head_of(path: str | Path) -> tuple[str, int, str]:
    """Return (trace_id, event_count, head_hash) for a store.

    Raises ValueError if the store's chain does not verify -- a head
    is only worth signing once the chain beneath it checks out.
    Single-trace stores only; see store_head() for the multi-trace
    form.
    """
    trace_ids, count, head = store_head(path)
    if len(trace_ids) != 1:
        raise ValueError(f"store holds multiple trace IDs: {trace_ids}")
    return trace_ids[0], count, head


def store_head(path: str | Path, *,
               events: list[dict] | None = None) -> tuple[list[str], int, str]:
    """Return (trace_ids, event_count, head_hash) for a store.

    trace_ids is the sorted list of distinct trace IDs in the store
    (one entry for a single-trace store, many for an operational
    multi-trace store). Raises ValueError if the store's chain does
    not verify -- a head is only worth signing once the chain beneath
    it checks out.

    `events` is an optimisation for callers that have JUST verified
    the chain and already hold the loaded events (evidence gather):
    the head is derived from them instead of re-verifying and
    re-reading the store. Callers passing `events` take on the
    verify guarantee themselves -- pass only events from a store
    whose verification succeeded in this process.
    """
    if events is None:
        result = store_mod.verify(path)
        if not result.ok:
            raise ValueError(
                f"refusing to take the head of a broken chain: "
                f"seq {result.broken_seq} ({result.detail})")
        events = store_mod.load_events(path)
    if not events:
        raise ValueError("empty store has no chain head")
    trace_ids = sorted({e["trace_id"] for e in events})
    return trace_ids, len(events), events[-1]["hash"]


def _anchor_scope(entry: dict) -> list[str] | None:
    """The trace scope an anchor entry covers: [trace_id] for a
    single-trace entry (v1, or v3 single-trace), its trace_ids list
    for a multi-trace entry (v2, or v3 multi-trace), else None."""
    ids = entry.get("trace_ids")
    if isinstance(ids, list):
        if not all(isinstance(i, str) for i in ids):
            return None
        return sorted(ids)
    trace_id = entry.get("trace_id")
    return [trace_id] if isinstance(trace_id, str) and trace_id else None


def load_anchor_entries(path: str | Path) -> list[dict]:
    path = Path(path)
    if not path.exists():
        return []
    entries = []
    for line in path.read_text(encoding="utf-8").split("\n"):
        if line.strip():
            entries.append(parse_record(line))
    return entries


def verify_anchor_log(path: str | Path, key: str | None = None, *,
                      require_key=None) -> AnchorResult:
    """Verify every anchor signature and the log's internal chaining.

    Per-entry dispatch: Ed25519 entries (v3) verify with the public
    key embedded in the entry — no secret needed, but that only
    proves the log agrees with itself: a forger can embed their own
    key. Pass `require_key` (see required_signers) to also insist on
    WHO signed; a valid signature by any other key then fails with
    state "signer_mismatch". HMAC entries
    (v1/v2) need `key`; without it verification stops at the first
    HMAC entry with a "needs the signing key" detail. Failure
    records (kind=anchor_verification_failure) carry no signature
    and are skipped here; count_failure_streak() reads them.
    """
    required = required_signers(require_key)
    entries = load_anchor_entries(path)
    signers: dict[str, None] = {}
    prev_sig = None
    last_good = None
    checked = 0
    for i, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            return AnchorResult(
                False,
                f"anchor log line {i} is not a JSON object "
                f"(the anchor log was altered or corrupted)",
                checked, last_good)
        if entry.get("kind") != "anchor":
            continue
        if entry.get("prev_anchor_signature") != prev_sig:
            return AnchorResult(
                False,
                f"anchor #{i} does not chain to the previous anchor "
                f"(an earlier anchor was edited or deleted)",
                checked, last_good)
        if not isinstance(entry.get("signature"), str):
            return AnchorResult(
                False,
                f"anchor #{i} has no usable signature "
                f"(the anchor record was altered)",
                checked, last_good)
        if entry.get("sig_alg") == "ed25519":
            public_b64 = entry.get("public_key", "")
            try:
                fingerprint = hashlib.sha256(
                    base64.b64decode(public_b64)).hexdigest()[:16]
            except (ValueError, TypeError):
                fingerprint = ""
            if entry.get("key_id") != fingerprint:
                return AnchorResult(
                    False,
                    f"anchor #{i} key_id does not match its public key "
                    f"(the key in the record was substituted)",
                    checked, last_good)
            if not _verify_ed25519(public_b64, entry.get("signature", ""),
                                   _signature_payload(entry)):
                return AnchorResult(
                    False, f"anchor #{i} signature mismatch "
                           f"(anchor record was altered)", checked, last_good)
        else:
            if key is None:
                return AnchorResult(
                    False,
                    f"anchor #{i} is HMAC-signed and needs the signing "
                    f"key to verify (key_id {entry.get('key_id')})",
                    checked, last_good, "needs_key")
            if entry.get("key_id") != key_id(key):
                return AnchorResult(
                    False,
                    f"anchor #{i} was signed under a different key "
                    f"(key_id {entry.get('key_id')})",
                    checked, last_good)
            expected = _sign(key, _signature_payload(entry))
            if not hmac.compare_digest(expected, entry.get("signature", "")):
                return AnchorResult(
                    False, f"anchor #{i} signature mismatch "
                           f"(anchor record was altered)", checked, last_good)
        if not signer_allowed(entry, required):
            return AnchorResult(
                False,
                f"signer mismatch: anchor #{i} was signed by key "
                f"{entry['key_id']}, not by the required key "
                f"{', '.join(sorted(required))} (its signature is valid, "
                f"so this is a different signer, not damage)",
                checked, last_good, "signer_mismatch")
        prev_sig = entry["signature"]
        last_good = entry
        signers[entry["key_id"]] = None
        checked += 1
    if required and not checked:
        return AnchorResult(False, "a signer is required but the log holds "
                                   "no anchor to authenticate")
    return AnchorResult(True, f"{checked} anchor(s) verified", checked,
                        last_good, signers=tuple(signers))


def anchor_store(store_path: str | Path, anchors_path: str | Path,
                 key: str | None = None, *, environment: str = "",
                 alg: str = "hmac", ed25519_key=None,
                 tsa_url: str | None = None,
                 grade_signer_isolation: bool = False,
                 key_path: str | Path | None = None) -> dict:
    """Sign the store's current head and append it to the anchor log.

    alg="hmac" (default) signs with the shared secret `key`, exactly
    as before. alg="ed25519" signs with `ed25519_key` (a private key
    object from generate/load_ed25519_key) and writes a version 3
    entry carrying the public key, verifiable by anyone.

    grade_signer_isolation=True (opt-in; default off so existing
    callers produce byte-identical entries) measures the signing
    environment at anchor time and records it in the entry's
    `signer_isolation` field BEFORE signing, so the signature
    covers the recorded grade. `key_path` names the key file the
    material was loaded from, when there is one. See
    ci/SIGNER_ISOLATION_SPEC.md.

    Refuses to anchor on top of a log that does not itself verify:
    extending a tampered log would launder the tampering.
    """
    if alg == "ed25519" and ed25519_key is None:
        raise ValueError("alg='ed25519' needs an Ed25519 private key")
    if alg == "hmac" and key is None:
        raise ValueError("alg='hmac' needs the signing key")
    if alg not in ("hmac", "ed25519"):
        raise ValueError(f"unknown signing algorithm: {alg}")
    log_result = verify_anchor_log(anchors_path, key)
    if not log_result.ok:
        raise ValueError(f"refusing to anchor: anchor log fails "
                         f"verification ({log_result.detail})")
    trace_ids, count, head = store_head(store_path)
    # Commit a Merkle root over the event hashes inside the signed
    # payload: it is what lets a single event be proven against this
    # anchor later without disclosing the rest of the record.
    from . import merkle as merkle_mod
    event_hashes = [e["hash"] for e in store_mod.load_events(store_path)]
    entry = {
        "kind": "anchor",
        "version": (1 if len(trace_ids) == 1 else 2) if alg == "hmac" else 3,
        "event_count": count,
        "head": head,
        "anchored_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "environment": environment,
        "prev_anchor_signature":
            log_result.last_good_anchor["signature"] if log_result.last_good_anchor else None,
        "key_id": key_id(key) if alg == "hmac" else ed25519_key_id(ed25519_key),
    }
    if event_hashes:
        entry["merkle_root"] = merkle_mod.root(event_hashes)
    if alg == "ed25519":
        entry["sig_alg"] = "ed25519"
        entry["public_key"] = ed25519_public_b64(ed25519_key)
    if len(trace_ids) == 1:
        entry["trace_id"] = trace_ids[0]
    else:
        entry["trace_ids"] = trace_ids
    if grade_signer_isolation:
        from . import signer_isolation as si_mod
        if alg == "ed25519":
            si_class = "ed25519-private-key-file"
            si_source = "file" if key_path else "injected-object"
        else:
            si_class = "hmac-shared-secret"
            if key_path:
                si_source = "file"
            elif os.environ.get(ENV_VAR):
                si_source = "env"
                key_path = None
            else:
                # key_from_env()'s file fallback is the only other
                # way an HMAC key reaches this function.
                from . import config as config_mod
                saved = config_mod.key_path()
                si_source = "file" if saved.exists() else "unknown"
                key_path = saved if saved.exists() else None
        entry["signer_isolation"] = si_mod.build_block(
            si_class, si_source, key_path)
    entry["signature"] = (_sign(key, _signature_payload(entry))
                          if alg == "hmac"
                          else _sign_ed25519(ed25519_key, _signature_payload(entry)))
    if tsa_url:
        # Additive proof, never a blocker: a dead TSA must not cost the
        # operator their anchor. Failure is recorded on the entry,
        # where an assessor can see it, not hidden.
        from . import tsa as tsa_mod
        try:
            entry["tsa"] = tsa_mod.timestamp_signature(
                tsa_mod.signature_bytes(entry), tsa_url)
        except tsa_mod.TSAError as e:
            entry["tsa"] = {"url": tsa_url, "error": str(e)[:200]}
    anchors_path = Path(anchors_path)
    anchors_path.parent.mkdir(parents=True, exist_ok=True)
    with store_mod.store_lock(anchors_path):
        with anchors_path.open("a", encoding="utf-8", newline="") as fh:
            fh.write(json.dumps(entry) + "\n")
    return entry


def append_failure_record(anchors_path: str | Path, detail: str,
                          last_good_anchor: dict | None) -> int:
    """Record an anchor-verification failure in the log and return the
    current streak of consecutive failures (reset by any anchor)."""
    record = {
        "kind": "anchor_verification_failure",
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "detail": detail,
        "last_good_anchor": last_good_anchor,
    }
    anchors_path = Path(anchors_path)
    anchors_path.parent.mkdir(parents=True, exist_ok=True)
    with store_mod.store_lock(anchors_path):
        with anchors_path.open("a", encoding="utf-8", newline="") as fh:
            fh.write(json.dumps(record) + "\n")
    return count_failure_streak(anchors_path)


def count_failure_streak(anchors_path: str | Path) -> int:
    streak = 0
    for entry in load_anchor_entries(anchors_path):
        if entry.get("kind") == "anchor":
            streak = 0
        elif entry.get("kind") == "anchor_verification_failure":
            streak += 1
    return streak


def verify_against_anchors(store_path: str | Path,
                           anchors_path: str | Path,
                           key: str | None = None,
                           *,
                           require_key=None,
                           events: list[dict] | None = None,
                           verified: "store_mod.VerifyResult | None" = None
                           ) -> AnchorResult:
    """Strict verification: chain + signed head vs the anchor log.

    Fails when the chain is broken, the anchor log does not verify,
    or the store's head matches no anchor. A store that extends an
    anchored prefix (same trace, anchored head intact at its recorded
    count, more events after) is reported as not-yet-anchored, never
    as verified. `require_key` authenticates the signer; see
    verify_anchor_log.

    `events` / `verified` are optimisations for callers that have
    JUST run store.verify and load_events themselves (evidence
    gather): a successful `verified` result and its `events` are
    reused instead of re-verifying and re-reading the store. Only
    pass them together, from the same store, in the same breath --
    the reuse is the caller's guarantee, not a re-check.
    """
    result = verified if verified is not None else store_mod.verify(store_path)
    if not result.ok:
        return AnchorResult(
            False, f"chain broken at seq {result.broken_seq}: {result.detail}")
    log_result = verify_anchor_log(anchors_path, key, require_key=require_key)
    if not log_result.ok:
        return AnchorResult(False, f"anchor log: {log_result.detail}",
                            log_result.anchors_checked,
                            log_result.last_good_anchor, log_result.state)
    signers = log_result.signers
    entries = [e for e in load_anchor_entries(anchors_path)
               if e.get("kind") == "anchor" and _anchor_scope(e) is not None]
    if result.count == 0:
        # An empty record is a normal first-run state (integrate with
        # no command yet), not an error -- unless anchors exist, in
        # which case events that were signed for are gone.
        if entries:
            return AnchorResult(
                False,
                "store is empty but the anchor log records "
                f"{entries[-1].get('event_count')} anchored event(s): "
                "the history was deleted or this is the wrong store",
                log_result.anchors_checked, log_result.last_good_anchor)
        return AnchorResult(
            True, "record is empty — no events yet, nothing anchored",
            log_result.anchors_checked, log_result.last_good_anchor)
    trace_ids, count, head = store_head(store_path, events=events)
    if events is None:
        events = store_mod.load_events(store_path)
    # Pass 1: an exact head match anywhere in the log verifies. This
    # must scan the WHOLE log before the extension check below: a
    # store anchored repeatedly (the operational case) has older
    # anchors whose heads are prefixes of the current store, and
    # returning "extends" for the first of those would mask the newer
    # exact-match anchor behind it.
    for entry in entries:
        if _anchor_scope(entry) == trace_ids and \
                entry.get("head") == head and \
                isinstance(entry.get("event_count"), int) and \
                not isinstance(entry.get("event_count"), bool) and \
                entry["event_count"] == count:
            if "merkle_root" in entry:
                from . import merkle as merkle_mod
                hashes = [e["hash"] for e in events[:entry["event_count"]]]
                if merkle_mod.root(hashes) != entry["merkle_root"]:
                    return AnchorResult(
                        False, "anchor merkle root does not match the "
                        "stored event hashes", log_result.anchors_checked, entry)
            return AnchorResult(
                True,
                f"chain intact and head anchored "
                f"({count} events, head {head[:16]}..., "
                f"anchored {entry.get('anchored_at')})",
                log_result.anchors_checked, entry, signers=signers)
    # Pass 2: no exact match -- is the store an unanchored extension
    # of some anchored prefix? Newest first, so the reported
    # extension is measured from the LATEST anchored prefix, not
    # the oldest one that happens to match.
    for entry in reversed(entries):
        anchored_count = entry.get("event_count")
        if isinstance(anchored_count, int) and \
                not isinstance(anchored_count, bool) and \
                count > anchored_count:
            prefix = events[:anchored_count]
            if prefix and prefix[-1]["hash"] == entry.get("head") and \
                    sorted({e["trace_id"] for e in prefix}) == _anchor_scope(entry):
                return AnchorResult(
                    False,
                    f"store extends the anchored head by "
                    f"{count - anchored_count} event(s); the extension "
                    f"is not anchored yet",
                    log_result.anchors_checked, entry, "extension", signers)
    scope_desc = (f"trace {trace_ids[0]}" if len(trace_ids) == 1
                  else f"{len(trace_ids)} traces")
    return AnchorResult(
        False,
        f"no anchor matches this store's head "
        f"({scope_desc}, {count} events, head {head[:16]}...): "
        f"the history was rewritten or never anchored",
        log_result.anchors_checked, log_result.last_good_anchor)
