# Machine variables (for Haffouz, Ons and Youssef Atig)

The single list of what every machine sends, in which unit, and who uses it. It follows
Haffouz's proposal (`docs/design/07_machine_variables_proposal.md`) plus the team
additions (duty, cutoff, ambient, pipe meters, estimated `Q_cold`).

**Source of truth: `contract/site.example.json` → `machine_types`.** This page explains
it; `gateway/tests/test_variables_doc.py` fails if a name, unit, kind or 5 s value here
differs from the contract. Change the contract first (PR + team ping), then this page.

## How to read the tables

* **Unit**: the contract token (shown as): `degC` (°C), `W`, `L/min`, `ratio` (0..1 or a
  plain number like a COP), `bool` (JSON `true` / `false`), `m3` (m³), `W/K`,
  `J/(kg*K)`, `kg/L`. No other unit is accepted.
* **Kind**: `measured` = a sensor (or the STM32's own actuator command, for `duty`);
  `estimated` = computed from other values (`formula`), not sensed: show it as such;
  `status` = a digital state bit (`bool`) for logging and alerts, never an interlock.
* **5 s value** (`agg` in the contract): how the ESP32 turns the STM32's 1 Hz samples
  into the one value it signs per 5 s window. `mean` = mean of the valid samples
  (temperatures, powers, flows); `last` = last valid sample (`duty`: the command in force
  at the end of the window); `any` = `true` if it was `true` at any sample
  (`cutoff_tripped`: a trip seen once is reported); `formula` = not sampled, computed by
  the ESP32 at the end of the window from the values it signs in that window (chiller
  `Q_drive`, `COP_used`, `Q_cold`). No valid sample in the window → `null`. Reference
  code: `security/argosec/window.py`.
* **Optional**: may be `null` or missing in every reading (no sensor yet). Nothing may
  depend on it: no settlement, alert or check is ever blocked by an optional variable.
* **Shared sensor**: one physical sensor behind two variables (`shared_sensor` in
  `site.json`). It is signed **once**, by the machine that owns the sensor; the other
  machine never sends it, and its record copies those readings and lists them under
  `"shared"`, so it is never presented as two independent measurements.
* **Produced by**: on the real nodes the **STM32** reads every sensor at 1 Hz and sends
  it over UART ([`docs/uart.md`](uart.md)); the **ESP32** sends one signed packet per
  machine every 5 s. On node 3 (twin) the **ESP32-S3 model** produces every value,
  signed with `"source": "simulated"`. Sensor parts are the ones in
  `docs/handover/04_hardware.md` and are *to confirm with Haffouz*.
* **Used by**: `records` = gateway period records (avg/min/max, and kWh for every `W`
  variable), anchored on Hedera. `settlement` = pipe energy E_sent vs E_received.
  `twin` = twin-divergence alerts (site3 vs site1/site2, threshold per unit).
  `RLS` / `MPC` / `PdM` = Haffouz's estimator, controller, predictive maintenance.
  `KPI` = Ons's KPI formulas. `dashboard` = Youssef Atig (every variable is shown).
* Every reading the gateway receives is checked against these tables: an unknown name,
  a number where `bool` is expected (or the reverse), or `duty` outside 0..1 is
  rejected as `bad_values` and never enters a record. A missing sensor is sent as
  `null`; a machine may send only some of its variables.

| Machine type | Instances (site) | Signed by |
|---|---|---|
| `heater` | `heater_1` (site1), `twin_heater_1` (site3) | esp32-01, esp32-03 |
| `tank` / `hot_stratified` | `tank_hot_1` (site1), `twin_tank_hot_1` (site3) | esp32-01, esp32-03 |
| `tank` / `cold_mixed` | `tank_cold_1` (site2), `twin_tank_cold_1` (site3) | esp32-02, esp32-03 |
| `pump` | `pump_1` (site1), `pump_2` (site2) | esp32-01, esp32-02 |
| `chiller` | `chiller_1` (site2), `twin_chiller_1` (site3) | esp32-02, esp32-03 |
| `pipe_meter` | `meter_out_1` (site1, pipe outlet), `meter_in_2` (site2, pipe inlet), `meter_in_3` (site3, virtual) | esp32-01, esp32-02, esp32-03 |
| `ambient` | `ambient_1`, `ambient_2`, `ambient_3` (one per site) | esp32-01, esp32-02, esp32-03 |

## `heater`: 12 V heating element (CHP heat stand-in)

Pure input → output, no internal state of its own.

| Variable | Unit | Kind | 5 s value | Produced by | Used by |
|---|---|---|---|---|---|
| `P_heater` | `W` | measured | mean | STM32: power sensor on the heater supply (INA219/INA226) | records (kWh of electricity), RLS (tank energy balance), KPI, twin, dashboard |
| `duty` | `ratio` | measured | last | STM32: its own PWM command, 0..1; **forced to 0 while `cutoff_tripped`**, whatever the setpoint | MPC (actuator state), twin, dashboard |
| `cutoff_tripped` | `bool` | status | any | STM32: GPIO on the line after the KSD301 thermostat, debounced in firmware (a few ms) | logging and alerts only: dashboard safety indicator, MPC (heater unavailable), records (fraction of the period tripped) |

**Safety:** the KSD301 60 °C thermostat is a **hard interlock** in series with the heater
power: it cuts the heater by itself, without software. `cutoff_tripped` only *reports*
it. No firmware, gateway or controller logic may use this GPIO to enforce the cutoff.
On top of that (not instead), while the GPIO reads tripped the STM32 holds the heater
PWM at 0 whatever the setpoint, so the heater does not restart at full duty when the
thermostat closes again; it answers a heater setpoint with ack status 2 (interlock).

Parameters (not live): `P_nominal` W (datasheet), `T_out_nominal` °C (design),
`T_max` °C (datasheet; rule `T_out_nominal <= T_max`), `duty_boot_safe` ratio = **0**
(design: no heat before the first setpoint).

## `tank` / `hot_stratified`: hot buffer tank (node 1)

Hot water rises: three layers are the minimum to tell a real gradient from a mixed
tank (the older handover said 4 sensors; the team chose **3**).

| Variable | Unit | Kind | 5 s value | Produced by | Used by |
|---|---|---|---|---|---|
| `T_top` | `degC` | measured | mean | STM32: temperature sensor at the top (DS18B20 on 1-wire) | MPC (usable heat / SOC), RLS (UA_loss), twin, dashboard |
| `T_mid` | `degC` | measured | mean | STM32: sensor at mid height | MPC (SOC, gradient shape), RLS, twin, dashboard |
| `T_bot` | `degC` | measured | mean | STM32: sensor at the bottom (cold inflow) | MPC (SOC), RLS, twin, dashboard |

Parameters: `volume_m3` m³ (datasheet), `UA_loss` W/K (**estimated_by: rls**, the value
in site.json is the prior), `T_in_min`, `T_out_nominal` °C (design), `T_max` °C
(datasheet). `T_out_nominal` is what the type-check compares with the chiller's
`T_drive_min` across `pipe_12`.

## `tank` / `cold_mixed`: cold tank (node 2)

Small and stirred by the Peltier loop: no gradient worth measuring, one temperature.

| Variable | Unit | Kind | 5 s value | Produced by | Used by |
|---|---|---|---|---|---|
| `T_cold` | `degC` | measured | mean | STM32: one temperature sensor in the tank | MPC (cold SOC), RLS (UA_loss, COP), twin, dashboard |

Parameters: `volume_m3` m³ (datasheet), `UA_loss` W/K (estimated_by: rls),
`T_in_max` °C (design), `T_min` °C (datasheet; rule `T_min < T_in_max`).

## `pump`: 12 V PWM circulation pump (nodes 1 and 2)

One variable for its function (flow), one for its health (power).

| Variable | Unit | Kind | 5 s value | Produced by | Used by |
|---|---|---|---|---|---|
| `flow_rate` | `L/min` | measured | mean | `pump_1`: **shared sensor** = flowmeter 1, signed as `meter_out_1.flow` (pump_1 drives pipe_12; pump_1 never sends it). `pump_2`: **no flowmeter**: overridden to *estimated, optional* (`flow_max * duty`), sent as `null` | MPC, PdM, twin, dashboard |
| `P_pump` | `W` | estimated | mean | STM32: `P_nominal * duty` (no power sensor on the pumps). **Optional**: `null` allowed, never blocking | PdM (more W for the same flow = wear or blockage), records (kWh, when present), KPI, dashboard |
| `duty` | `ratio` | measured | last | STM32: its own PWM command, 0..1 | MPC, PdM, dashboard |

Parameters: `flow_max` L/min, `P_nominal` W (datasheet), `duty_boot_safe` ratio = **0.3**
(design: water keeps moving past the sensors before the first setpoint).

**Decided (Haffouz):** the rig has exactly 2 flowmeters, one at each end of `pipe_12`.

| Variable | Physical sensor | In `site.json` |
|---|---|---|
| `meter_out_1.flow` | flowmeter 1 (site1 outlet) | measured |
| `pump_1.flow_rate` | **the same** flowmeter 1 | `"shared_sensor": {"flow_rate": "meter_out_1.flow"}` |
| `meter_in_2.flow` | flowmeter 2 (site2 inlet), a different sensor | measured; a pipe meter can never be shared |
| `pump_2.flow_rate` | none | `"variable_overrides": {"flow_rate": {"kind": "estimated", "optional": true, ...}}` |

Later upgrades are `site.json` edits only, no code change: a flowmeter on pump_1 →
delete its `shared_sensor`; one on pump_2 → delete its `variable_overrides`; a current
sensor on the pumps → set `P_pump` to `measured` (and drop `optional`/`formula`). The
cheap `P_pump` upgrade is an **INA219/INA226 current sensor on the pump driver line**
(current × known supply voltage).

## `chiller`: Peltier module emulating the absorption chiller (node 2)

The chiller is one equation: `Q_cold = COP · Q_drive`, where `Q_drive` is the heat it
receives from `pipe_12`. `T_drive` is its input side, `Q_cold` its output side.

> **`Q_cold` = emulated absorption chiller (software COP law), not the Peltier's real
> cooling.** The Peltier module is only the stand-in: its own electrical power is
> `P_peltier` (measured, e.g. 12 W at duty 0.2) and it really removes a few watts from the
> 1 L cold tank, while the emulated `Q_cold` is about 130 W (0.7 × ~190 W of `Q_drive`).
> Show `Q_cold` and `P_peltier` side by side, labelled, and never as one producing the
> other (nor `Q_cold / P_peltier` as a COP).

| Variable | Unit | Kind | 5 s value | Produced by | Used by |
|---|---|---|---|---|---|
| `T_drive` | `degC` | measured | mean | STM32: temperature of the heat arriving from `pipe_12` (drive side) | MPC (runs only if `T_drive >= T_drive_min`), twin, dashboard |
| `P_peltier` | `W` | measured | mean | STM32: power sensor on the Peltier supply: the **Peltier's own electrical power** (shown next to `Q_cold`, never as its cause) | records (kWh), KPI (electricity), twin, dashboard |
| `duty` | `ratio` | measured | last | STM32: its own PWM command, 0..1 | MPC, twin, dashboard |
| `Q_drive` | `W` | **estimated** | formula | **node 2's ESP32**, every 5 s window: `meter.flow / 60 * meter.rho * meter.c_p * (meter.T_supply - meter.T_return)` = ṁ·c_p·ΔT of `meter_in_2` (`meter` = the pipe meter on the chiller's site port, same board), from the values `meter_in_2` signs in the same window | records (kWh of heat used), KPI, RLS (COP), twin, dashboard |
| `COP_used` | `ratio` | **estimated** | formula | node 2's ESP32: `COP_nominal`, the value it used for `Q_cold` in this window, signed with it | records, RLS, dashboard |
| `Q_cold` | `W` | **estimated** | formula | node 2's ESP32: `COP_used * Q_drive` (not sensed): **emulated absorption chiller (software COP law), not the Peltier's real cooling**; next to it the Peltier's own power `P_peltier` | records (kWh of cold), KPI (cold delivered), twin, dashboard (label "emulated chiller, estimated") |

