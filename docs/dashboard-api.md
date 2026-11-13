# Dashboard API (for Youssef Atig)

Everything the dashboard needs arrives on NATS. The dashboard only **reads**: its NATS
user is denied every publish. All examples below are real messages produced by the
gateway code (dev mode, 1-minute periods, the 3 simulated nodes); only the Hedera
transaction ids were replaced by realistic ones.

Contract and rules behind these messages: [`contract/README.md`](../contract/README.md).
Hedera topic: [`docs/hedera.md`](hedera.md).

## 1. Connect

| | |
|---|---|
| Browser | WebSocket over TLS: `wss://<laptop>:8443` (nats.ws) |
| Backend | NATS over TLS: `tls://<laptop>:4222` |
| User | `dashboard` (read-only). Password: ask Mayssam (it lives only in `infra/.env`, never in git or chat) |
| TLS | dev CA: `infra/nats/certs/ca.pem` (generated per laptop by `infra/gen-certs.sh`, trust it in the browser/OS) |
| Subscribe | `argonauts.>` (everything) or the narrower subjects below |

```js
import { connect, JSONCodec } from "nats.ws";
const nc = await connect({ servers: "wss://192.168.1.10:8443", user: "dashboard", pass: PASSWORD });
const jc = JSONCodec();
for await (const m of nc.subscribe("argonauts.>")) {
  const [, site, a, b] = m.subject.split(".");   // argonauts.<site>.<a>[.<b>]
  handle(site, a, b, jc.decode(m.data));
}
```

Dev mode without hardware: `python -m argogw.main --dev --sim` (gateway + 3 simulated
nodes, a packet every 5 s, 1-minute periods).

## 2. Sites, machines, subjects

| Site | Kind | Machines |
|---|---|---|
| `site1` | real (`measured`) | `heater_1`, `tank_hot_1`, `pump_1`, `meter_out_1` (pipe outlet meter) |
| `site2` | real (`measured`) | `chiller_1`, `tank_cold_1`, `pump_2`, `meter_in_2` (pipe inlet meter) |
| `site3` | **digital twin** (`simulated`) | `twin_heater_1`, `twin_tank_hot_1`, `twin_chiller_1`, `twin_tank_cold_1`, `meter_in_3` |

`pipe_12`: site1 → site2 (real water, settled). `pipe_13`: site1 → site3 (virtual, twin
only, `settlement_sim`). Full topology: `contract/site.example.json` (load it once to
draw the tiles and the pipe; `twin_of` tells you which real machine each twin mirrors).

| Subject | What | When |
|---|---|---|
| `argonauts.<site>.<machine>.telemetry` | raw signed reading (§3) | every 5 s per machine |
| `argonauts.<site>.<machine>.heartbeat` | signed heartbeat (§3) | every 5 s per machine |
| `argonauts.<site>.<machine>.status` | online / offline (§4) | on change + every 30 s |
| `argonauts.<site>.<machine>.record` | period record (§5) | once per machine per period (real sites only) |
| `argonauts.<site>.proof.status` | batch or settlement proof state (§6) | every state change |
| `argonauts.<site>.settlement` | pipe settlement, real (§7) | once per period, site1 and site2 |
| `argonauts.<site>.settlement_sim` | twin settlement (§7) | once per period, **site3 only** |
| `argonauts.<site>.alert` | `settlement_mismatch`, `twin_divergence` (§8) | when it happens |
| `argonauts.<site>.security.reject` | rejected packet (§9) | every rejection |

## 3. Telemetry and heartbeat (raw, signed)

`argonauts.site1.heater_1.telemetry`
```json
{"v": 1, "kid": "esp32-01", "body": "{\"device\":\"esp32-01\",\"machine\":\"heater_1\",\"seq\":1,\"ts\":1794600000000,\"source\":\"measured\",\"values\":{\"T_out\":54.882,\"P_el\":267.704}}", "sig": "2jHpT4//x078DWFpcl+wmCoheDASGSK//bg6RUlSenwhVEhDXSpFqjgtMrdhBRhrgAV+RTaYlYGGiH/Vd13eCg=="}
```

`argonauts.site1.heater_1.heartbeat`
```json
{"v": 1, "kid": "esp32-01", "body": "{\"device\":\"esp32-01\",\"machine\":\"heater_1\",\"seq\":2,\"ts\":1794600000000,\"source\":\"measured\",\"values\":{}}", "sig": "MSVCiIvpM0E+OVHvS7DgnC1i1V6l03WkBnb9zH2GWzCeNedLXlvfWdUrPtFcUcfMkc92tn1lzsGZGIB1MDpBCg=="}
```

