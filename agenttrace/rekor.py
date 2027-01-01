"""Public transparency-log witness: Sigstore Rekor.

The local witness log (witness.py) only helps if the operator
publishes it and someone keeps the copy. Rekor is a witness the
operator does not control at all: once an anchor is in the public,
append-only log, rewriting history means contradicting it.

An anchor entry already carries everything a `rekord` v0.0.1 entry
needs: the artifact is the canonical bytes of the anchor's signed
payload, and the signature is the anchor's own Ed25519 signature
over exactly those bytes. Submission needs NO private key and works
for any existing v3 anchor. HMAC anchors cannot be submitted —
Rekor needs a public-key signature — and are refused with that
reason.

The response (entry UUID, log index, log ID, integrated time,
inclusion proof) is appended to the witness log as a `rekor`
record in the same hash chain as local witness records, carrying
the anchor digest it publishes. Anyone can later fetch the entry
by UUID and check, with no trust in us: the fetched body binds to
the same anchor payload (Rekor stores the entry in canonical
hashed form — the body's data section carries the payload's
sha256 in place of the content submitted) and the same signature,
and the RFC 6962 inclusion proof folds the leaf hash
sha256(0x00 || body) up to the root hash Rekor returned for that
entry.

The checkpoint (signed tree head) embedded in the entry's
inclusion proof is verified too: it is a C2SP signed note, and
`verify_checkpoint` checks its signature against the log's
published key (fetched from /api/v1/log/publicKey, or pinned by
the caller) and cross-checks its tree size and root hash against
the proof's. The public log's key is ECDSA P-256 — the verifier
dispatches on the key it is given, so Ed25519 logs work too.
See ci/REKOR_CHECKPOINT_SPEC.md.

All HTTP goes through an injectable transport — a callable
(method, url, body) -> (status, response_bytes) — so tests run
against a fake implementing the documented Rekor v1 API shapes;
no test touches the network. See ci/REKOR_WITNESS_SPEC.md.
"""

from __future__ import annotations

import base64
import hashlib
import json
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from . import anchor as anchor_mod
from . import store as store_mod
from . import witness as witness_mod

DEFAULT_URL = "https://rekor.sigstore.dev"

# transport(method, url, body) -> (http_status, response_bytes)
Transport = Callable[[str, str, "bytes | None"], "tuple[int, bytes]"]


class RekorError(Exception):
    pass


