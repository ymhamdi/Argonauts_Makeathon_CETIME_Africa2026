# contract/ — shared interfaces (NEEDS TEAM REVIEW)

This folder is the agreement between firmware, gateway (trust layer), control and
dashboard. Anything here changes for everybody: **open a PR and ping the team before
editing.** Owner of the first draft: trust layer (`mayssam/trust-layer`).

| File | What |
|---|---|
| `site.example.json` | The rig: machines, ESP32 that signs for each, params, variables, links. **Passes** the config check. |
| `site.invalid.example.json` | Same rig, but `chiller_1` needs 75 °C from a 55 °C tank. **Fails** the config check (live demo). |
| `site.schema.json` | JSON Schema for site files (structure only). |
| `envelope.schema.json` | Signed message envelope + body. |

## 1. Transport

ESP32 → MQTT 3.1.1 over TLS (port 8883) → the NATS server (MQTT enabled, JetStream on).
Laptop programs use NATS (TLS, port 4222). NATS maps MQTT topics to subjects by
replacing `/` with `.`:

```
MQTT  argonauts/site1/<machine>/telemetry   ==   NATS  argonauts.site1.<machine>.telemetry
```

Machine ids (from `site.example.json`): `heater_1`, `tank_hot_1`, `pump_1`, `chiller_1`, `tank_cold_1`.

## 2. Subjects

| Subject (NATS) | Producer | Payload | Notes |
|---|---|---|---|
| `argonauts.site1.<machine>.telemetry` | ESP32 (MQTT, QoS 1) | signed envelope | every 5 s |
| `argonauts.site1.<machine>.heartbeat` | ESP32 (MQTT, QoS 0/1) | signed envelope, `values: {}` | every 5 s; machine is **offline after 15 s** without one |
| `argonauts.site1.<machine>.setpoint` | controller | owned by control team | ESP32 may only subscribe to its own machines' setpoints |
| `argonauts.site1.<machine>.record` | gateway | record message (§5) | **new** — one per machine per closed period |
| `argonauts.site1.<machine>.status` | gateway | status message (§6) | **new** — on change and every 30 s |
| `argonauts.site1.proof.status` | gateway | proof status (§7) | **new** — every state change of a batch |
| `argonauts.site1.security.reject` | gateway | reject notice (§8) | **new** — every rejected envelope (demo / dashboard) |

### Who may do what (enforced by NATS, see `infra/nats/`)

| User | Connection | Publish | Subscribe |
|---|---|---|---|
| `esp32-01`, `esp32-02`, … | MQTT only | own machines' `.telemetry`, `.heartbeat` | own machines' `.setpoint` |
| `gateway` | NATS | `*.record`, `*.status`, `proof.status`, `security.reject` | `*.telemetry`, `*.heartbeat` |
| `controller` | NATS | `*.setpoint` | `*.telemetry`, `*.record`, `*.status`, `proof.status` |
| `dashboard` | NATS / WebSocket | **nothing** | `argonauts.site1.>` |

"Own machines" = the machines whose `device` field in `site.json` is that ESP32's kid.

## 3. Signed envelope (`envelope.schema.json`)

```json
{"v":1,"kid":"esp32-01","body":"{\"device\":\"esp32-01\",\"machine\":\"heater_1\",\"seq\":42,\"ts\":1763028000123,\"values\":{\"T_out\":54.2,\"P_el\":301.5}}","sig":"<base64>"}
```

* `body` is a **string**. `sig` = Ed25519 over the exact UTF-8 bytes of `body`
  (standard base64, padded, 64-byte signature). Never re-serialise `body`.
* `kid` must equal `body.device`; `body.machine` must equal the subject's `<machine>`
  and `site.json` must map that machine to that device.
* `seq` strictly increases per device across **all** its messages (telemetry and
  heartbeats share one counter), survives reboots (NVS). Gaps are normal.
* `ts` = Unix **milliseconds**, SNTP-synced. The gateway rejects |ts − now| > 5 min.
* `values`: variable names exactly as in `site.json`. Heartbeat: `{}`.

Gateway rejects (and reports on `security.reject`) with reasons:
`malformed`, `unknown_kid`, `bad_sig`, `kid_mismatch`, `machine_not_allowed`,
`subject_mismatch`, `replay`, `clock_skew`, `late`.

## 4. Raw data, records, batches

* Raw 5 s readings stay on the laptop (SQLite) **with their original body + sig**, so
  they can be re-verified later.
* Every period (15 min; 1 min in dev mode, `ARGONAUTS_DEV=1`), aligned to Unix time,
  the gateway builds one **record** per machine that had readings. Window assignment
  uses the signed `ts`.
* All records of the same period form one **batch** → Merkle tree → root anchored on
  Hedera. Neo4j gets the records + proof chain. Hedera only gets the fingerprint.

## 5. Record (`argonauts.site1.<machine>.record`)

Canonical JSON (keys sorted, no spaces, floats rounded to 6 decimals):

```json
{"avg":{"P_el":301.2,"T_out":54.9},"device":"esp32-01","kwh":{"P_el":0.075299},
 "machine":"heater_1","max":{...},"min":{...},"n":180,"period_end":1763028900,
 "period_start":1763028000,"raw_digest":"<hex>","seq_first":1201,"seq_last":1560,
 "site":"site1","v":1}
```

* `kwh`: every variable with unit `W`, integrated with the trapezoid rule over `ts`.
* `raw_digest` = SHA-256( SHA-256(body₁) ‖ SHA-256(body₂) ‖ … ) in `seq` order: a
  fingerprint of the exact signed raw readings.

NATS message: `{"record": <record>, "leaf": "<hex>", "batch": "<batch id>", "index": i}`.

## 6. Status (`argonauts.site1.<machine>.status`)

`{"machine":"heater_1","online":true,"last_seen":1763028000123,"ts":1763028001000}`

## 7. Proof status (`argonauts.site1.proof.status`)

```json
{"batch":"site1:1763028000","root":"<hex>","n":5,"state":"anchored",
 "hedera":{"topic":"0.0.123","seq":17,"tx":"0.0.456@1763028901.000000000"},
 "neo4j":"written","attempts":1,"ts":1763028901500}
```

`state`: `pending` → `anchored`, or `retrying` (outbox; Hedera or Neo4j down).
`neo4j`: `pending` | `written`.

## 8. Reject notice (`argonauts.site1.security.reject`)

`{"kid":"esp32-01","subject":"argonauts.site1.heater_1.telemetry","reason":"replay","ts":...}`

## 9. Merkle tree and Hedera messages

* Leaf = SHA-256(`0x00` ‖ canonical record bytes); node = SHA-256(`0x01` ‖ left ‖ right).
  Leaves ordered by machine id. An odd node at the end of a level is **promoted**
  unchanged (never duplicated).
* Hedera topic message for a batch (≤ 1024 B, one chunk):
  `{"v":1,"type":"batch","site":"site1","batch":"site1:<start>","start":<s>,"end":<s>,"n":5,"root":"<hex>","prev":"<hex|null>"}`
  `prev` = root of the previous batch → the batches form a hash chain.
* Config anchor: `{"v":1,"type":"config","site":"site1","sha256":"<hex of canonical site.json>"}`.
