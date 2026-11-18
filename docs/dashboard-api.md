# Dashboard API (for Youssef Atig)

Everything the dashboard needs arrives on NATS. The dashboard only **reads**: its NATS
user is denied every publish. All examples below are **real messages captured on
16 Nov 2026** from the running stack (gateway in dev mode with 1-minute periods, setpoint
keeper, stand-in planner, the 3 simulated nodes on the energy-balanced rig model, Hedera
testnet: the transaction ids and topic sequence numbers are real).

Contract and rules behind these messages: [`contract/README.md`](../contract/README.md).
Hedera topic: [`docs/hedera.md`](hedera.md).

## 1. Connect

| | |
|---|---|
| Browser | WebSocket over TLS: `wss://<laptop>:8443` (nats.ws) |
| Backend | NATS over TLS: `tls://<laptop>:4222` |
| User | `dashboard` (read-only). Password: ask Mayssam (it lives only in `infra/.env`, never in git or chat) |
| TLS | dev CA: `infra/nats/certs/ca.pem` (generated per laptop by `infra/gen-certs.sh`, trust it in the browser/OS) |
| Subscribe | `argonauts.>` (everything you may read: NATS filters out raw `*.telemetry`) or the narrower subjects below |

```js
import { connect, JSONCodec } from "nats.ws";
const nc = await connect({ servers: "wss://192.168.1.10:8443", user: "dashboard", pass: PASSWORD });
const jc = JSONCodec();
for await (const m of nc.subscribe("argonauts.>")) {
  const [, site, a, b] = m.subject.split(".");   // argonauts.<site>.<a>[.<b>]
  handle(site, a, b, jc.decode(m.data));
}
```

Dev mode without hardware: `python scripts/demo.py start` then `python scripts/demo.py sim`
(gateway, setpoint keeper, stand-in planner, 3 simulated nodes, a packet every 5 s,
1-minute periods), or `python -m argogw.main --dev --sim` (gateway + nodes only, the
plan built into the simulator).

## 2. Sites, machines, subjects

| Site | Kind | Machines |
|---|---|---|
| `site1` | real (`measured`) | `heater_1`, `tank_hot_1`, `pump_1`, `meter_out_1` (pipe outlet meter), `ambient_1` |
| `site2` | real (`measured`) | `chiller_1`, `tank_cold_1`, `pump_2`, `meter_in_2` (pipe inlet meter), `ambient_2` |
| `site3` | **digital twin** (`simulated`) | `twin_heater_1`, `twin_tank_hot_1`, `twin_chiller_1`, `twin_tank_cold_1`, `meter_in_3`, `ambient_3` |

**Variables of every machine, with units and measured/estimated: [`docs/variables.md`](variables.md).**
Each machine has a `type` (`heater`, `tank`, `pump`, `chiller`, `pipe_meter`, `ambient`);
`contract/site.example.json` → `machine_types` lists the variables of each type with
`unit`, `kind` and `range`, so the dashboard can label axes without hard-coding.

`pipe_12`: site1 → site2 (real water, settled). `pipe_13`: site1 → site3 (virtual, twin
only, `settlement_sim`). Full topology: `contract/site.example.json` (load it once to
draw the tiles and the pipe; `twin_of` tells you which real machine each twin mirrors).

| Subject | What | When |
|---|---|---|
| `argonauts.<site>.<machine>.verified` | reading that **passed every gateway check** (§3) | every 5 s per machine |
| `argonauts.<site>.<machine>.heartbeat` | signed heartbeat (§3) | every 5 s per machine |
| `argonauts.<site>.<machine>.status` | online / offline + control mode (§4) | on change + every 30 s |
| `argonauts.<site>.<machine>.record` | period record (§5) | once per machine per period (real sites only) |
| `argonauts.<site>.proof.status` | batch or settlement proof state (§6) | every state change |
| `argonauts.<site>.settlement` | pipe settlement, real (§7) | once per period, site1 and site2 |
| `argonauts.<site>.settlement_sim` | twin settlement (§7) | once per period, **site3 only** |
| `argonauts.<site>.alert` | `settlement_mismatch`, `twin_divergence`, `twin_drift`, `safety_trip` (§8) | when it happens |
| `argonauts.<site>.security.reject` | rejected packet (§9) | every rejection |
| `argonauts.<site>.<machine>.setpoint_request` | the planner's request (§10) | every decision (5 min) |
| `argonauts.<site>.<machine>.setpoint` | the setpoint the board follows (§10) | on a change + every 10 s |