def _default_transport(method: str, url: str, body: bytes | None) -> tuple[int, bytes]:
    headers = {"Content-Type": "application/json"} if body is not None else {}
    request = urllib.request.Request(url, data=body, method=method,
                                     headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        # A server rejection is data for the caller (it becomes a
        # RekorError carrying the server's own words), not a crash.
        return e.code, e.read()
    except urllib.error.URLError as e:
        # A connection failure must name the endpoint (mirroring the
        # TSA message shape): a bare "<urlopen error ...>" leaves the
        # operator guessing whether a firewall/proxy is the cause
        # (backlog 54).
        raise RekorError(
            f"Rekor request to {url} failed: {e.reason} — a firewall "
            f"or proxy may be blocking it; the local anchor and "
            f"witness records still hold") from e


def _public_key_pem_b64(public_b64: str) -> str:
    """Base64 of the PEM SubjectPublicKeyInfo for a raw Ed25519
    public key (the anchor entry stores the key as base64 raw
    32 bytes; Rekor's rekord format wants the PEM form)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PublicKey)
    raw = base64.b64decode(public_b64)
    public = Ed25519PublicKey.from_public_bytes(raw)
    pem = public.public_bytes(serialization.Encoding.PEM,
                              serialization.PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(pem).decode()


def proposed_entry(anchor_entry: dict) -> dict:
    """Build the rekord v0.0.1 entry that publishes an anchor.

    The artifact is the canonical bytes of the anchor's signed
    payload (anchor._signature_payload — the entry minus its
    signature), and the signature is the anchor's own Ed25519
    signature over exactly those bytes, so submission needs no
    private key. Raises ValueError for non-Ed25519 anchors: an
    HMAC signature cannot be submitted to Rekor, which needs a
    public-key signature anyone can check.
    """
    if anchor_entry.get("sig_alg") != "ed25519":
        raise ValueError(
            "this anchor is HMAC-signed and cannot be submitted to "
            "Rekor: Rekor needs a public-key (Ed25519) signature — "
            "re-anchor with alg='ed25519' and publish that anchor")
    payload_bytes = store_mod.canonical(
        anchor_mod._signature_payload(anchor_entry)).encode()
    return {
        "kind": "rekord",
        "apiVersion": "0.0.1",
        "spec": {
            "data": {"content": base64.b64encode(payload_bytes).decode()},
            "signature": {
                "content": anchor_entry["signature"],
                "format": "x509",
                "publicKey": {
                    "content": _public_key_pem_b64(anchor_entry["public_key"]),
                },
            },
        },
    }


def publish_anchor(anchors_path: str | Path, witness_path: str | Path,
                   key: str | None = None, *,
                   base_url: str = DEFAULT_URL,
                   transport: Transport | None = None) -> dict:
    """Publish the anchor log's latest anchor to Rekor and append
    the resulting `rekor` record to the witness log.

    The anchor log must verify first (per-entry algorithms; HMAC
    entries need `key`) — publishing a tampered log would launder
    the tampering into a public log. Idempotent per anchor:
    publishing an anchor that already has a rekor record raises
    instead of duplicating it. A non-201 response raises RekorError
    carrying the server's response text.
    """
    result = anchor_mod.verify_anchor_log(anchors_path, key)
    if not result.ok:
        raise ValueError(f"refusing to publish: anchor log fails "
                         f"verification ({result.detail})")
    if result.last_good_anchor is None:
        raise ValueError("anchor log holds no anchors to publish")
    entry = result.last_good_anchor
    digest = witness_mod.anchor_digest(entry)
    existing = witness_mod.load_witness_entries(witness_path)
    if any(r.get("kind") == "rekor" and r.get("anchor_digest") == digest
           for r in existing):
        raise ValueError("latest anchor is already published to Rekor")
    proposed = proposed_entry(entry)
    send = transport or _default_transport
    url = f"{base_url.rstrip('/')}/api/v1/log/entries"
    status, resp_body = send("POST", url, json.dumps(proposed).encode())
    if status != 201:
        excerpt = resp_body.decode("utf-8", errors="replace")[:300]
        raise RekorError(f"Rekor refused the entry (HTTP {status}): {excerpt}")
    try:
        returned = json.loads(resp_body)
        uuid, fetched = next(iter(returned.items()))
    except (ValueError, StopIteration, AttributeError) as exc:
        raise RekorError(
            f"Rekor returned an unparseable response: "
            f"{resp_body[:200]!r}") from exc
    record = {
        "kind": "rekor",
        "witnessed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "anchor_digest": digest,
        "head": entry["head"],
        "event_count": entry["event_count"],
        "key_id": entry["key_id"],
        "rekor_uuid": uuid,
        "log_index": fetched.get("logIndex"),
        "log_id": fetched.get("logID"),
        "integrated_time": fetched.get("integratedTime"),
        "inclusion_proof": fetched.get("verification", {}).get(
            "inclusionProof", {}),
        "prev_witness_hash": existing[-1]["witness_hash"] if existing else None,
    }
    record["witness_hash"] = witness_mod._witness_hash(record)
    witness_path = Path(witness_path)
    witness_path.parent.mkdir(parents=True, exist_ok=True)
    with witness_path.open("a", encoding="utf-8", newline="") as fh:
        fh.write(json.dumps(record) + "\n")
    return record


def fetch_entry(uuid: str, *, base_url: str = DEFAULT_URL,
                transport: Transport | None = None) -> dict:
    """Fetch one log entry by UUID; returns the entry dict from the
    {uuid: entry} map Rekor answers with."""
    send = transport or _default_transport
    url = f"{base_url.rstrip('/')}/api/v1/log/entries/{uuid}"
    status, resp_body = send("GET", url, None)
    if status != 200:
        excerpt = resp_body.decode("utf-8", errors="replace")[:300]
        raise RekorError(
            f"Rekor lookup for entry {uuid} failed (HTTP {status}): {excerpt}")
    returned = json.loads(resp_body)
    if uuid in returned:
        return returned[uuid]
    return next(iter(returned.values()))


def verify_inclusion_proof(leaf_hash: bytes, log_index: int,
                           tree_size: int, hashes: list[str],
                           root_hash: str) -> bool:
    """RFC 6962 section 2.1.1 audit-path verification, stdlib only.

    `leaf_hash` is the leaf's hash bytes (for a Rekor entry,
    sha256(0x00 || body)); `hashes` are the audit path's sibling
    hashes as hex strings, bottom-up; `root_hash` is the tree
    root as hex. Internal nodes are sha256(0x01 || left || right).

    The walk is level by level: a node whose index is odd takes
    its sibling on the left; an even node with a right neighbour
    takes it on the right; an even last node on a level has no
    sibling at that level (the RFC 6962 split carries it up
    unchanged) and consumes no path hash. The proof is valid only
    if every path hash is consumed exactly once and the walk ends
    at the root.
    """
    if tree_size < 1 or not 0 <= log_index < tree_size:
        return False
    try:
        expected_root = bytes.fromhex(root_hash)
        path = [bytes.fromhex(h) for h in hashes]
    except ValueError:
        return False
    node = leaf_hash
    idx = log_index
    level_nodes = tree_size
    used = 0
    while level_nodes > 1:
        if idx % 2 == 1 or idx + 1 < level_nodes:
            if used >= len(path):
                return False
            sibling = path[used]
            used += 1
            if idx % 2 == 1:
                node = hashlib.sha256(b"\x01" + sibling + node).digest()
            else:
                node = hashlib.sha256(b"\x01" + node + sibling).digest()
        idx //= 2
        level_nodes = (level_nodes + 1) // 2
    return used == len(path) and node == expected_root


def fetch_log_info(*, base_url: str = DEFAULT_URL,
                   transport: Transport | None = None) -> dict:
    """Fetch the log's current state (GET /api/v1/log): tree
    size, root hash and the signed tree head (`signedTreeHead`,
    a checkpoint in the same signed-note format as the one in an
    entry's inclusion proof), plus any inactive shards."""
    send = transport or _default_transport
    url = f"{base_url.rstrip('/')}/api/v1/log"
    status, resp_body = send("GET", url, None)
    if status != 200:
        excerpt = resp_body.decode("utf-8", errors="replace")[:300]
        raise RekorError(
            f"Rekor log info lookup failed (HTTP {status}): {excerpt}")
    return json.loads(resp_body)


def fetch_log_public_key(*, base_url: str = DEFAULT_URL,
                         transport: Transport | None = None) -> str:
    """Fetch the log's public key (GET /api/v1/log/publicKey) as
    PEM text. On the public log this is an ECDSA P-256 key whose
    sha256(SPKI DER) is the log ID."""
    send = transport or _default_transport
    url = f"{base_url.rstrip('/')}/api/v1/log/publicKey"
    status, resp_body = send("GET", url, None)
    if status != 200:
        excerpt = resp_body.decode("utf-8", errors="replace")[:300]
        raise RekorError(
            f"Rekor public key lookup failed (HTTP {status}): {excerpt}")
    return resp_body.decode("utf-8", errors="replace").strip()


# ------------------------------------------------------------------
# Checkpoint (signed tree head) verification — C2SP signed notes.
#
# A checkpoint is a signed note: a body (origin line, tree size,
# base64 root hash, then any extension lines), a blank line, and
# signature lines "— <name> <base64>". Each signature blob is a
# 4-byte key hint — the first 4 bytes of sha256 of the signer's
# SPKI DER (for Rekor, the first 4 bytes of the log ID) — followed
# by the signature over the body bytes (the body text including
# its final newline): raw 64 bytes for Ed25519, DER-encoded for
# ECDSA. See ci/REKOR_CHECKPOINT_SPEC.md; every shape above was
# read off the live public log, whose key is ECDSA P-256.

def _load_log_key(public_key):
    """Load a log public key from PEM text/bytes, SPKI DER bytes,
    or a raw 32-byte Ed25519 key. Returns (key, key_hint) where
    the hint is the first 4 bytes of sha256(SPKI DER). Lazy,
    defensive `cryptography` import mirroring anchor._ed25519():
    the signing extra stays optional for everything else."""
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PublicKey)
    except ImportError as exc:
        raise ValueError(
            "checkpoint verification needs the 'cryptography' "
            "package — install it with: "
            "pip install cryptography") from exc
    if isinstance(public_key, str):
        data = public_key.encode()
    else:
        data = bytes(public_key)
    key = None
    if b"-----BEGIN" in data:
        key = serialization.load_pem_public_key(data)
    else:
        try:
            key = serialization.load_der_public_key(data)
        except ValueError:
            if len(data) == 32:
                key = Ed25519PublicKey.from_public_bytes(data)
            else:
                raise ValueError(
                    "public key is neither PEM, SPKI DER, nor a raw "
                    "32-byte Ed25519 key")
    spki = key.public_bytes(serialization.Encoding.DER,
                            serialization.PublicFormat.SubjectPublicKeyInfo)
    return key, hashlib.sha256(spki).digest()[:4]