Parameters: `COP_nominal` ratio (**estimated_by: rls**, prior 0.7), `T_drive_min` °C
(datasheet; scaled to 45 °C on the rig because the thermostat caps water at 60 °C),
`T_cold_nominal` °C (design), `P_nominal` W, `T_max` °C (datasheet), `duty_boot_safe`
ratio = **0** (design: Peltier off before the first setpoint).

**Decided (§7 of `docs/uart.md`):** `Q_cold` is computed by node 2's **ESP32**, not the
STM32 (the STM32 frame has no `Q_cold` field), once per 5 s window, from `meter_in_2`'s
window values on the same board. Anyone can recompute `Q_drive` and `Q_cold` from the
signed `meter_in_2` packet of the same window and the signed `COP_used`. Missing meter
value → `Q_drive` and `Q_cold` are `null`, never guessed.

> Note for RLS: `Q_cold` is computed *from* the COP, so it cannot re-estimate the COP.
> Estimate it from the cold tank instead: cold actually produced
> (`m·c_p·dT_cold/dt + UA_loss·(T_cold − T_amb)`) / `Q_drive`. When RLS refines
> `COP_nominal`, the new value goes into `site.json` (new config hash, anchored) and the
> ESP32: windows signed after that carry the new `COP_used`; **past signed values are
> never rewritten** (each packet says which COP it used).

