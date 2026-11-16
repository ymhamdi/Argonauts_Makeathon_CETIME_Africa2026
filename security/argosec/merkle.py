"""SHA-256 Merkle tree with domain separation.

leaf = H(0x00 || data), node = H(0x01 || left || right).
An odd node at the end of a level is promoted unchanged (never duplicated), so
two different leaf lists can never produce the same root by duplication.
"""
from __future__ import annotations

import hashlib
from typing import Sequence

LEAF_PREFIX = b"\x00"
NODE_PREFIX = b"\x01"


def leaf_hash(data: bytes) -> bytes:
    return hashlib.sha256(LEAF_PREFIX + data).digest()


def node_hash(left: bytes, right: bytes) -> bytes:
    return hashlib.sha256(NODE_PREFIX + left + right).digest()


def _next_level(level: Sequence[bytes]) -> list[bytes]:
    nxt = [node_hash(level[i], level[i + 1]) for i in range(0, len(level) - 1, 2)]
    if len(level) % 2:
        nxt.append(level[-1])
    return nxt


def merkle_root(leaves: Sequence[bytes]) -> bytes:
    """Root over already-hashed leaves (use leaf_hash first)."""
    if not leaves:
        raise ValueError("cannot build a Merkle tree with no leaves")
    level = list(leaves)
    while len(level) > 1:
        level = _next_level(level)
    return level[0]


def merkle_proof(leaves: Sequence[bytes], index: int) -> list[tuple[str, str]]:
    """Inclusion proof for leaves[index]: list of (side, sibling_hex), side in {'L','R'}."""
    if not 0 <= index < len(leaves):
        raise IndexError(index)
    proof: list[tuple[str, str]] = []
    level, i = list(leaves), index
    while len(level) > 1:
        if i % 2 == 1:
            proof.append(("L", level[i - 1].hex()))
        elif i + 1 < len(level):
            proof.append(("R", level[i + 1].hex()))
        # else: promoted, no sibling at this level
        level, i = _next_level(level), i // 2
    return proof


def verify_proof(leaf: bytes, proof: Sequence[tuple[str, str]], root: bytes) -> bool:
    h = leaf
    for side, sib_hex in proof:
        sib = bytes.fromhex(sib_hex)
        if side == "L":
            h = node_hash(sib, h)
        elif side == "R":
            h = node_hash(h, sib)
        else:
            return False
    return h == root