def parse_checkpoint(checkpoint_text: str) -> dict:
    """Parse a C2SP signed-note checkpoint. Returns a dict with
    `origin`, `tree_size` (int), `root_hash` (hex), `extensions`
    (body lines after the root hash), `timestamp` (int from a
    `Timestamp:` extension line, else None — Rekor's checkpoint
    carries none), `body` (the exact signed text, including its
    final newline) and `signatures` ([{name, hint, signature}]
    with hint/signature as bytes). Raises ValueError naming the
    malformation."""
    if not isinstance(checkpoint_text, str):
        raise ValueError("checkpoint is not text")
    head, sep, tail = checkpoint_text.partition("\n\n")
    if not sep:
        raise ValueError(
            "checkpoint has no signature block (no blank line "
            "separating the note body from its signature lines)")
    lines = head.split("\n")
    if len(lines) < 3:
        raise ValueError(
            "checkpoint body has fewer than the origin, tree-size "
            "and root-hash lines")
    try:
        tree_size = int(lines[1])
    except ValueError:
        raise ValueError(
            f"checkpoint tree size line is not a number: "
            f"{lines[1]!r}") from None
    try:
        root_hash = base64.b64decode(lines[2], validate=True).hex()
    except ValueError:
        raise ValueError(
            f"checkpoint root hash line is not base64: "
            f"{lines[2]!r}") from None
    timestamp = None
    for line in lines[3:]:
        if line.lower().startswith("timestamp:"):
            try:
                timestamp = int(line.split(":", 1)[1].strip())
            except ValueError:
                timestamp = None
    signatures = []
    for raw in tail.splitlines():
        line = raw.strip()
        if not line:
            continue
        if not line.startswith("— "):
            raise ValueError(
                f"unparseable checkpoint signature line: {line[:40]!r}")
        name, _, blob_b64 = line[2:].rpartition(" ")
        if not blob_b64:
            raise ValueError(
                f"checkpoint signature line carries no signature: "
                f"{line[:40]!r}")
        try:
            blob = base64.b64decode(blob_b64, validate=True)
        except ValueError:
            raise ValueError(
                f"checkpoint signature is not base64: "
                f"{blob_b64[:40]!r}") from None
        if len(blob) < 5:
            raise ValueError(
                "checkpoint signature blob is too short for a "
                "4-byte key hint plus a signature")
        signatures.append({"name": name, "hint": blob[:4],
                           "signature": blob[4:]})
    if not signatures:
        raise ValueError("checkpoint carries no signature lines")
    return {
        "origin": lines[0],
        "tree_size": tree_size,
        "root_hash": root_hash,
        "extensions": lines[3:],
        "timestamp": timestamp,
        "body": head + "\n",
        "signatures": signatures,
    }


