"""Hedera Consensus Service anchoring (fingerprints only)."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Protocol

log = logging.getLogger("argogw.anchor")
MAX_MESSAGE = 1024  # single HCS chunk


@dataclass(frozen=True)
class AnchorResult:
    topic: str
    seq: int
    tx_id: str


class Anchor(Protocol):
    def submit(self, message: bytes) -> AnchorResult: ...


def load_ecdsa_key(text: str):
    """Parse HEDERA_OPERATOR_KEY as ECDSA secp256k1.

    Accepts raw hex (64 chars, optional 0x) or DER hex. Never uses the SDK's generic
    PrivateKey.from_string(): for 32 raw bytes it guesses Ed25519 and returns a
    different key. Errors never echo the key.
    """
    from hiero_sdk_python import PrivateKey

    s = (text or "").strip()
    if s.lower().startswith("0x"):
        s = s[2:]
    try:
        if len(s) == 64:
            key = PrivateKey.from_string_ecdsa(s)
        else:
            key = PrivateKey.from_string_der(s)
    except Exception:
        raise ValueError("HEDERA_OPERATOR_KEY is not a valid ECDSA secp256k1 key (hex or DER)") from None
    if not key.is_ecdsa():
        raise ValueError("HEDERA_OPERATOR_KEY is not an ECDSA (secp256k1) key")
    return key


def make_client(network: str, operator_id: str, operator_key: str):
    from hiero_sdk_python import AccountId, Client

    if not operator_id or not operator_key:
        raise RuntimeError("Hedera not configured (HEDERA_OPERATOR_ID / HEDERA_OPERATOR_KEY in infra/.env)")
    factory = {"testnet": Client.for_testnet, "mainnet": Client.for_mainnet,
               "previewnet": Client.for_previewnet}.get(network)
    if factory is None:
        raise ValueError(f"unknown HEDERA_NETWORK {network!r}")
    client = factory()
    client.set_operator(AccountId.from_string(operator_id), load_ecdsa_key(operator_key))
    return client


class HederaAnchor:
    def __init__(self, network: str, operator_id: str, operator_key: str, topic_id: str):
        if not topic_id:
            raise RuntimeError("HEDERA_TOPIC_ID missing (run gateway/scripts/create_topic.py)")
        self.network = network
        self.topic_id = topic_id
        self._cfg = (network, operator_id, operator_key)
        self._client = None

    def _get_client(self):
        if self._client is None:
            self._client = make_client(*self._cfg)
        return self._client

    def _drop_client(self) -> None:
        c, self._client = self._client, None
        try:
            if c is not None and hasattr(c, "close"):
                c.close()
        except Exception:  # noqa: BLE001
            pass

    def submit(self, message: bytes) -> AnchorResult:
        from hiero_sdk_python import ResponseCode, TopicId, TopicMessageSubmitTransaction

        if len(message) > MAX_MESSAGE:
            raise ValueError(f"anchor message too large ({len(message)} B)")
        try:
            receipt = (TopicMessageSubmitTransaction()
                       .set_topic_id(TopicId.from_string(self.topic_id))
                       .set_message(message)
                       .execute(self._get_client()))
        except Exception:
            # a client built while the network was down has no node address book or TLS
            # certificates and never recovers: rebuild it on the next attempt
            self._drop_client()
            raise
        if receipt.status != ResponseCode.SUCCESS:
            raise RuntimeError(f"HCS submit failed: {ResponseCode(receipt.status).name}")
        res = AnchorResult(self.topic_id, int(receipt.topic_sequence_number), str(receipt.transaction_id))
        log.info("anchored on %s seq %s tx %s", res.topic, res.seq, res.tx_id)
        return res
