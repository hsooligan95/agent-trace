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

Honest limit: checkpoint (signed tree head) signature verification
against Rekor's published log key is NOT implemented; verification
here covers the inclusion proof against the root hash Rekor
returns for that entry. The gap is declared, not hidden.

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
    with witness_path.open("a", encoding="utf-8") as fh:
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


def verify_rekor_record(record: dict, anchors_path: str | Path, *,
                        base_url: str = DEFAULT_URL,
                        transport: Transport | None = None) -> tuple[bool, str]:
    """Verify one `rekor` witness record against the live log.

    Fetches the entry by the record's UUID and checks, in order:
    the fetched log index matches the record; the anchor entry the
    record names (by anchor_digest) exists in the anchor log; the
    fetched entry's body decodes to a rekord carrying exactly that
    anchor's payload and signature; and the inclusion proof Rekor
    returned folds the leaf hash sha256(0x00 || body) up to the
    returned root hash. Returns (ok, plain-language detail naming
    what failed).
    """
    uuid = record.get("rekor_uuid", "")
    try:
        fetched = fetch_entry(uuid, base_url=base_url, transport=transport)
    except RekorError as e:
        return False, str(e)
    if fetched.get("logIndex") != record.get("log_index"):
        return False, (f"log index mismatch: record says "
                       f"{record.get('log_index')}, Rekor entry {uuid} "
                       f"says {fetched.get('logIndex')}")
    anchor_entry = None
    for entry in anchor_mod.load_anchor_entries(anchors_path):
        if entry.get("kind") == "anchor" and \
                witness_mod.anchor_digest(entry) == record.get("anchor_digest"):
            anchor_entry = entry
            break
    if anchor_entry is None:
        return False, (f"no anchor in the log hashes to the record's "
                       f"anchor_digest {record.get('anchor_digest')} "
                       f"(the anchor log was rewritten or this record "
                       f"belongs to another log)")
    try:
        proposed = proposed_entry(anchor_entry)
    except ValueError as e:
        return False, str(e)
    body_b64 = fetched.get("body")
    if not body_b64:
        return False, f"Rekor entry {uuid} carries no body to check"
    try:
        body_bytes = base64.b64decode(body_b64)
        integrated = json.loads(body_bytes)
    except ValueError:
        return False, f"Rekor entry {uuid} body does not decode as JSON"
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
            return False, ("Rekor entry body payload does not match "
                           "the anchor's signed payload (the published "
                           "entry is for different data)")
    elif "hash" in data:
        digest = hashlib.sha256(
            base64.b64decode(proposed_content)).hexdigest()
        if data["hash"].get("algorithm") != "sha256" or \
                data["hash"].get("value") != digest:
            return False, ("Rekor entry body hash does not match the "
                           "anchor's signed payload (the published "
                           "entry is for different data)")
    else:
        return False, ("Rekor entry body carries neither the payload "
                       "content nor its hash — nothing to check the "
                       "anchor against")
    if spec.get("signature", {}).get("content") != \
            proposed["spec"]["signature"]["content"]:
        return False, ("Rekor entry body signature does not match the "
                       "anchor's signature")
    proof = fetched.get("verification", {}).get("inclusionProof")
    if not proof:
        return False, f"Rekor entry {uuid} carries no inclusion proof"
    leaf_hash = hashlib.sha256(b"\x00" + body_bytes).digest()
    if not verify_inclusion_proof(leaf_hash, proof.get("logIndex"),
                                   proof.get("treeSize"),
                                   proof.get("hashes", []),
                                   proof.get("rootHash", "")):
        return False, ("inclusion proof does not fold the entry's leaf "
                       "hash up to the returned root hash")
    return True, (f"Rekor entry {uuid} verified: body matches the "
                  f"anchor and its inclusion proof checks out "
                  f"(log index {fetched.get('logIndex')}, tree size "
                  f"{proof.get('treeSize')})")