* `body` is a **string**: `JSON.parse(msg.body)` to get `{device, machine, seq, ts, source, values}`.
* `ts` = Unix **milliseconds**. `values` = variable → number (or `null`). Units in `site.json`
  (`T_*` °C, `P_el` W, `flow` L/min).
* `source`: `"measured"` (site1/site2) or `"simulated"` (site3 twin). Show twin values as
  *predictions*, never as measurements.
* The dashboard sees raw telemetry **before** the gateway checks it. For anything
  official (energy, proofs) use records, settlements and proof status, which only
  contain verified data. Rejected packets show up on `security.reject`.

## 4. Status: online / offline

`argonauts.site1.heater_1.status`
```json
{"machine": "heater_1", "online": true, "last_seen": 1794600000000, "ts": 1794600000000}
```
`online: false` after 15 s without a verified heartbeat. `last_seen` is ms (or `null`).

## 5. Record (verified period summary, real sites only)

Published when a period closes (15 min; 1 min in dev mode), one per machine.
`argonauts.site1.meter_out_1.record`
```json
{
  "record": {
    "avg": {"T_return": 44.499333, "T_supply": 53.8715, "flow": 1.214417},
    "device": "esp32-01",
    "kwh": {},
    "machine": "meter_out_1",
    "max": {"T_return": 44.53, "T_supply": 54.034, "flow": 1.227},
    "min": {"T_return": 44.451, "T_supply": 53.704, "flow": 1.202},
    "n": 12,
    "period_end": 1794600060,
    "period_start": 1794600000,
    "raw_digest": "d5dcea798af15fb93a2deeb606c609a10dcff8498bf3c94f870c7ff26c3f86d2",
    "seq_first": 7,
    "seq_last": 95,
    "site": "site1",
    "v": 1
  },
  "leaf": "82170dcfbc37d8837047f8699ed4f6a4d09a289de1b471186b17d859df3267d9",
  "batch": "site1:1794600000",
  "index": 1
}
```
* `period_start` / `period_end` in **seconds**. `kwh` has one entry per `W` variable
  (e.g. `{"P_el": 0.0045}` for `heater_1`; meters have none).
* `batch` links the record to the proof status of that site and period (§6).

## 6. Proof status

`argonauts.<site>.proof.status` carries two kinds of messages: check `kind`.