## `pipe_meter`: heat meter at each end of `pipe_12`

Node 1 meters what leaves (`meter_out_1`), node 2 what arrives (`meter_in_2`); the
gateway settles the two. They are **two separate physical flowmeters** (and
temperature sensors): settlement compares them, so the config check refuses a
`shared_sensor` on a pipe meter and refuses making these variables estimated or optional. `meter_in_3` is the twin's simulated inlet (virtual
`pipe_13`, `settlement_sim` only).

| Variable | Unit | Kind | 5 s value | Produced by | Used by |
|---|---|---|---|---|---|
| `flow` | `L/min` | measured | mean | STM32: turbine flowmeter at that end of the pipe | settlement (Q = flow/60 · rho · c_p · (T_supply − T_return)), twin, dashboard |
| `T_supply` | `degC` | measured | mean | STM32: temperature sensor on the hot leg | settlement, twin, dashboard |
| `T_return` | `degC` | measured | mean | STM32: temperature sensor on the return leg | settlement, twin, dashboard |

Parameters: `c_p` J/(kg*K) and `rho` kg/L (constant, water: 4186 and 1.0).

## `ambient`: room temperature (one per site)

Confirmed: exactly **one DS18B20 per node** (per site, not per machine), required on
every site. It feeds the tank loss term `UA_loss · (T − T_amb)` (hot tank with its
layer temperatures, cold tank with `T_cold`) and therefore the **RLS estimate of
`UA_loss`**, which needs `T_amb` at every step.