Raw `argonauts.<site>.<machine>.telemetry` (what the boards send, before any check) is
**not** visible to the dashboard: only the gateway and the bring-up tool
(`scripts/watch_devices.py`, user `devwatch`) read it.

## 3. Verified telemetry and heartbeat

`argonauts.site1.heater_1.verified` (captured on 16 Nov from the running stack; `verified` block as
published by gateway 0.3.0 with contract v4; `contract_hash` updated on 17 Nov to the v4 contract with
the twin's `drift_cusum` (section 8), the only change)
```json
{"v": 1, "kid": "esp32-01", "site": "site1", "machine": "heater_1", "source": "measured", "seq": 21087, "ts": 1794824909346, "body": "{\"device\":\"esp32-01\",\"machine\":\"heater_1\",\"seq\":21087,\"ts\":1794824909346,\"source\":\"measured\",\"values\":{\"P_heater\":215.915,\"duty\":0.72,\"cutoff_tripped\":false}}", "sig": "fZTOLy3If6yQpIxXeXvDmuWyUbBLu7Qy3WwvXE0RB3qYzQgyBtpXrd6wIt1vxswz5s7PqiXKLdMP81U7T9U6Bw==", "verified": {"at": 1794824909400, "gateway_version": "0.3.0", "contract_hash": "1a2f4f4cee7094783b3f1e9f6684f3ed435a058102bf24df66202410abd3e9be", "below_range": []}}
```

`argonauts.site1.heater_1.heartbeat`
```json
{"v": 1, "kid": "esp32-01", "body": "{\"device\":\"esp32-01\",\"machine\":\"heater_1\",\"seq\":17468,\"ts\":1794821933205,\"source\":\"measured\",\"values\":{\"mode\":\"remote\"}}", "sig": "UPCaqRjj4D4ZGMpYxxsR8dlgdqdAZcCwxj3w/c5mRst0rniy94NlkueC5V7w+e6jABF1azHhQGON0G4eP+M1CA=="}
```

* `*.verified` is republished by the gateway **only after every check passed**: Ed25519
  signature, the device may sign for that machine, `source` matches the site, values
  match the contract (names, bool vs number, `duty` 0..1), clock within 5 min, seq not
  replayed, period still open. Forged, altered, replayed or wrong-machine packets never
  appear here; they go to `security.reject` (§9). `body` and `sig` are exactly what the
  board signed (re-check them for audit: `docs/aas-feed.md`); `verified.at` = when the
  gateway accepted it (ms), `contract_hash` = the `site.json` it was checked against,
  `below_range` = the variables read under their sensor's range: `["flow"]` when a pipe
  meter's flow is below its YF-S201 minimum (`flow_range_min` 1.0 L/min, 0 included),
  else `[]`. Such a reading is valid; show it as "below meter range", and its settlement
  period will be `unmetered` (§7).
* `body` is a **string**: `JSON.parse(msg.body)` to get `{device, machine, seq, ts, source, values}`.
* `ts` = Unix **milliseconds**. `values` = variable → number, `true`/`false` (unit `bool`,
  e.g. `cutoff_tripped`) or `null` (sensor missing). A machine may send a subset of its
  variables. Units: `docs/variables.md` (`T_*` °C, `P_*`, `Q_drive` and `Q_cold` W,
  `flow`/`flow_rate` L/min, `duty` and `COP_used` ratio). Every value is one **5 s window**
  of 1 Hz STM32 samples: the mean for temperatures, powers and flows, the last value for
  `duty`, and `cutoff_tripped = true` if it tripped at any sample.
* `chiller_1.Q_drive`, `COP_used` and `Q_cold` are **estimated** by node 2's ESP32 from
  the pipe meter `meter_in_2` in the same window: `Q_drive = ṁ·c_p·(T_supply − T_return)`,
  `Q_cold = COP_used × Q_drive` (`COP_used` = the COP it used). Label them "estimated",
  never as sensors.
* **`Q_cold` = emulated absorption chiller (software COP law), not the Peltier's real
  cooling.** Show it next to the Peltier's own electrical power `chiller_1.P_peltier`
  (**estimated** `P_nominal × duty` by default, measured once a sensor is fitted: check
  its kind in `site.json`), both labelled, e.g. "emulated chiller: Q_cold 132 W (from
  Q_drive 189 W, COP 0.7)" and "Peltier module: 12 W electric (est.)". The Peltier really removes only a few
  watts from the cold tank: never plot one as produced by the other, never divide them.
