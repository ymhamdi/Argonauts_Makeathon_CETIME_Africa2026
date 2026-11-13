#!/usr/bin/env python3
"""One-time: create the Hedera topic that receives the proof fingerprints.

    python gateway/scripts/create_topic.py

Uses HEDERA_NETWORK / HEDERA_OPERATOR_ID / HEDERA_OPERATOR_KEY (ECDSA secp256k1) from
infra/.env. The topic's submit key is the operator key, so nobody else can post
fake roots to it. Prints the new topic id; put it in infra/.env as HEDERA_TOPIC_ID.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "gateway"), str(ROOT / "security")]

from argogw.anchor import load_ecdsa_key, make_client  # noqa: E402
from argogw.config import Settings  # noqa: E402


def main() -> int:
    from hiero_sdk_python import ResponseCode, TopicCreateTransaction

    s = Settings.from_env()
    if s.hedera_topic_id:
        print(f"HEDERA_TOPIC_ID is already set ({s.hedera_topic_id}); clear it in infra/.env to create a new one")
        return 1
    client = make_client(s.hedera_network, s.hedera_operator_id, s.hedera_operator_key)
    pub = load_ecdsa_key(s.hedera_operator_key).public_key()
    receipt = (TopicCreateTransaction()
               .set_memo("ARGONAUTS trigeneration proofs (Merkle roots)")
               .set_admin_key(pub)
               .set_submit_key(pub)
               .execute(client))
    if receipt.status != ResponseCode.SUCCESS:
        print(f"topic creation failed: {ResponseCode(receipt.status).name}", file=sys.stderr)
        return 1
    print(f"created topic on {s.hedera_network}: {receipt.topic_id}")
    print(f"add to infra/.env:  HEDERA_TOPIC_ID={receipt.topic_id}")
    print(f"explorer: https://hashscan.io/{s.hedera_network}/topic/{receipt.topic_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
