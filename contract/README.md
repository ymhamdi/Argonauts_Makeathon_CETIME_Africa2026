# contract/ — shared interfaces (NEEDS TEAM REVIEW)

This folder is the agreement between firmware, gateway (trust layer), control and
dashboard. Anything here changes for everybody: **open a PR and ping the team before
editing.** Owner of the draft: trust layer (`mayssam/multi-node`). Section B2 of the
handover ("Final decisions") wins over anything older.

| File | What |
|---|---|
| `site.example.json` | The 3-node Makeathon deployment (**v4**, 16 Nov: Haffouz's hardware review; **18 Nov: the rig as built**, see below): machine types (variables + parameters, with units), sites, machines, the ESP32 that signs each machine, pipes. **Passes** the config check. The single canonical format. |
| `site.invalid.example.json` | Demo 5: `chiller_1` needs a 75 °C drive (`T_drive_min`) but `pipe_12` delivers 55 °C from `tank_hot_1`. **Fails**. |
| `site.invalid-pipe.example.json` | Virtual `pipe_13` carries heat into a *cold* port of site3 (`site3.in_cold`). **Fails** (carrier mismatch). |
| `site.invalid-units.example.json` | `tank_hot_1.volume_m3` given in `L/min`. **Fails** (units are part of the contract). |
| `site.schema.json` | JSON Schema (structure). Semantic rules: `security/argosec/siteconfig.py`. |
| `legacy/site.v3.json` | The v3 contract as anchored until 16 Nov (hash `cc233aa5…`), kept only to audit older periods: `python security/verify.py --site contract/legacy/site.v3.json --to <v4 start>`. Never run a gateway on it. |
| `envelope.schema.json` | Signed message envelope + body. |

**18 Nov, the rig as built (jury demo), one grouped change, still `"version": 4`** (additive:
a v4 file without these stays valid). **New contract hash: tell the team before merging.**

* `tank` / `hot_stratified`: optional status variable `leak` (bool, agg `any`): the drip-tray
  leak sensor under the thermos (GPIO). Optional: the twin and boards without it never send it.
* `control.T_safe_trip` = 55 °C (optional key): the STM32 of the hot tank's node latches the
  new mode **`safe`** (code 3) when `T_top` reads above it or the leak sensor reads wet: every
  actuator of the node at 0, setpoints refused, until an explicit reset. Config check:
  `T_max_mpc <= T_safe_trip < T_clamp` of every heater. Distinct from `T_max_mpc` (planning
  bound) and `T_clamp` (heater clamp, 59 °C).
* Heartbeat: `{"mode": "safe", "trip": "leak" | "overheat"}` (`trip` only with mode safe);
  status: `trip` in mode safe; alert **`safety_trip`** (§10).
* Prototype parameters: `chiller_1.P_nominal` **17 W** (TEC1-12706 on a relay, 6 V × 2.8 A),
  `tank_hot_1.volume_m3` **0.001** (1 L thermos), `tank_cold_1.volume_m3` **0.00033** (33 cl
  can); same values on the twins. The prototype has no heating element (`heater_1` is
  commanded and signed, it lights an LED, it adds no heat: `docs/variables.md`).

The exact JSON the dashboard receives, with examples: [`docs/dashboard-api.md`](../docs/dashboard-api.md).
Every variable per machine, with unit, measured/estimated, producer and users:
[`docs/variables.md`](../docs/variables.md). Proposed STM32 ↔ ESP32 UART frames: [`docs/uart.md`](../docs/uart.md).

## 1. The three nodes

| Site | Source | Hardware | Device (kid) | Machines |
|---|---|---|---|---|
| `site1` | `measured` | STM32 + ESP32 | `esp32-01` | `heater_1`, `tank_hot_1`, `pump_1`, `meter_out_1` (pipe outlet meter), `ambient_1`, `teg_1` (logged only) |
| `site2` | `measured` | STM32 + ESP32 | `esp32-02` | `chiller_1` (Peltier emulating an absorption chiller), `tank_cold_1`, `pump_2`, `meter_in_2` (pipe inlet meter), `ambient_2` |
| `site3` | `simulated` | ESP32-S3, wireless only, no pipe | `esp32-03` | `twin_heater_1`, `twin_tank_hot_1`, `twin_chiller_1`, `twin_tank_cold_1`, `meter_in_3` (each `twin_of` a real machine), `ambient_3` |

Pipes (between sites, declared in `site.json`):

| Pipe | From → to | Carrier | Kind | Settles as |
|---|---|---|---|---|
| `pipe_12` | `site1.out` (meter `meter_out_1`) → `site2.in` (meter `meter_in_2`) | heat | physical | `settlement` |
| `pipe_13` | `site1.out` → `site3.in` (meter `meter_in_3`) | heat | virtual (no water, for ADMM later) | `settlement_sim` only |

Rules enforced by the config check (`python -m argogw.config_check --no-anchor <file>`;
without `--no-anchor` it also anchors the file's hash on Hedera): machine ids unique
across sites; **one kid = one site**; one `ambient` machine per site; links stay inside a
site; ports name a machine + `pipe_meter` of their own site; a pipe's carrier equals both
ports' carrier; temperatures compatible across links and pipes (`T_out ≥ T_in_min`,
`≤ T_in_max` for cold, all taken from parameters); `physical` pipes only between measured
sites, anything touching a simulated site is `virtual`; `twin_of` only inside simulated
sites, pointing at a measured machine of the **same type and variant**; plus the machine
type rules of §1b.

## 1b. Machine types, variables, units (v4)

`machine_types` holds one **template** per kind of machine; a machine instance only says
which type (and variant) it is, which board signs it, and its parameter values:

```json
"machine_types": {"tank": {
   "params": {"volume_m3": {"unit": "m3", "required": true, "exclusive_min": 0}, "UA_loss": {"unit": "W/K", ...}},
   "variants": {"hot_stratified": {
       "inputs": [{"carrier": "heat", "T_in_min": "T_in_min"}], "outputs": [{"carrier": "heat", "T_out": "T_out_nominal"}],
       "params": {"T_in_min": {"unit": "degC"}, "T_out_nominal": {"unit": "degC"}, "T_max": {"unit": "degC"}},
       "rules": [["T_in_min", "<", "T_max"], ["T_out_nominal", "<=", "T_max"]],
       "variables": [{"name": "T_top", "unit": "degC", "kind": "measured"}, {"name": "T_upper", ...},
                     {"name": "T_lower", ...}, {"name": "T_bot", ...}]}}}},
"sites": [{"machines": [{"id": "tank_hot_1", "type": "tank", "variant": "hot_stratified", "device": "esp32-01",
   "params": {"volume_m3": {"value": 0.002, "unit": "m3", "source": "datasheet", "to_measure": true},
              "UA_loss": {"value": 0.5, "unit": "W/K", "estimated_by": "rls"}, ...}}]}]
```

| Type | Variables (live, signed) | Parameters (not live) |
|---|---|---|
| `heater` | `P_heater` W (INA226), `duty` 0..1, `cutoff_tripped` bool (**status**: GPIO after the KSD301; the thermostat itself is the interlock) | `P_nominal` W, `T_out_nominal` °C, `T_max` °C (KSD301 cutoff, 60), `T_clamp` °C (STM32 clamp, 59), `duty_boot_safe` 0 |
| `tank` / `hot_stratified` | `T_top`, `T_upper`, `T_lower`, `T_bot` °C | `volume_m3` m³, `UA_loss` W/K, `T_in_min`, `T_out_nominal`, `T_max` °C |
| `tank` / `cold_mixed` | `T_cold` °C | `volume_m3` m³, `UA_loss` W/K, `T_in_max`, `T_min` °C |
| `pump` | `flow_rate` L/min, `P_pump` W (**estimated, optional**: `P_nominal * duty`, no power sensor yet), `duty` 0..1, `vib_rms` m/s² (**optional**, ADXL345 on pump_1, logged only) | `flow_max` L/min, `P_nominal` W, `duty_boot_safe` 0.3 |
| `chiller` (Peltier) | `T_drive` °C (on the rig: shared `meter_in_2.T_supply`), `P_peltier` W (**estimated** `P_nominal * duty` by default), `duty` 0..1, and computed by node 2's ESP32 (**estimated**): `Q_drive` W = ṁ·c_p·ΔT of the pipe meter on its port (`meter_in_2`), `COP_used` = `COP_nominal`, `Q_cold` W = `COP_used * Q_drive` | `COP_nominal` ratio, `T_drive_min` °C, `T_cold_nominal` °C, `P_nominal` W, `T_max` °C, `duty_boot_safe` 0 |
| `pipe_meter` | `flow` L/min, `T_supply`, `T_return` °C | `c_p` J/(kg*K), `rho` kg/L, `flow_range_min` L/min (optional; YF-S201 1.0: below it a reading is `below_range` and its settlement period `unmetered`) |
| `ambient` (one per site) | `T_amb` °C | – |
| `teg` | `V_teg` V (**optional**, logged only) | – |

* **Units** are a closed list (schema `$defs/unit`): `degC` (shown °C), `W`, `L/min`,
  `ratio` (duty 0..1, COP), `bool` (JSON `true`/`false`), `m3`, `W/K`, `J/(kg*K)`, `kg/L`,
  `m/s2` (vibration), `V`.
  Every variable and parameter declares one; an instance parameter must repeat its
  type's unit (`site.invalid-units.example.json` fails on that).
* **Variable `kind`**: `measured` (a sensor), `estimated` (computed; needs a `formula`)
  or `status` (a `bool` state bit for logging and alerts, e.g. `cutoff_tripped`; never an
  interlock). `optional: true` = may be `null` or missing in every reading; nothing may
  depend on it. `range` (e.g. duty `[0, 1]`) is enforced by the gateway on every reading.
* **`formula`**: `+ - * /` and parentheses over numbers, the machine's parameters and
  variables, and `meter.<x>` = a variable or parameter of the pipe meter on the
  machine's own site port, which must be on the same board (the chiller's `Q_drive` uses
  `meter_in_2`). No cycles. Reference evaluator: `siteconfig.evaluate_formula`.