* `P_pump` is **estimated**: the v4 boards do not send it (no power sensor on the pumps); live it is
  absent, and the gateway fills it in records as `P_nominal × duty`, listed under `estimated` (§5).
  `heater_1.cutoff_tripped` is a **status** bit (thermostat open), not a measurement.
* **Shared sensors:** `pump_1` never sends `flow_rate`: its flowmeter *is*
  `meter_out_1.flow`; `chiller_1` never sends `T_drive`: it *is* the pipe inlet probe
  `meter_in_2.T_supply` (`shared_sensor` in `site.json`). Live, show the source value
  for both; in records they are filled for you and marked `"shared"`. `pump_2` has no
  flowmeter: `flow_rate` is absent or `null` (optional).
* **Contract v4:** the hot tank has 4 layers (`T_top`, `T_upper`, `T_lower`, `T_bot`);
  optional, logged-only `pump_1.vib_rms` (m/s²) and `teg_1.V_teg` (V) may be absent.
* **Rig as built (18 Nov):** `tank_hot_1.leak` (bool, optional): the drip-tray leak sensor,
  show it as a safety light ("sec" / "FUITE"). The prototype has no heating element:
  `heater_1.duty` is the command (it lights an LED), `P_heater` reads about 0 W.
* **Heartbeat** (the raw signed packet, shown above) `values`: `{"mode": "remote"}` on the
  real nodes: the STM32's control mode (§4); `{}` on the twin. In mode `safe` also the
  reason: `{"mode": "safe", "trip": "leak" | "overheat"}`. Use it for the mode
  badge; the gateway's verdict on liveness and mode is `.status` (§4).
* `source`: `"measured"` (site1/site2) or `"simulated"` (site3 twin, also on `*.verified`:
  verified means "checked", not "measured"). Show twin values as *predictions*, never as
  measurements.
* Live values: `*.verified`. Period energy and proofs: records, settlements and proof
  status (also built only from verified packets). Rejected packets: `security.reject`.

## 4. Status: online / offline

`argonauts.site1.heater_1.status`
```json
{"machine": "heater_1", "online": true, "last_seen": 1794821933261, "mode": "remote", "ts": 1794821934673}
```
`online: false` after 15 s without a verified heartbeat. `last_seen` is ms (or `null`).
Also published whenever `mode` changes.

`mode` = the control mode of the node's STM32 (the last one its heartbeats reported):

| `mode` | Meaning | Show |
|---|---|---|
| `"remote"` | the controller's setpoints arrive (republished every 10 s) | normal (green) |
| `"local_fallback"` | no valid setpoint for **60 s** (network cut, keeper down, or the planner silent for 15 min): the STM32 runs its own fixed schedule | warning: controller lost (amber) |
| `"boot_safe"` | STM32 just started, no setpoint yet: heater 0, pumps 0.3, Peltier 0 | starting (grey) |
| `"safe"` | safety trip of node 1 (`trip` in the status: `"leak"` = the drip-tray sensor is wet, `"overheat"` = `T_top` above `control.T_safe_trip` 55 °C): every actuator of the node at 0, **latched until a manual reset** (then `boot_safe`, then `remote`) | red **SAFE** badge with the reason, alert `safety_trip` |
| `null` | never reported (the twin has no STM32) | nothing |

All machines of a node report the same mode; show it once per site tile. In mode `safe` the
status also carries `"trip": "leak" | "overheat"`. Node 2 has no safe trip of its own: when
node 1 stops its pump, node 2's Peltier stops by its drive-flow gate (`P_peltier` 0 W) while
node 2 stays `remote`.

## 5. Record (verified period summary, real sites only)