**Batch** (Merkle root of a site's records for one period):
```json
{
  "kind": "batch", "site": "site1", "batch": "site1:1794600000",
  "root": "a0e0816c43f20f44ac093df09f8355aacf2527e93e589582eb0dea317f1588aa",
  "n": 4, "state": "anchored",
  "hedera": {"topic": "0.0.11444106", "seq": 5, "tx": "0.0.9397741@1794600066.512345678"},
  "neo4j": "pending", "attempts": 1, "ts": 1794600067000
}
```
Just after closing, the same batch arrives with `"state": "pending"`, `"hedera": null`.

**Settlement** (§7):
```json
{
  "kind": "settlement", "type": "settlement", "id": "pipe_12:1794600000", "pipe": "pipe_12",
  "from": "site1", "to": "site2", "status": "ok", "mismatch": false, "state": "anchored",
  "sha256": "33a20a7632cf1a59d596ee072ee7e95d9163fa65aaa5467e24b4c7627c594adb",
  "hedera": {"topic": "0.0.11444106", "seq": 7, "tx": "0.0.9397741@1794600066.723456789"},
  "neo4j": "written", "attempts": 1, "ts": 1794600067000
}
```
A mismatch: `"status": "mismatch", "mismatch": true, "state": "flagged", "hedera": null`.

| `state` | Meaning | Suggested UI |
|---|---|---|
| `pending` | closed, waiting for Hedera | grey / spinner |
| `retrying` | Hedera unreachable, queued in the outbox (nothing is lost) | amber |
| `anchored` | fingerprint on Hedera | green + link |
| `flagged` | settlement mismatch: **never anchored** as a settlement | red |

`neo4j`: `pending` | `written` (cloud logbook). Same message key (`batch` or `id`) → update in place.

Hedera links: topic page `https://hashscan.io/testnet/topic/<hedera.topic>`. For the
exact message, `GET https://testnet.mirrornode.hedera.com/api/v1/topics/<topic>/messages/<seq>`
returns its `consensus_timestamp`; then `https://hashscan.io/testnet/transaction/<consensus_timestamp>`.

## 7. Settlement (pipe energy between sites)

`argonauts.site1.settlement` and `argonauts.site2.settlement` (same message on both):
```json
{
  "settlement": {
    "carrier": "heat",
    "e_received_kwh": 0.01152,
    "e_sent_kwh": 0.012133,
    "expected_loss_pct": 5.0,
    "id": "pipe_12:1794600000",
    "kind": "physical",
    "lambda": null,
    "loss_pct": 5.058848,
    "margin_pct": 5.0,
    "period_end": 1794600060,
    "period_start": 1794600000,
    "pipe": "pipe_12",
    "reason": null,
    "received": {"kwh": 0.01152, "meter": "meter_in_2", "n": 12,
                 "raw_digest": "65fc38936ea9c80f5048aba04934c08b96985d5b33eda7801d55a8ad689ec767",
                 "seq_first": 7, "seq_last": 95, "site": "site2", "source": "measured"},
    "sent": {"kwh": 0.012133, "meter": "meter_out_1", "n": 12,
             "raw_digest": "d5dcea798af15fb93a2deeb606c609a10dcff8498bf3c94f870c7ff26c3f86d2",
             "seq_first": 7, "seq_last": 95, "site": "site1", "source": "measured"},
    "status": "ok",
    "tolerance_pct": 10.0,
    "type": "settlement",
    "v": 1
  },
  "sha256": "33a20a7632cf1a59d596ee072ee7e95d9163fa65aaa5467e24b4c7627c594adb",
  "state": "pending"
}
```
* Energy from each side's **signed** meter: Q = ṁ·c_p·(T_supply − T_return), integrated
  over the period. `loss_pct = (sent − received) / sent × 100`.
* `status: "ok"` if `−margin_pct ≤ loss_pct ≤ tolerance_pct`, else `"mismatch"` with a
  `reason`, e.g. site1 over-claiming:
  `"e_sent_kwh": 0.016612, "e_received_kwh": 0.012113, "loss_pct": 27.079645, "status": "mismatch", "reason": "loss 27.1 % outside [-5.0, 10.0] %"` and `"state": "flagged"`.
* `lambda`: ADMM price, `null` until ADMM runs.
* **Twin**: `argonauts.site3.settlement_sim` carries the same JSON with
  `"type": "settlement_sim"`, `"kind": "virtual"`, `"pipe": "pipe_13"`,
  `received.site = "site3"`, `received.source = "simulated"`. It never appears on
  site1/site2 subjects. Show it apart (e.g. "twin view") and **never add it to real totals**.

## 8. Alerts

`argonauts.site1.alert` and `argonauts.site2.alert`: settlement mismatch
```json
{
  "type": "settlement_mismatch", "severity": "critical",
  "settlement": "pipe_12:1794600060", "settlement_type": "settlement", "pipe": "pipe_12",
  "from": "site1", "to": "site2", "period_start": 1794600060,
  "e_sent_kwh": 0.016612, "e_received_kwh": 0.012113, "loss_pct": 27.079645, "tolerance_pct": 10.0,
  "reason": "loss 27.1 % outside [-5.0, 10.0] %", "ts": 1794600126000
}
```
For the twin (`settlement_sim`) the same alert comes on `argonauts.site3.alert` with
`"severity": "info"`.

`argonauts.site1.alert` **and** `argonauts.site3.alert`: twin vs reality
```json
{
  "type": "twin_divergence", "state": "raised", "severity": "warning",
  "site": "site1", "machine": "heater_1", "twin_site": "site3", "twin": "twin_heater_1",
  "variable": "T_out", "unit": "degC", "measured": 55.376, "simulated": 59.662,
  "diff": 4.286, "threshold": 2.0, "ts": 1794600060000
}
```
One `"raised"` when |twin − measured| goes above the threshold (2 °C, 25 W, 0.3 L/min),
one `"cleared"` (`"severity": "info"`) when it is back. Not repeated every 5 s: keep the
state per (`twin`, `variable`).

## 9. Security rejects

`argonauts.site1.security.reject`
```json
{"kid": "esp32-01", "subject": "argonauts.site1.heater_1.telemetry", "reason": "replay", "ts": 1794600130000}
```
`reason`: `malformed`, `unknown_kid`, `bad_sig`, `kid_mismatch`, `machine_not_allowed`,
`subject_mismatch`, `source_mismatch` (e.g. the twin claiming "measured"), `replay`,
`clock_skew`, `late`. `kid` may be `null` for unreadable packets.

## 10. Checklist for the dashboard

- 3 site tiles (`site3` visibly marked as *digital twin*), machines online/offline from `.status`.
- Pipe `pipe_12`: last settlement (`e_sent_kwh`, `e_received_kwh`, `loss_pct`, status colour).
- Twin vs reality: plot twin and measured telemetry of each `twin_of` pair; show `twin_divergence` alerts.
- Proof panel: latest batch per site + latest settlement, `state` colours, HashScan links.
- Alerts list (`.alert`) and a security feed (`.security.reject`).
- Never mix `settlement_sim` / twin data into real totals.