* **`agg`** (every variable): how the ESP32 turns the STM32's 1 Hz samples into the value
  it signs per 5 s window: `mean` (temperatures, powers, flows), `last` (`duty`), `any`
  (`bool`: true if true at any sample), `formula` (estimated, computed by the ESP32 from
  the window's values: `Q_drive`, `COP_used`, `Q_cold`). Reference: `argosec/window.py`.
* **`control`** (top level): `decision_period_s` 300, `setpoint_keepalive_s` 10 (the
  setpoint keeper republishes every actuator's current setpoint), `setpoint_timeout_s` 60
  (the STM32 then runs its local schedule), `setpoint_request_stale_s` 900 (the keeper
  stops republishing a machine 15 min after its last `setpoint_request`, so a dead planner
  leads to `local_fallback` on purpose), `T_max_mpc` 55 °C (the MPC's hard bound on the
  hot tank top; checked `T_max_mpc < T_clamp < T_max` of every heater: 55 < 59 < 60),
  `T_safe_trip` 55 °C (optional: the STM32 safety trip to mode `safe` on the tank top, checked
  `T_max_mpc <= T_safe_trip < T_clamp`).
  With `duty_boot_safe` per actuator, this is the setpoint contract of `docs/uart.md` §5
  and `docs/dashboard-api.md` §10.
* **Per-instance sensors** (only `site.json` changes when the rig changes, no code):
  * `"variable_overrides": {"flow_rate": {"kind": "estimated", "optional": true, "formula": "flow_max * duty"}}`
    on `pump_2` (no flowmeter). Name and unit stay the type's.
  * `"shared_sensor": {"flow_rate": "meter_out_1.flow"}` on `pump_1`: pump_1 drives
    `pipe_12`, so its flow **is** flowmeter 1. The value is signed once, by
    `meter_out_1`; a `pump_1` packet carrying `flow_rate` is rejected (`bad_values`); the
    gateway fills `pump_1`'s record from `meter_out_1`'s readings and lists it under
    `shared`. Rules: same site and board, same unit, the source is a measured,
    non-optional, non-shared variable of another machine, and **a pipe meter never shares**
    (its `flow`/`T_supply`/`T_return` stay measured and required: settlement compares the
    two ends, each needs its own sensor).
  * `"shared_sensor": {"T_drive": "meter_in_2.T_supply"}` on `chiller_1` (v4): the drive
    temperature is the pipe inlet probe on the same board (twin: `meter_in_3.T_supply`).
  * `"variable_overrides": {"P_peltier": {"kind": "measured"}}` switches the Peltier
    power from its default estimate to a sensor (INA226), per instance.
* **Parameter provenance**: exactly one of `source` (`datasheet` | `design` | `constant`)
  or `estimated_by` (`rls`: the value is the prior, refined online by edge-ai). Optional
  `"to_measure": true` = a placeholder still to be measured on the rig (both tanks'
  `volume_m3` in v4).
* **Plausibility** (Ons's step-5 compatibility rules, now part of this one type-check):
  required parameters present, no unknown parameter, `exclusive_min`/`min`/`max`, and
  order `rules` between parameters of the same unit (`T_out_nominal <= T_max`, ...).
* Variables in `W` are integrated to kWh in records (`P_heater`, `P_pump`, `P_peltier`, `Q_drive`, `Q_cold`).

## 2. Transport

ESP32 → MQTT 3.1.1 over TLS (port 8883) → the NATS server (MQTT enabled, JetStream on).
Laptop programs use NATS (TLS, port 4222). NATS maps MQTT topics to subjects by
replacing `/` with `.`:

```
MQTT  argonauts/<site>/<machine>/telemetry   ==   NATS  argonauts.<site>.<machine>.telemetry
```

## 3. Subjects

| Subject (NATS) | Producer | Payload | Notes |
|---|---|---|---|
| `argonauts.<site>.<machine>.telemetry` | ESP32 (MQTT, QoS 1) | signed envelope (raw, unchecked) | every 5 s; read only by the gateway and `devwatch` (bring-up tools) |
| `argonauts.<site>.<machine>.verified` | gateway | the same packet after **every** check: `v`, `kid`, `site`, `machine`, `source`, `seq`, `ts`, `body` and `sig` as received, `verified: {at, gateway_version, contract_hash}` (`docs/aas-feed.md`) | per accepted telemetry packet, published before anything else; rejected packets never |
| `argonauts.<site>.<machine>.heartbeat` | ESP32 (MQTT, QoS 0/1) | signed envelope, `values: {"mode": …}` (real nodes) or `{}` (twin) | every 5 s; machine **offline after 15 s** without one |
| `argonauts.<site>.<machine>.setpoint_request` | planner (MPC / fixed schedule) | `{"value": 0.72, "ttl_s": 900, "ts": …, "plan_id": …}` (`docs/dashboard-api.md` §10) | any rate (decisions every 5 min); only the 4 real actuators |
| `argonauts.<site>.<machine>.setpoint` | setpoint keeper (`controller` user) | `{"v":1,"machine","var":"duty","value","ttl_s":60,"setpoint_id",…}` (§10 of the dashboard doc) | on a change + **republished every 10 s** (keep-alive) until 15 min after the last request; mirrored to `twin_of` machines; an ESP32 may only subscribe to its own machines' setpoints |
| `argonauts.<site>.<machine>.record` | gateway | record (§6) | measured sites only; one per machine per closed period |
| `argonauts.<site>.<machine>.status` | gateway | online/offline (§7) | on change and every 30 s |
| `argonauts.<site>.proof.status` | gateway | proof status (§8) | `kind: batch` or `kind: settlement` |
| `argonauts.<site>.settlement` | gateway | settlement (§9) | measured sites, real pipes |
| `argonauts.<site>.settlement_sim` | gateway | settlement (§9), `type: settlement_sim` | simulated sites only (twin / virtual pipes) |
| `argonauts.<site>.alert` | gateway | alert (§10) | `settlement_mismatch`, `twin_divergence`, `twin_drift`, `safety_trip` |
| `argonauts.<site>.security.reject` | gateway | reject notice (§11) | every rejected envelope |

### Who may do what (enforced by NATS, generated by `infra/gen_auth.py`)

| User | Connection | Publish | Subscribe |
|---|---|---|---|
| `esp32-01`, `esp32-02`, `esp32-03` | MQTT only | its own machines' `.telemetry`, `.heartbeat` (its own site only, no wildcards) | its own machines' `.setpoint` |
| `gateway` | NATS | per site: `*.verified` (**only** the gateway), `*.record`, `*.status`, `proof.status`, `security.reject`, `alert`, `settlement` (measured) / `settlement_sim` (simulated) | per site: `*.telemetry`, `*.heartbeat` |
| `controller` (setpoint keeper) | NATS | per site: `*.setpoint` (+ replies to requests) | per site: `*.setpoint_request` |
| `planner` (Haffouz) | NATS | **only** `setpoint_request` of `heater_1`, `pump_1`, `chiller_1`, `pump_2` | per site: `*.verified`, `*.heartbeat`, `*.record`, `*.status`, `*.setpoint`, `proof.status`, settlements, `alert`; `_INBOX.>` (replies) |
| `aas` (Ons's AAS / OPC UA adapter) | NATS | **nothing** | per site: `*.verified`, `*.record`, `proof.status`, `settlement` / `settlement_sim` |
| `dashboard` | NATS / WebSocket | **nothing** | `argonauts.>` **except** raw `*.telemetry` (denied: it reads `*.verified`) |
| `devwatch` (bring-up: `scripts/watch_devices.py`, demo checks) | NATS | **nothing** | per site: raw `*.telemetry`, `*.heartbeat`, `*.verified`, `*.status`, `security.reject` |

## 4. Signed envelope (`envelope.schema.json`)

```json
{"v":1,"kid":"esp32-01","body":"{\"device\":\"esp32-01\",\"machine\":\"heater_1\",\"seq\":42,\"ts\":1763028000123,\"source\":\"measured\",\"values\":{\"P_heater\":301.5,\"duty\":0.85,\"cutoff_tripped\":false}}","sig":"<base64>"}
```

* `body` is a **string**. `sig` = Ed25519 over the exact UTF-8 bytes of `body`
  (standard base64, padded, 64-byte signature). Never re-serialise `body`.
* `kid` must equal `body.device`; `body.machine` must equal the subject's `<machine>`,
  the subject's `<site>` must be that machine's site, and `site.json` must map that
  machine to that device (**per-kid machine binding**).
* `source` is **inside the signed body** and must equal the site's `source`:
  `measured` for site1/site2, `simulated` for the twin. The ESP32 reads it from NVS
  (provisioned per board), so a twin can never sign `measured`.
* `seq` strictly increases per device across **all** its messages (telemetry and
  heartbeats share one counter), survives reboots (NVS). Gaps are normal.
* `ts` = Unix **milliseconds**, SNTP-synced. The gateway rejects |ts − now| > 5 min.
* `values`: only variables of the machine's type (any subset), numbers for numeric
  units, `true`/`false` for `bool`, `null` for a missing sensor, within `range`, and
  never a variable that comes from a `shared_sensor` (it is sent by its own machine).
  Heartbeat: `{}` or `{"mode": "boot_safe" | "remote" | "local_fallback" | "safe"}`, the
  control mode of the node's STM32 (`docs/uart.md` §5.2), plus `"trip": "leak" | "overheat"`
  only with mode `safe` (why the STM32 latched it); nothing else (`bad_values`).

Gateway rejects (and reports on `security.reject`) with reasons:
`malformed`, `unknown_kid`, `bad_sig`, `kid_mismatch`, `machine_not_allowed`,
`subject_mismatch`, `source_mismatch`, `bad_values` (values do not fit the machine
type), `replay`, `clock_skew`, `late`.

## 5. Raw data, records, batches

* Raw 5 s readings stay on the laptop (SQLite) **with their original body + sig**.
* Every period (15 min; 1 min in dev mode, `ARGONAUTS_DEV=1`), aligned to Unix time,
  the gateway builds one **record** per machine of each **measured** site.
* All records of one site and period form one **batch** → Merkle tree → root anchored
  on Hedera. Each site has its own batch chain (`prev`).
* **Simulated data never enters real records**: twin readings are stored (signed) and
  used only for twin-divergence alerts and `settlement_sim`. The record builder refuses
  any `simulated` row, and the verifier flags one found among real data.

## 6. Record (`argonauts.<site>.<machine>.record`)

Canonical JSON (keys sorted, no spaces, floats rounded to 6 decimals):

```json
{"avg":{"P_pump":3.6,"duty":0.6,"flow_rate":1.21},"device":"esp32-01","kwh":{"P_pump":0.0009},
 "machine":"pump_1","max":{...},"min":{...},"n":180,"period_end":1763028900,
 "period_start":1763028000,"raw_digest":"<hex>","seq_first":1201,"seq_last":1560,
 "shared":{"flow_rate":"meter_out_1.flow"},"site":"site1","v":2}
```

* `kwh`: every variable with unit `W`, trapezoid rule over `ts` (no energy across gaps > 30 s).
* `bool` variables are averaged as 0/1 (fraction of samples that were `true`).
* `shared` (v2): variable → `<machine>.<variable>` whose signed readings it was computed
  from (`{}` if none). `n`, `seq_*` and `raw_digest` cover this machine's own readings;
  the shared source's readings are covered by its own record in the same batch.
* `raw_digest` = SHA-256( SHA-256(body₁) ‖ SHA-256(body₂) ‖ … ) in `seq` order.

NATS message: `{"record": <record>, "leaf": "<hex>", "batch": "site1:<start>", "index": i}`.

## 7. Status (`argonauts.<site>.<machine>.status`)

`{"machine":"heater_1","online":true,"last_seen":1763028000123,"mode":"remote","ts":1763028001000}`

`mode` = the last control mode a verified heartbeat reported (`null` if never: the
twin); a change of mode is published at once. In mode `safe` the status also carries
`"trip": "leak" | "overheat"`.

## 8. Proof status (`argonauts.<site>.proof.status`)

Batch:
```json
{"kind":"batch","site":"site1","batch":"site1:1763028000","root":"<hex>","n":5,"state":"anchored",
 "hedera":{"topic":"0.0.123","seq":17,"tx":"0.0.456@1763028901.000000000"},
 "neo4j":"written","attempts":1,"ts":1763028901500}
```
`state`: `pending` → `anchored`, or `retrying` (outbox). `neo4j`: `pending` | `written`.

Settlement (published to the sites of the pipe; `settlement_sim` only to the twin site):
```json
{"kind":"settlement","type":"settlement","id":"pipe_12:1763028000","pipe":"pipe_12","from":"site1","to":"site2",
 "status":"mismatch","mismatch":true,"state":"flagged","sha256":"<hex>","hedera":null,
 "neo4j":"written","attempts":0,"ts":1763028901500}
```
`state`: `pending` → `anchored` (status `ok`), `retrying`, or **`flagged`** (status
`mismatch`: never anchored as a settlement, flagged in Neo4j and in an alert).

## 9. Settlement (`argonauts.<site>.settlement` / `.settlement_sim`)

Per pipe and period. Each side signs its own `pipe_meter` (`flow` L/min, `T_supply`,
`T_return` °C). The gateway computes, from the **signed raw readings**,

    Q [W] = m_dot · c_p · (T_supply − T_return),   m_dot = flow/60 · rho   (meter params c_p 4186 J/(kg*K), rho 1 kg/L)

integrated over the period (trapezoid, no energy across gaps > 30 s) → `E_sent` (from
meter) and `E_received` (to meter), and `loss_pct = (E_sent − E_received) / E_sent · 100`.

`status = ok` iff `−margin ≤ loss_pct ≤ tolerance`, with `tolerance = expected_loss_pct
+ margin` unless the pipe sets `tolerance_pct`, and `margin = SETTLEMENT_MARGIN_PCT`
(default 5). Otherwise `mismatch` (e.g. site1 over-claims what it sent, or site2
claims to have received more than was sent). A meter with no readings → `mismatch`.

```json
{"settlement":{"v":1,"type":"settlement","id":"pipe_12:1763028000","pipe":"pipe_12","kind":"physical",
  "carrier":"heat","period_start":1763028000,"period_end":1763028060,
  "sent":{"site":"site1","meter":"meter_out_1","source":"measured","n":12,"seq_first":1,"seq_last":23,
          "raw_digest":"<hex>","kwh":0.0127},
  "received":{"site":"site2","meter":"meter_in_2","source":"measured","n":12,"seq_first":2,"seq_last":24,
              "raw_digest":"<hex>","kwh":0.0121},
  "e_sent_kwh":0.0127,"e_received_kwh":0.0121,"loss_pct":4.72,"expected_loss_pct":5.0,
  "tolerance_pct":10.0,"margin_pct":5.0,"status":"ok","reason":null,"lambda":null},
 "sha256":"<hex of canonical settlement>","state":"pending"}
```

`lambda` is the ADMM price, `null` until ADMM runs. Twin / virtual pipes produce the
same JSON with `"type":"settlement_sim"`, only on `argonauts.site3.settlement_sim`, and
are never mixed with real settlements (separate Hedera type, separate Neo4j label).

## 10. Alerts (`argonauts.<site>.alert`)

```json
{"type":"settlement_mismatch","severity":"critical","settlement":"pipe_12:1763028000",
 "settlement_type":"settlement","pipe":"pipe_12","from":"site1","to":"site2","period_start":1763028000,
 "e_sent_kwh":0.0165,"e_received_kwh":0.0121,"loss_pct":26.7,"tolerance_pct":10.0,
 "reason":"loss 26.7 % outside [-5.0, 10.0] %","ts":1763028066000}
```
`severity` is `info` for `settlement_sim`.

```json
{"type":"twin_divergence","state":"raised","severity":"warning","site":"site1","machine":"tank_hot_1",
 "twin_site":"site3","twin":"twin_tank_hot_1","variable":"T_top","unit":"degC",
 "measured":54.3,"simulated":57.9,"diff":3.6,"threshold":2.0,"ts":1763028001000}
```
```json
{"type":"safety_trip","state":"raised","severity":"critical","site":"site1","device":"esp32-01",
 "reason":"leak","mode":"safe","ts":1763028001000}
```
`safety_trip`: a node's STM32 reported mode `safe` in a verified heartbeat (`reason` = its
`trip`: `leak` | `overheat`, `unknown` if absent). Once per site when it enters safe
(`raised`, `critical`), once when it reports another mode after the reset (`cleared`,
`info`, `mode` = the new mode).

`twin_divergence` (and `twin_drift`, same fields + `cusum`, `margin`):
Published on the measured machine's site **and** the twin's site, once when the
difference goes above the threshold (`raised`) and once when it is back (`cleared`).
Thresholds per unit: `divergence_thresholds` of the twin site (`degC` 2, `W` 25, `L/min`
0.3, `ratio` 0.1); units without a threshold, and `bool`, are not compared. Values are
compared only when both are fresh (≤ 15 s apart).

## 11. Reject notice (`argonauts.<site>.security.reject`)

`{"kid":"esp32-03","subject":"argonauts.site3.twin_heater_1.telemetry","reason":"source_mismatch","ts":...}`

## 12. Merkle tree and Hedera messages (one topic, ≤ 1024 B per message)

* Leaf = SHA-256(`0x00` ‖ canonical record bytes); node = SHA-256(`0x01` ‖ left ‖ right).
  Leaves ordered by machine id. An odd node is **promoted** unchanged (never duplicated).
* Batch: `{"v":1,"type":"batch","site":"site1","batch":"site1:<start>","start":<s>,"end":<s>,"n":4,"root":"<hex>","prev":"<hex|null>"}`
* Settlement (status ok only): `{"v":1,"type":"settlement","id":"pipe_12:<start>","pipe":"pipe_12","start":<s>,"end":<s>,"sent_kwh":…,"received_kwh":…,"lambda":null,"sha256":"<hex>"}`
  (`"type":"settlement_sim"` for the twin).
* Config (deployment file): `{"v":1,"type":"config","kind":"site","deployment":"argonauts-makeathon","sha256":"<hex>"}`
* Key registry (one per device, at commissioning and after every key change):
  `{"v":1,"type":"config","kind":"key","kid":"esp32-01","alg":"ed25519","pubkey":"<b64>","site":"site1","source":"measured","machines":["ambient_1","heater_1",…],"date":"2026-11-13T09:29:56+00:00"}`