Published when a period closes (15 min; 1 min in dev mode), one per machine.
`argonauts.site1.pump_1.record`
```json
{
  "record": {
    "avg": {"P_pump": 3.6, "duty": 0.6, "flow_rate": 1.199417},
    "device": "esp32-01",
    "kwh": {"P_pump": 5.5e-05},
    "machine": "pump_1",
    "max": {"P_pump": 3.6, "duty": 0.6, "flow_rate": 1.204},
    "min": {"P_pump": 3.6, "duty": 0.6, "flow_rate": 1.192},
    "n": 12,
    "period_end": 1794821940,
    "period_start": 1794821880,
    "raw_digest": "d91b811b7c1d6cce1576eda4f1491177867060b2729c28cda3144a0735f8c6d2",
    "seq_first": 17371,
    "seq_last": 17481,
    "shared": {"flow_rate": "meter_out_1.flow"},
    "estimated": {"P_pump": "P_nominal * duty"},
    "site": "site1",
    "v": 3
  },
  "leaf": "e37a4bb95e0109b61916165a757542f8504b11b7f63020a7e66ac4c96b641d3c",
  "batch": "site1:1794821880",
  "index": 3,
  "warming_up": false
}
```
* `period_start` / `period_end` in **seconds**. `kwh` has one entry per `W` variable:
  `P_heater`, `P_pump`, `P_peltier` (electricity used), and on `chiller_1` `Q_drive` (heat
  received from the pipe) and `Q_cold` (cold produced), both estimated. Meters, tanks and
  ambient sensors have none.
* A `bool` variable is averaged as 0/1: `avg.cutoff_tripped = 0.25` means the cutoff was
  open for a quarter of the samples.
* `estimated` (record v3): power variables the board does not send (the v4 UART frames
  carry no `P_pump`), computed by the gateway per reading from the signed values and the
  contract formula, e.g. `"P_pump": "P_nominal * duty"` (6 W × 0.6 = 3.6 W). Label them
  "estimated", never "measured"; `{}` when the board sent the value itself.
* `warming_up` (next to `record`, not inside it): a board of that site was in `boot_safe`
  in this period (no setpoint yet, e.g. right after start). Show the period as
  "warming up", not as a metering problem.
* `shared` (record v2): variables copied from another machine's physical sensor. Here
  `pump_1.flow_rate` = the signed readings of `meter_out_1.flow` (one flowmeter). Show it
  as "from meter_out_1", never as a second, independent measurement; `{}` otherwise.
* Optional variables without a value in the period (e.g. `pump_2.flow_rate`) are simply
  absent from `avg`/`min`/`max`/`kwh`.
* `batch` links the record to the proof status of that site and period (§6).

## 6. Proof status

`argonauts.<site>.proof.status` carries two kinds of messages: check `kind`.

