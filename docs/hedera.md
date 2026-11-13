# Hedera proof topic (testnet)

The gateway anchors the Merkle root of every period's batch (and the hash of
`site.json`) as a message on this Hedera Consensus Service topic. Nothing here is
secret: the topic and its messages are public. Operator credentials stay in
`infra/.env` (gitignored).

| | |
|---|---|
| Network | `testnet` |
| Topic ID | `0.0.11444106` |
| HashScan | <https://hashscan.io/testnet/topic/0.0.11444106> |
| Mirror node (REST) | <https://testnet.mirrornode.hedera.com/api/v1/topics/0.0.11444106/messages> |
| Memo | `ARGONAUTS trigeneration proofs (Merkle roots)` |
| Created | 2026-11-13, consensus timestamp `1794588320.560913378` |
| Admin / submit key | the gateway operator's ECDSA (secp256k1) key: only the gateway can post roots |

Created with `python gateway/scripts/create_topic.py`; the ID is stored in
`infra/.env` as `HEDERA_TOPIC_ID`.

## First live end-to-end run (2026-11-13)

`gateway/tests/test_live_hedera.py`: fake ESP32 (`esp32-01`) → NATS/MQTT over TLS →
gateway → Merkle batch → this topic → `security/verify.py` against the public mirror node.

| Batch | Root | HCS message | Verdict |
|---|---|---|---|
| `site1:1794588460` | `4aba271f797353daf7753203c0c36480dea8f3d9016dd64164aa54df3f2c63d5` | [#4 on HashScan](https://hashscan.io/testnet/transaction/1794588471.880457104) · [mirror](https://testnet.mirrornode.hedera.com/api/v1/topics/0.0.11444106/messages/4) | UNTOUCHED |

Flipping one byte of one signed raw reading in a copy of the database → **TAMPERED**
(signature invalid, recomputed root ≠ Hedera root). Rewriting the local record and
root as well → still **TAMPERED**.

## Check it yourself

```sh
python security/verify.py                      # all anchored batches vs. the mirror node
python security/verify.py --machine heater_1   # + that machine's Merkle inclusion proof
python security/verify.py --tamper-demo        # tamper a COPY of the DB -> TAMPERED
```

Message formats: `contract/README.md`.
