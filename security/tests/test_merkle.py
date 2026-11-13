import hashlib

import pytest

from argosec.merkle import leaf_hash, merkle_proof, merkle_root, node_hash, verify_proof


def leaves(n):
    return [leaf_hash(f"record-{i}".encode()) for i in range(n)]


def test_known_structure():
    a, b, c = leaves(3)
    assert merkle_root([a]) == a
    assert merkle_root([a, b]) == hashlib.sha256(b"\x01" + a + b).digest()
    # odd node promoted, not duplicated
    assert merkle_root([a, b, c]) == node_hash(node_hash(a, b), c)


def test_leaf_and_node_domain_separated():
    a, b = leaves(2)
    assert leaf_hash(a + b) != node_hash(a, b)


def test_no_duplicate_last_leaf_collision():
    a, b, c = leaves(3)
    assert merkle_root([a, b, c]) != merkle_root([a, b, c, c])


@pytest.mark.parametrize("n", range(1, 12))
def test_every_proof_verifies(n):
    ls = leaves(n)
    root = merkle_root(ls)
    for i in range(n):
        assert verify_proof(ls[i], merkle_proof(ls, i), root)


def test_proof_fails_for_tampered_leaf():
    ls = leaves(5)
    root = merkle_root(ls)
    proof = merkle_proof(ls, 2)
    assert not verify_proof(leaf_hash(b"record-2-tampered"), proof, root)


def test_proof_fails_against_other_root():
    ls = leaves(5)
    assert not verify_proof(ls[1], merkle_proof(ls, 1), merkle_root(leaves(6)))


def test_empty_rejected():
    with pytest.raises(ValueError):
        merkle_root([])