def verify_checkpoint(checkpoint_text: str,
                      public_key) -> tuple[bool, str]:
    """Verify a checkpoint's signed note against a log public key
    (PEM text/bytes, SPKI DER bytes, or a raw Ed25519 key).

    Selects the signature whose key hint matches the given key
    and verifies it over the note body: Ed25519 raw, ECDSA with
    SHA-256 for EC keys (the public Rekor log's key is P-256).
    Returns (ok, plain-language detail)."""
    try:
        parsed = parse_checkpoint(checkpoint_text)
    except ValueError as e:
        return False, str(e)
    try:
        key, hint = _load_log_key(public_key)
    except ValueError as e:
        return False, str(e)
    match = [s for s in parsed["signatures"] if s["hint"] == hint]
    if not match:
        carried = ", ".join(s["hint"].hex()
                            for s in parsed["signatures"])
        return False, (f"no signature in the checkpoint is for this "
                       f"log key (key hint {hint.hex()}; the "
                       f"checkpoint carries hint(s) {carried})")
    signature = match[0]["signature"]
    body = parsed["body"].encode()
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PublicKey)
    from cryptography.hazmat.primitives.asymmetric.ec import (
        EllipticCurvePublicKey)
    try:
        if isinstance(key, Ed25519PublicKey):
            if len(signature) != 64:
                return False, (f"checkpoint Ed25519 signature is "
                               f"{len(signature)} bytes, not 64")
            key.verify(signature, body)
        elif isinstance(key, EllipticCurvePublicKey):
            key.verify(signature, body, ec.ECDSA(hashes.SHA256()))
        else:
            return False, (f"unsupported log key type "
                           f"{type(key).__name__}: checkpoint "
                           f"verification covers Ed25519 and EC keys")
    except InvalidSignature:
        return False, ("checkpoint signature does not verify "
                       "against the log key (the checkpoint body or "
                       "signature was altered, or the key is not "
                       "the log's)")
    return True, (f"checkpoint signature verified for "
                  f"{parsed['origin']}: tree size "
                  f"{parsed['tree_size']}, root hash "
                  f"{parsed['root_hash']}")


