"""The witness log — anchor digests, built to be published.

The anchor log lives wherever the operator keeps it; a determined
operator could rewrite it and re-sign the history (with the Ed25519
private key, or the HMAC secret). The witness log is the counter:
each record carries the sha256 digest of one anchor entry, in its
own hash-chained JSONL, and it is meant to be PUBLISHED — committed
to a public repository, posted on a web page — anywhere the operator
cannot quietly rewrite history. If the private anchor log is later
altered, its entries no longer hash to the witnessed digests.

See ci/ASYMMETRIC_ANCHOR_SPEC.md.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from . import anchor as anchor_mod
from . import store as store_mod
from .schema import parse_record


def anchor_digest(entry: dict) -> str:
    return hashlib.sha256(store_mod.canonical(entry).encode()).hexdigest()


def load_witness_entries(path: str | Path) -> list[dict]:
    path = Path(path)
    if not path.exists():
        return []
    return [parse_record(line) for line in
            path.read_text(encoding="utf-8").split("\n") if line.strip()]


def _witness_hash(record: dict) -> str:
    payload = {k: v for k, v in record.items() if k != "witness_hash"}
    return hashlib.sha256(store_mod.canonical(payload).encode()).hexdigest()


def witness_latest(anchors_path: str | Path, witness_path: str | Path,
                   key: str | None = None) -> dict:
    """Append a witness record for the anchor log's latest anchor.

    The anchor log must verify first (per-entry algorithms; HMAC
    entries need `key`). Idempotent per anchor: witnessing the same
    anchor twice raises instead of duplicating the record.
    """
    result = anchor_mod.verify_anchor_log(anchors_path, key)
    if not result.ok:
        raise ValueError(f"refusing to witness: anchor log fails "
                         f"verification ({result.detail})")
    if result.last_good_anchor is None:
        raise ValueError("anchor log holds no anchors to witness")
    entry = result.last_good_anchor
    digest = anchor_digest(entry)
    existing = load_witness_entries(witness_path)
    if any(r.get("anchor_digest") == digest for r in existing):
        raise ValueError("latest anchor is already witnessed")
    record = {
        "kind": "witness",
        "witnessed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "anchor_digest": digest,
        "head": entry["head"],
        "event_count": entry["event_count"],
        "key_id": entry["key_id"],
        "sig_alg": entry.get("sig_alg", "hmac"),
        "prev_witness_hash": existing[-1]["witness_hash"] if existing else None,
    }
    record["witness_hash"] = _witness_hash(record)
    witness_path = Path(witness_path)
    witness_path.parent.mkdir(parents=True, exist_ok=True)
    with witness_path.open("a", encoding="utf-8", newline="") as fh:
        fh.write(json.dumps(record) + "\n")
    return record


def verify_witness(anchors_path: str | Path, witness_path: str | Path,
                   key: str | None = None, *,
                   require_key=None) -> tuple[bool, str]:
    """Cross-check: witness chain intact, anchor log verifies (by the
    required signer, when one is given), and every witnessed digest
    still matches a real anchor entry."""
    records = load_witness_entries(witness_path)
    if not records:
        return False, "witness log is empty"
    prev = None
    for i, record in enumerate(records, start=1):
        if record.get("prev_witness_hash") != prev:
            return False, f"witness #{i} does not chain to the previous record"
        if _witness_hash(record) != record.get("witness_hash"):
            return False, f"witness #{i} hash mismatch (record was altered)"
        prev = record["witness_hash"]
    result = anchor_mod.verify_anchor_log(anchors_path, key,
                                          require_key=require_key)
    if not result.ok:
        return False, f"anchor log: {result.detail}"
    digests = {anchor_digest(e): e for e in
               anchor_mod.load_anchor_entries(anchors_path)
               if e.get("kind") == "anchor"}
    for i, record in enumerate(records, start=1):
        if record["anchor_digest"] not in digests:
            return False, (f"witness #{i} names an anchor that is not in "
                           f"the log (the log was rewritten)")
        # The digest already binds the anchor; these fields are only a
        # readable copy, so a copy that disagrees is a false statement.
        entry = digests[record["anchor_digest"]]
        for name in ("head", "event_count", "key_id", "sig_alg"):
            actual = entry.get(name, "hmac" if name == "sig_alg" else None)
            if name in record and (type(record[name]) is not type(actual)
                                   or record[name] != actual):
                return False, (f"witness #{i} {name} does not match the "
                               f"anchor it names")
    return True, f"{len(records)} witnessed anchor(s) match the log"