**Batch** (Merkle root of a site's records for one period):
```json
{
  "kind": "batch",
  "site": "site1",
  "batch": "site1:1794821880",
  "root": "de2cf5cf98ee84ac7ffed5fdc70c54c6572c0552ed8bb195876c0bf9c9578f40",
  "n": 5,
  "state": "anchored",
  "warming_up": false,
  "hedera": {"topic": "0.0.11444106", "seq": 175, "tx": "0.0.9397741@1794821944.278270959"},
  "neo4j": "written",
  "attempts": 1,
  "ts": 1794821954746
}
```
Just after closing, the same batch arrives with `"state": "pending"`, `"hedera": null`.

**Settlement** (§7):
```json
{
  "kind": "settlement",
  "type": "settlement",
  "id": "pipe_12:1794821880",
  "pipe": "pipe_12",
  "from": "site1",
  "to": "site2",
  "status": "ok",
  "mismatch": false,
  "unmetered": false,
  "warming_up": false,
  "state": "anchored",
  "sha256": "b2e8633cad362dea5967148b1bf37c6019cd8672d7a8b2a8d4222b71e6d4fdb0",
  "hedera": {"topic": "0.0.11444106", "seq": 177, "tx": "0.0.9397741@1794821948.740539789"},
  "neo4j": "pending",
  "attempts": 1,
  "ts": 1794821956731
}
```
A mismatch: `"status": "mismatch", "mismatch": true, "state": "flagged", "hedera": null`.
Unmetered (a pipe meter read below its flowmeter range in the period): `"status":
"unmetered", "unmetered": true, "state": "unmetered", "hedera": null`. Warming up (a board
of either end in `boot_safe` in the period, before the first setpoint): `"status":
"warming_up", "warming_up": true, "state": "warming_up", "hedera": null`. A batch
proof carries `"warming_up"` too (its records are anchored as usual).

| `state` | Meaning | Suggested UI |
|---|---|---|
| `pending` | closed, waiting for Hedera | grey / spinner |
| `retrying` | Hedera unreachable, queued in the outbox (nothing is lost) | amber |
| `anchored` | fingerprint on Hedera | green + link |
| `flagged` | settlement mismatch: **never anchored** as a settlement | red |
| `unmetered` | flow below the YF-S201 range in the period: energy not trusted, **never anchored**, not a mismatch (no alert) | grey, "unmetered" |
| `warming_up` | a board was in `boot_safe` (just started, no setpoint yet): not a metering result, **never anchored**, no alert | grey, "warming up" |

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
    "e_received_kwh": 0.002875,
    "e_sent_kwh": 0.003043,
    "expected_loss_pct": 5.0,
    "id": "pipe_12:1794821880",
    "kind": "physical",
    "lambda": null,
    "loss_pct": 5.5298,
    "margin_pct": 5.0,
    "period_end": 1794821940,
    "period_start": 1794821880,
    "pipe": "pipe_12",
    "reason": null,
    "received": {"below_range": 0, "kwh": 0.002875, "meter": "meter_in_2", "n": 12, "raw_digest": "fbae6c86ef5e6d67c84fc773c1274b4578bfb0ca8845277818d1b0894782d794", "seq_first": 14999, "seq_last": 15109, "site": "site2", "source": "measured"},
    "sent": {"below_range": 0, "kwh": 0.003043, "meter": "meter_out_1", "n": 12, "raw_digest": "4f8da1f07d82cf380ffdb2de6c301cd125568a048471cc46eaf20aacd7f7fbc3", "seq_first": 17369, "seq_last": 17479, "site": "site1", "source": "measured"},
    "status": "ok",
    "tolerance_pct": 10.0,
    "type": "settlement",
    "v": 2
  },
  "sha256": "b2e8633cad362dea5967148b1bf37c6019cd8672d7a8b2a8d4222b71e6d4fdb0",
  "state": "pending"
}
```
* Energy from each side's **signed** meter: Q = ṁ·c_p·(T_supply − T_return), integrated
  over the period. `loss_pct = (sent − received) / sent × 100`.
* `status: "ok"` if `−margin_pct ≤ loss_pct ≤ tolerance_pct`, else `"mismatch"` with a
  `reason`, e.g. site1 over-claiming:
  `"e_sent_kwh": 0.003752, "e_received_kwh": 0.002865, "loss_pct": 23.655268, "status": "mismatch", "reason": "loss 23.7 % outside [-5.0, 10.0] %"` and `"state": "flagged"`.
* `status: "unmetered"` (settlement v2, contract v4) if either meter signed a reading
  below its flowmeter's range (`flow_range_min`, YF-S201 1.0 L/min: pump off or duty
  below 0.5): `sent.below_range` / `received.below_range` count them, `reason` says
  which, `loss_pct` is informative only, `"state": "unmetered"`. Not compared, not
  anchored, no alert: show the period as "unmetered", never as ok or mismatch.
* `status: "warming_up"`: a board of either end was in `boot_safe` in the period (start-up,
  before the first setpoint). Takes precedence over `unmetered`/`mismatch`: boot-safe
  pumps (0.3 = 0.6 L/min) are below the flowmeter range by design. Never anchored.
* `lambda`: ADMM price, `null` until ADMM runs.
* **Twin**: `argonauts.site3.settlement_sim` carries the same JSON with
  `"type": "settlement_sim"`, `"kind": "virtual"`, `"pipe": "pipe_13"`,
  `received.site = "site3"`, `received.source = "simulated"`. It never appears on
  site1/site2 subjects. Show it apart (e.g. "twin view") and **never add it to real totals**.

## 8. Alerts

`argonauts.site1.alert` and `argonauts.site2.alert`: settlement mismatch
```json
{
  "type": "settlement_mismatch",
  "severity": "critical",
  "settlement": "pipe_12:1794821940",
  "settlement_type": "settlement",
  "pipe": "pipe_12",
  "from": "site1",
  "to": "site2",
  "period_start": 1794821940,
  "e_sent_kwh": 0.003752,
  "e_received_kwh": 0.002865,
  "loss_pct": 23.655268,
  "tolerance_pct": 10.0,
  "reason": "loss 23.7 % outside [-5.0, 10.0] %",
  "ts": 1794822010404
}
```
For the twin (`settlement_sim`) the same alert comes on `argonauts.site3.alert` with
`"severity": "info"`.

`argonauts.site1.alert` **and** `argonauts.site3.alert`: twin vs reality
```json
{
  "type": "twin_divergence",
  "state": "raised",
  "severity": "warning",
  "site": "site1",
  "machine": "tank_hot_1",
  "twin_site": "site3",
  "twin": "twin_tank_hot_1",
  "variable": "T_top",
  "unit": "degC",
  "measured": 53.436,
  "simulated": 58.018,
  "diff": 4.582,
  "threshold": 2.0,
  "ts": 1794822013992
}
```
One `"raised"` when |twin − measured| goes above the threshold of the variable's unit
(2 °C, 25 W, 0.3 L/min, 0.1 for `duty`; `bool` variables are not compared),
one `"cleared"` (`"severity": "info"`) when it is back. Not repeated every 5 s: keep the
state per (`twin`, `variable`).

`argonauts.site1.alert` **and** `argonauts.site3.alert`: slow twin drift (CUSUM), a residual
that stays **under** the divergence threshold but above the twin's normal error
```json
{
  "type": "twin_drift",
  "state": "raised",
  "severity": "warning",
  "site": "site1",
  "machine": "tank_hot_1",
  "twin_site": "site3",
  "twin": "twin_tank_hot_1",
  "variable": "T_top",
  "unit": "degC",
  "measured": 46.912,
  "simulated": 48.633,
  "diff": 1.721,
  "threshold": 12.0,
  "ts": 1794882100512,
  "cusum": 12.33,
  "margin": 1.0
}
```
Safety trip (`argonauts.site1.alert`): node 1's STM32 latched mode `safe`
```json
{"type": "safety_trip", "state": "raised", "severity": "critical", "site": "site1", "device": "esp32-01",
 "reason": "leak", "mode": "safe", "ts": 1794821945000}