def _checkpoint_status(fetched: dict, *, base_url: str,
                       transport: Transport | None,
                       public_key) -> "tuple[bool | None, str, dict]":
    """Checkpoint verdict for one fetched entry. Returns
    (status, detail, fields): status True/False when the check
    actually ran (a parseable checkpoint and an obtainable key),
    None when it could not run at all — no checkpoint, an
    unparseable one, or no key — with the reason in the detail.
    `fields` carries the structured checkpoint values for the
    detailed result dicts."""
    fields = {"checkpoint_tree_size": None,
              "checkpoint_timestamp": None,
              "checkpoint_root_hash": None,
              "proof_tree_size": None,
              "proof_root_hash": None}
    proof = fetched.get("verification", {}).get("inclusionProof") or {}
    fields["proof_tree_size"] = proof.get("treeSize")
    fields["proof_root_hash"] = proof.get("rootHash")
    checkpoint = proof.get("checkpoint")
    if not checkpoint:
        return None, ("the entry carries no checkpoint in its "
                      "inclusion proof — checkpoint not checked"), fields
    try:
        parsed = parse_checkpoint(checkpoint)
    except ValueError:
        return None, ("the entry's checkpoint does not parse as a "
                      "signed note — checkpoint not checked"), fields
    fields["checkpoint_tree_size"] = parsed["tree_size"]
    fields["checkpoint_timestamp"] = parsed["timestamp"]
    fields["checkpoint_root_hash"] = parsed["root_hash"]
    if public_key is None:
        try:
            public_key = fetch_log_public_key(base_url=base_url,
                                              transport=transport)
        except RekorError as e:
            return None, (f"log public key unavailable ({e}) — "
                          f"checkpoint not checked"), fields
    ok, detail = verify_checkpoint(checkpoint, public_key)
    if not ok:
        return False, detail, fields
    if parsed["tree_size"] != proof.get("treeSize") or \
            parsed["root_hash"] != proof.get("rootHash"):
        return False, (f"checkpoint tree size/root hash "
                       f"({parsed['tree_size']}/"
                       f"{parsed['root_hash']}) do not match the "
                       f"inclusion proof's ({proof.get('treeSize')}/"
                       f"{proof.get('rootHash')}) — the checkpoint "
                       f"is not the tree head this proof belongs "
                       f"to"), fields
    return True, detail, fields


