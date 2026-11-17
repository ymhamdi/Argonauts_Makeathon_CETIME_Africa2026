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

## Key registry (3 devices, site.json v3, 2026-11-15)

Each device's public key, site, source and machines, published by the gateway as
`{"v":1,"type":"config","kind":"key",...}` (format: `contract/README.md` §12). The latest
entry per device counts. Anyone can check that `security/devices.json` and `site.json`
still match them: `python security/verify.py --keys` → `ALL KEYS REGISTERED`.

| Device | Site | Source | Machines | Public key | HCS message |
|---|---|---|---|---|---|
| `esp32-01` | site1 | measured | `ambient_1`, `heater_1`, `meter_out_1`, `pump_1`, `tank_hot_1` | `uLUegZ9xbANjIjpsT8I4jC9sT6/Mg7OeDPFUqBG28s8=` | [#13](https://hashscan.io/testnet/transaction/1794762817.425567104) · [mirror](https://testnet.mirrornode.hedera.com/api/v1/topics/0.0.11444106/messages/13) |
| `esp32-02` | site2 | measured | `ambient_2`, `chiller_1`, `meter_in_2`, `pump_2`, `tank_cold_1` | `ROpV9cAScbU+WisuSjeY8zIXhyDbMLJnaxtbVqH+YBo=` | [#14](https://hashscan.io/testnet/transaction/1794762855.045306104) · [mirror](https://testnet.mirrornode.hedera.com/api/v1/topics/0.0.11444106/messages/14) |
| `esp32-03` (twin) | site3 | simulated | `ambient_3`, `meter_in_3`, `twin_chiller_1`, `twin_heater_1`, `twin_tank_cold_1`, `twin_tank_hot_1` | `LZ9lmhKOGSU6Hg92Rqa+zRxxjvwvs/+Gn4AHrs6PADc=` | [#15](https://hashscan.io/testnet/transaction/1794762892.785539104) · [mirror](https://testnet.mirrornode.hedera.com/api/v1/topics/0.0.11444106/messages/15) |

The keys are unchanged; the entries were re-published because the machine lists gained
`ambient_N` (site.json v3). The earlier entries #8–#10 (2026-11-13, v2 machine lists
without `ambient_N`) stay on the topic as history and are superseded by #13–#15.
Message #12 (consensus `1794760976.628624146`) anchors the hash of the v3 `site.json`:
`{"type":"config","kind":"site","sha256":"26be0fa3e50818a9a9459f32f62c7d09ddf8803c0c478cbfa76b1da78ea7ea80"}`.

## Contract v4 (2026-11-16)

`site.json` v4 (Haffouz's hardware review: 4 hot-tank layers, `teg_1`, YF-S201 range,
55/59/60 °C limits) anchored once, by the gateway at start-up:
message **#282** (consensus `1794851148.741098461`,
[HashScan](https://hashscan.io/testnet/transaction/1794851148.741098461))
`{"type":"config","kind":"site","sha256":"74f93bfbd93717170503b53a70059f556de1789842b30376ca91b82a11210c5e"}`.
`esp32-01`'s key entry was re-published as **#283** because its machine list gained
`teg_1` (key unchanged; supersedes #13): `verify.py --keys` → `ALL KEYS REGISTERED`.
Periods before it were checked against v3 (`cc233aa5…`, kept as
`contract/legacy/site.v3.json` for audits).

**17 Nov: twin drift parameters.** The twin site gained `drift_cusum` (CUSUM margin and
threshold per unit, `docs/models.md` §4); nothing else changed (records, settlements and keys
are unaffected, older periods verify with the same file). The gateway anchored the new hash at
start-up: message **#1683** (consensus `1794880720.335750982`,
[HashScan](https://hashscan.io/testnet/transaction/1794880720.335750982))
`{"type":"config","kind":"site","sha256":"1a2f4f4cee7094783b3f1e9f6684f3ed435a058102bf24df66202410abd3e9be"}`.

These are **dev keys** (Makeathon testnet). Real boards get new keys at commissioning
(`keytool.py gen --rotate`), which the gateway registers again.