```
`reason`: `"leak"` | `"overheat"` (the heartbeat's `trip`; `"unknown"` if a board sent none).
Once when the node enters `safe` (`"critical"`), once `"cleared"` (`"severity": "info"`,
`mode` = the mode it reports after the manual reset, usually `"boot_safe"`). Show it red,
with the reason; it stays active until `"cleared"`.

Twin drift, per variable, one step per twin reading (5 s):
`cusum ← min(1.5·threshold, max(0, cusum + min(|diff|, divergence threshold) − margin))`;
`"raised"` when `cusum > threshold`, `"cleared"` (`"severity": "info"`) when `cusum < threshold / 2`.
Here `threshold` is the CUSUM threshold (unit × samples), not the divergence threshold; `margin`
and `threshold` per unit come from the twin site's `drift_cusum` in `site.json` (°C: 1.0 / 12,
W: 12.5 / 150, L/min: 0.15 / 1.8, ratio: 0.05 / 0.6). A residual exactly at the divergence
threshold is flagged in 60 s, one at 75 % of it in 2 min, one under the margin never (why:
`docs/models.md` §4). The dashboard draws the same CUSUM from the verified values.

## 9. Security rejects

`argonauts.site1.security.reject`
```json
{"kid": "esp32-01", "subject": "argonauts.site1.heater_1.telemetry", "reason": "replay", "ts": 1794821938545}
```
`reason`: `malformed`, `unknown_kid`, `bad_sig`, `kid_mismatch`, `machine_not_allowed`,
`subject_mismatch`, `source_mismatch` (e.g. the twin claiming "measured"), `bad_values`
(a variable not in the machine's type, a number where a `bool` is expected or the
reverse, `duty` outside 0..1), `replay`, `clock_skew`, `late`. `kid` may be `null` for unreadable packets.

## 10. Setpoints (planner → keeper → board)

```
planner (MPC / fixed schedule) ─setpoint_request─► setpoint keeper ─setpoint (now + every 10 s)─► ESP32 ─UART─► STM32
  NATS user `planner`                               `python -m argogw.keeper`, NATS user `controller`