def verify_checkpoint_for_record(record: dict, *,
                                 base_url: str = DEFAULT_URL,
                                 transport: Transport | None = None,
                                 public_key=None) -> dict:
    """Verify the checkpoint embedded in one rekor record's
    entry, fetched live, against the log's public key (the
    `public_key` argument — PEM text/bytes, SPKI DER, or raw
    Ed25519 — or fetched live from the log). Returns a structured
    dict: `checkpoint_ok`, `checkpoint_detail`,
    `checkpoint_tree_size`, `checkpoint_timestamp`,
    `checkpoint_root_hash`, `proof_tree_size`, `proof_root_hash`.
    Strict: anything short of a verified, proof-matching
    checkpoint is `checkpoint_ok` False with the reason named."""
    result = {"checkpoint_ok": False, "checkpoint_detail": "",
              "checkpoint_tree_size": None,
              "checkpoint_timestamp": None,
              "checkpoint_root_hash": None,
              "proof_tree_size": None, "proof_root_hash": None}
    uuid = record.get("rekor_uuid", "")
    try:
        fetched = fetch_entry(uuid, base_url=base_url,
                              transport=transport)
    except RekorError as e:
        result["checkpoint_detail"] = str(e)
        return result
    status, detail, fields = _checkpoint_status(
        fetched, base_url=base_url, transport=transport,
        public_key=public_key)
    result.update(fields)
    result["checkpoint_ok"] = status is True
    result["checkpoint_detail"] = detail
    return result


def _verify_record_core(record: dict, anchors_path: str | Path, *,
                        base_url: str, transport: Transport | None,
                        public_key, strict_checkpoint: bool) -> dict:
    """The full record check as structured data. `verify_rekor_
    record` (lenient) and `verify_rekor_record_detailed` (strict)
    are the two faces of this; they differ only in how an
    un-runnable checkpoint check counts (see the wrappers)."""
    result = {"ok": False, "detail": "", "body_ok": False,
              "inclusion_ok": False, "checkpoint_ok": False,
              "checkpoint_detail": "",
              "checkpoint_tree_size": None,
              "checkpoint_timestamp": None,
              "checkpoint_root_hash": None,
              "proof_tree_size": None, "proof_root_hash": None}

    def fail(detail: str) -> dict:
        result["detail"] = detail
        return result

    uuid = record.get("rekor_uuid", "")
    try:
        fetched = fetch_entry(uuid, base_url=base_url,
                              transport=transport)
    except RekorError as e:
        return fail(str(e))
    if fetched.get("logIndex") != record.get("log_index"):
        return fail(f"log index mismatch: record says "
                    f"{record.get('log_index')}, Rekor entry {uuid} "
                    f"says {fetched.get('logIndex')}")
    anchor_entry = None
    for entry in anchor_mod.load_anchor_entries(anchors_path):
        if entry.get("kind") == "anchor" and \
                witness_mod.anchor_digest(entry) == record.get("anchor_digest"):
            anchor_entry = entry
            break
    if anchor_entry is None:
        return fail(f"no anchor in the log hashes to the record's "
                    f"anchor_digest {record.get('anchor_digest')} "
                    f"(the anchor log was rewritten or this record "
                    f"belongs to another log)")
    try:
        proposed = proposed_entry(anchor_entry)
    except ValueError as e:
        return fail(str(e))
    body_b64 = fetched.get("body")
    if not body_b64:
        return fail(f"Rekor entry {uuid} carries no body to check")
    try:
        body_bytes = base64.b64decode(body_b64)
        integrated = json.loads(body_bytes)
    except ValueError:
        return fail(f"Rekor entry {uuid} body does not decode as JSON")
    spec = integrated.get("spec", {})
    # Rekor stores the entry in canonical hashed form: the body's
    # data section carries the artifact's sha256 INSTEAD of the
    # content we submitted (observed on the live public log,
    # 2026-12-15). Either form proves the same binding — the content
    # verbatim, or its digest — so accept exactly one of them.
    data = spec.get("data", {})
    proposed_content = proposed["spec"]["data"]["content"]
    if "content" in data:
        if data["content"] != proposed_content:
            return fail("Rekor entry body payload does not match "
                        "the anchor's signed payload (the published "
                        "entry is for different data)")
    elif "hash" in data:
        digest = hashlib.sha256(
            base64.b64decode(proposed_content)).hexdigest()
        if data["hash"].get("algorithm") != "sha256" or \
                data["hash"].get("value") != digest:
            return fail("Rekor entry body hash does not match the "
                        "anchor's signed payload (the published "
                        "entry is for different data)")
    else:
        return fail("Rekor entry body carries neither the payload "
                    "content nor its hash — nothing to check the "
                    "anchor against")
    if spec.get("signature", {}).get("content") != \
            proposed["spec"]["signature"]["content"]:
        return fail("Rekor entry body signature does not match the "
                    "anchor's signature")
    result["body_ok"] = True
    proof = fetched.get("verification", {}).get("inclusionProof")
    if not proof:
        return fail(f"Rekor entry {uuid} carries no inclusion proof")
    leaf_hash = hashlib.sha256(b"\x00" + body_bytes).digest()
    if not verify_inclusion_proof(leaf_hash, proof.get("logIndex"),
                                   proof.get("treeSize"),
                                   proof.get("hashes", []),
                                   proof.get("rootHash", "")):
        return fail("inclusion proof does not fold the entry's leaf "
                    "hash up to the returned root hash")
    result["inclusion_ok"] = True
    cp_status, cp_detail, cp_fields = _checkpoint_status(
        fetched, base_url=base_url, transport=transport,
        public_key=public_key)
    result.update(cp_fields)
    result["checkpoint_ok"] = cp_status is True
    result["checkpoint_detail"] = cp_detail
    base_detail = (f"Rekor entry {uuid} verified: body matches the "
                   f"anchor and its inclusion proof checks out "
                   f"(log index {fetched.get('logIndex')}, tree size "
                   f"{proof.get('treeSize')})")
    if cp_status is False:
        return fail(f"checkpoint verification failed for Rekor "
                    f"entry {uuid}: {cp_detail}")
    if cp_status is None and strict_checkpoint:
        return fail(f"Rekor entry {uuid}: body and inclusion proof "
                    f"check out, but the checkpoint could not be "
                    f"verified: {cp_detail}")
    result["ok"] = True
    result["detail"] = f"{base_detail}; {cp_detail}"
    return result