| Variable | Unit | Kind | 5 s value | Produced by | Used by |
|---|---|---|---|---|---|
| `T_amb` | `degC` | measured | mean | STM32: the node's DS18B20 in the air next to the tanks (site3: the ESP32-S3's own sensor or model input) | RLS (UA_loss of both tanks), MPC (loss term), KPI, dashboard |

`ambient_3` has no `twin_of`: the twin's room temperature is its own, it is not
compared with site1/site2.

## Setpoints and control mode (not variables)

Decided (§7 of `docs/uart.md`); timings in `site.json` → `control`:

* The planner (MPC or fixed schedule) decides every **5 min** (`decision_period_s` 300)
  and sends `setpoint_request`; the **setpoint keeper** republishes the current setpoint
  of every actuator (`heater`, `pump`, `chiller`: their `duty`) every **10 s**
  (`setpoint_keepalive_s`) as a keep-alive, and stops 15 min after the last request
  (`setpoint_request_stale_s` 900) so the board falls back on purpose
  (`docs/models.md`, `docs/dashboard-api.md` §10).
* The STM32 reports its **control mode** in every UART frame and the ESP32 puts it in
  every heartbeat of the node's machines (`{"mode": "remote"}`); the gateway shows it in
  `<machine>.status`:
  * `boot_safe`: after power-on, before the first valid setpoint: each actuator at its
    `duty_boot_safe` (heater 0, pumps 0.3, Peltier 0).
  * `remote`: following the controller's setpoints.
  * `local_fallback`: no valid setpoint for **60 s** (`setpoint_timeout_s`): the STM32
    runs its own local fixed schedule (not all-off). The next valid setpoint returns to
    `remote`.
* In every mode the interlocks win: `cutoff_tripped` forces heater duty 0, and the
  KSD301 cuts the heater by itself.

## Twin (site3)

`twin_heater_1`, `twin_tank_hot_1`, `twin_chiller_1`, `twin_tank_cold_1` and `meter_in_3`
have exactly the variables of the machine they mirror (`twin_of`, same type and
variant: the config check enforces it). Divergence thresholds per unit:
`degC` 2, `W` 25, `L/min` 0.3, `ratio` 0.1; `bool` is not compared.

## Renamed from site.json v2

| v2 | v3 |
|---|---|
| `heater_1.P_el`, `heater_1.T_out` | `P_heater` (+ `duty`, `cutoff_tripped`; the heater has no temperature of its own) |
| `tank_*.T_bottom` | `T_bot` (hot tank, + `T_mid`); cold tank `T_top`/`T_bottom` → one `T_cold` |
| `pump_*.flow`, `pump_*.P_el` | `flow_rate`, `P_pump` (+ `duty`); `pump_1.flow_rate` shared with `meter_out_1.flow`, `pump_2.flow_rate` optional |
| `chiller_1.T_hot_in`, `.P_el` | `T_drive`, `P_peltier` (+ `duty`, + `Q_drive`, `COP_used`, `Q_cold` estimated by the ESP32) |
| `chiller_1.T_cold_out` | removed: the cold side is `tank_cold_1.T_cold` |
| (none) | `ambient_1/2/3.T_amb` (new machines, type `ambient`) |
| type `heat_meter` | type `pipe_meter` (variables unchanged) |