```

The dashboard sees both (read-only). Show per actuator: requested vs applied duty
(`setpoint.value` vs the machine's telemetry `duty`), `plan_id`, and how long the plan
stays valid (`valid_until`).

`argonauts.site1.heater_1.setpoint_request` (from the planner):
```json
{"value": 0.72, "ttl_s": 900, "ts": 1794822201074, "plan_id": "demo-plan-104320"}
```
`value` duty 0..1 (required); `ttl_s` ≤ 900 (default 900); `ts` ms; `plan_id` ≤ 64 chars.
Only `heater_1`, `pump_1`, `chiller_1`, `pump_2` (NATS enforces it).

Reply to a `request()` (the planner only):
```json
{"ok": true, "machine": "heater_1", "value": 0.72, "setpoint_id": 17, "valid_until": 1794823113257}
```
or `{"ok": false, "reason": "out_of_range", "detail": "value 1.2 outside 0..1"}`. Reasons:
`unknown_machine`, `wrong_site`, `twin_machine`, `not_an_actuator`, `malformed`,
`bad_var`, `bad_value`, `out_of_range`, `bad_ttl`, `expired`, `clock_skew`.

`argonauts.site1.heater_1.setpoint` (from the keeper; the ESP32 turns it into the UART
setpoint frame, `docs/uart.md` §5):
```json
{"v": 1, "machine": "heater_1", "var": "duty", "value": 0.72, "ttl_s": 60, "setpoint_id": 9, "plan_id": "demo-plan-103820", "valid_until": 1794822800891, "mirror_of": null, "ts": 1794821941456}
```
* Sent at once when the value changes, then **every 10 s** with the same `setpoint_id`
  (keep-alive). `ttl_s` 60 = the STM32's timeout (`local_fallback` after 60 s without one).
* Sent until `valid_until`: the request's `ttl_s`, at most **15 min** after the planner's
  last request (`control.setpoint_request_stale_s`). Then the keeper stops and the board
  falls back to its schedule on purpose instead of following a stale plan.
* `mirror_of`: `null` for a real machine. The twin gets the same setpoint
  (`argonauts.site3.twin_heater_1.setpoint`, `"mirror_of": "heater_1"`): show it in the twin view only.

**Options compared by the MPC (optional, for the overview).** The dashboard reads the planner's log
(`gateway/data/demo/planner.log`). If, after its `plan ... duties ...` line, the planner logs the
options it compared with their cost, the overview draws one bar per option, the chosen one
highlighted ("coût plus bas = meilleur"):
```
2026-11-17 10:30:32,415 INFO    edge_ai.planner: options {'pompes 40 %': 1.92, 'pompes 60 %': 1.31} chosen 'pompes 60 %'
```
Until then it shows "en attente des données du planificateur" (edge_ai does not log them today).

## 11. Checklist for the dashboard

- 3 site tiles (`site3` visibly marked as *digital twin*), machines online/offline from `.status`,
  and the node's control **mode** badge (`remote` / `local_fallback` / `boot_safe` / `safe`, §4) on site1 and site2;
  `safe` = red badge with the reason (`trip`) and the `safety_trip` alert.
- The 24 h simulation panel (`edge_ai/results/2026-11-16_v4/summary.json`, MPC vs fixed plan) is
  labelled **simulation, not a measurement** and never mixed with live values or totals.
- Pipe `pipe_12`: last settlement (`e_sent_kwh`, `e_received_kwh`, `loss_pct`, status colour).
- Twin vs reality: plot twin and measured telemetry of each `twin_of` pair; show `twin_divergence` and
  `twin_drift` alerts (with the CUSUM curve and its threshold).
- Live values from `*.verified` only (raw `*.telemetry` is not readable by the dashboard user).
- Units from `docs/variables.md` / `machine_types`; mark `Q_drive`, `Q_cold`, `COP_used` and `P_pump` as estimated; `T_amb` per site.
- `Q_cold` labelled "emulated absorption chiller (software COP law)", with the Peltier's own `P_peltier` next to it, never one as the cause of the other.
- Setpoints (§10): requested vs applied duty per actuator, `plan_id`, plan valid until; amber when a node is in `local_fallback`.
- `cutoff_tripped` as a safety status light (the KSD301 thermostat cuts the heater by itself).
- Pump 1 flow = `meter_out_1.flow` (shared sensor); pump 2 flow "n/a" (no flowmeter).
- Proof panel: latest batch per site + latest settlement, `state` colours, HashScan links.
- Alerts list (`.alert`) and a security feed (`.security.reject`).
- Never mix `settlement_sim` / twin data into real totals.
