"""Merkle tree over the event hashes: inclusion proofs and selective
disclosure.

The hash chain proves the record as a whole. A Merkle root committed
inside each signed anchor adds a different capability: proving that
ONE event is in the signed record — and checking that proof — without
handing over the rest of the record. An assessor can verify a single
disputed decision (the event, ~log2(N) sibling hashes, and the signed
anchor) while every other event stays private.

Construction: leaves are the events' hashes in seq order; each parent
is sha256(left_bytes + right_bytes); an odd last node is duplicated
(Bitcoin-style), and the rule is part of the format so any
implementation can reproduce a root byte-for-byte.
"""

from __future__ import annotations

import hashlib


def _parent(a_hex: str, b_hex: str) -> str:
    return hashlib.sha256(bytes.fromhex(a_hex) + bytes.fromhex(b_hex)).hexdigest()


def _levels(hashes: list[str]) -> list[list[str]]:
    if not hashes:
        raise ValueError("cannot build a Merkle tree over zero events")
    levels = [list(hashes)]
    while len(levels[-1]) > 1:
        cur = levels[-1]
        nxt = []
        for i in range(0, len(cur), 2):
            right = cur[i + 1] if i + 1 < len(cur) else cur[i]
            nxt.append(_parent(cur[i], right))
        levels.append(nxt)
    return levels


def root(hashes: list[str]) -> str:
    return _levels(hashes)[-1][0]


def prove(hashes: list[str], index: int) -> dict:
    """Inclusion proof for the leaf at `index` (0-based)."""
    if not 0 <= index < len(hashes):
        raise ValueError(f"leaf index {index} out of range")
    levels = _levels(hashes)
    siblings = []
    idx = index
    for level in levels[:-1]:
        if idx % 2 == 0:
            sib = level[idx + 1] if idx + 1 < len(level) else level[idx]
            siblings.append({"side": "right", "hash": sib})
        else:
            siblings.append({"side": "left", "hash": level[idx - 1]})
        idx //= 2
    return {"leaf_index": index, "leaf_hash": hashes[index],
            "siblings": siblings, "root": levels[-1][0],
            "leaf_count": len(hashes)}


def verify_proof(leaf_hash: str, proof: dict) -> bool:
    """Check an inclusion proof. A proof is untrusted input: any
    malformed shape — a non-dict proof, non-list siblings, a sibling
    that is not a dict, a non-string or non-hex hash — is simply a
    proof that does not verify (False), never an exception."""
    if not isinstance(leaf_hash, str) or not isinstance(proof, dict):
        return False
    siblings = proof.get("siblings", [])
    if not isinstance(siblings, list) or \
            not isinstance(proof.get("root"), str):
        return False
    positioned = "leaf_index" in proof or "leaf_count" in proof
    if positioned:
        index, width = proof.get("leaf_index"), proof.get("leaf_count")
        if not isinstance(index, int) or isinstance(index, bool) or \
                not isinstance(width, int) or isinstance(width, bool) or \
                width < 1 or not 0 <= index < width:
            return False
        if "leaf_hash" in proof and proof["leaf_hash"] != leaf_hash:
            return False
        if len(siblings) != (width - 1).bit_length():
            return False
    node = leaf_hash
    try:
        for step in siblings:
            if not isinstance(step, dict) or \
                    not isinstance(step.get("hash"), str):
                return False
            if positioned:
                side = "right" if index % 2 == 0 else "left"
                if step.get("side") != side or \
                        (index % 2 == 0 and index + 1 == width and
                         step["hash"] != node):
                    return False
            if step.get("side") == "right":
                node = _parent(node, step["hash"])
            elif step.get("side") == "left":
                node = _parent(step["hash"], node)
            else:
                return False
            if positioned:
                index //= 2
                width = (width + 1) // 2
    except ValueError:
        return False
    return node == proof.get("root")