def verify_rekor_record(record: dict, anchors_path: str | Path, *,
                        base_url: str = DEFAULT_URL,
                        transport: Transport | None = None,
                        public_key=None) -> tuple[bool, str]:
    """Verify one `rekor` witness record against the live log.

    Fetches the entry by the record's UUID and checks, in order:
    the fetched log index matches the record; the anchor entry the
    record names (by anchor_digest) exists in the anchor log; the
    fetched entry's body decodes to a rekord carrying exactly that
    anchor's payload and signature; the inclusion proof Rekor
    returned folds the leaf hash sha256(0x00 || body) up to the
    returned root hash; and the checkpoint embedded in the proof
    is signed by the log's key (the `public_key` argument, or the
    key fetched live from the log). A checkpoint that parses and
    carries a signature for the log key but fails verification —
    or disagrees with the proof's tree size/root hash — fails the
    record. A checkpoint that cannot be checked at all (absent,
    unparseable, key unfetchable — e.g. a test fake) is noted in
    the detail instead of failing, preserving this function's
    original contract; `verify_rekor_record_detailed` is the
    strict form. Returns (ok, plain-language detail naming what
    failed).
    """
    result = _verify_record_core(
        record, anchors_path, base_url=base_url, transport=transport,
        public_key=public_key, strict_checkpoint=False)
    return result["ok"], result["detail"]


def verify_rekor_record_detailed(record: dict,
                                 anchors_path: str | Path, *,
                                 base_url: str = DEFAULT_URL,
                                 transport: Transport | None = None,
                                 public_key=None) -> dict:
    """The full record check as structured data: `ok`, `detail`,
    `body_ok`, `inclusion_ok`, `checkpoint_ok`,
    `checkpoint_detail`, `checkpoint_tree_size`,
    `checkpoint_timestamp`, `checkpoint_root_hash`,
    `proof_tree_size`, `proof_root_hash`. Strict: a checkpoint
    that is missing, unparseable, unkeyed, or wrongly signed
    makes `ok` False even when body and inclusion pass."""
    return _verify_record_core(
        record, anchors_path, base_url=base_url, transport=transport,
        public_key=public_key, strict_checkpoint=True)
