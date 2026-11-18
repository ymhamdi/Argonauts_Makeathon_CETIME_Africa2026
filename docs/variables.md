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
  `J/(kg*K)`, `kg/L`, `m/s2` (m/s², vibration), `V` (volt). No other unit is accepted.
* **Kind**: `measured` = a sensor (or the STM32's own actuator command, for `duty`);
  `estimated` = computed from other values (`formula`), not sensed: show it as such;
  `status` = a digital state bit (`bool`) for logging and alerts, never an interlock.
* **5 s value** (`agg` in the contract): how the ESP32 turns the STM32's 1 Hz samples
  into the one value it signs per 5 s window. `mean` = mean of the valid samples
  (temperatures, powers, flows, `vib_rms`, `V_teg`); `last` = last valid sample (`duty`: the command in force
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
| `teg` | `teg_1` (site1) | esp32-01 |

**Contract v4** (16 Nov, Haffouz's hardware review): 4 hot-tank layers, `T_drive` = the
pipe inlet probe (shared sensor), `P_heater` measured by an INA226, `P_peltier`
estimated by default, optional `pump_1.vib_rms` and `teg_1.V_teg`, YF-S201 flow range,
55 / 59 / 60 °C limits. Field-by-field changes: [last section](#renamed-and-added-in-v4).

**v4, rig as built (18 Nov, jury demo)**, still `"version": 4` (additive, older v4 files stay
valid): optional status bit `tank_hot_1.leak` (drip-tray leak sensor), `control.T_safe_trip`
55 °C and the STM32 mode `safe`, and the prototype's parameters: `chiller_1.P_nominal` 17 W
(TEC1-12706 on a relay, 6 V × 2.8 A), `tank_hot_1.volume_m3` 0.001 (1 L thermos),
`tank_cold_1.volume_m3` 0.00033 (33 cl can). The prototype has **no heating element**: see
[`heater`](#heater-12-v-heating-element-chp-heat-stand-in). New contract hash: tell the team
before merging.

## `heater`: 12 V heating element (CHP heat stand-in)

Pure input → output, no internal state of its own.

| Variable | Unit | Kind | 5 s value | Produced by | Used by |
|---|---|---|---|---|---|
| `P_heater` | `W` | measured | mean | STM32: **INA226** current/power sensor on the heater supply | records (kWh of electricity), RLS (tank energy balance), KPI, twin, dashboard |
| `duty` | `ratio` | measured | last | STM32: its own PWM command, 0..1; **forced to 0 while `cutoff_tripped`**, whatever the setpoint | MPC (actuator state), twin, dashboard |
| `cutoff_tripped` | `bool` | status | any | STM32: GPIO on the line after the **KSD301** thermostat (opens at `T_max` 60 °C), debounced in firmware (a few ms) | logging and alerts only: dashboard safety indicator, MPC (heater unavailable), records (fraction of the period tripped) |

**Safety:** the KSD301 60 °C thermostat is a **hard interlock** in series with the heater
power: it cuts the heater by itself, without software. `cutoff_tripped` only *reports*
it. No firmware, gateway or controller logic may use this GPIO to enforce the cutoff.
On top of that (not instead), while the GPIO reads tripped the STM32 holds the heater
PWM at 0 whatever the setpoint, so the heater does not restart at full duty when the
thermostat closes again; it answers a heater setpoint with ack status 2 (interlock).

**Three hot limits, in this order** (config check: `T_max_mpc < T_clamp < T_max`):
`control.T_max_mpc` **55 °C** = the MPC's hard bound on `T_top`; `T_clamp` **59 °C** =
the STM32 forces the heater duty to 0 from there (released at 57 °C); `T_max` **60 °C**
= the KSD301 opens by itself. On top of them, the **safety trip** `control.T_safe_trip`
**55 °C** (config check: `T_max_mpc <= T_safe_trip < T_clamp`): a `T_top` reading above it
latches the node in mode `safe` (every actuator 0) until an explicit reset. It is not a
planning bound (`T_max_mpc`) nor the heater clamp (`T_clamp`).

**Rig as built (jury prototype): virtual heater.** Node 1 is a 1 L thermos pre-filled with
hot water and has **no heating element**. `heater_1.duty` is still commanded by the planner
and signed (it lights the "heating" LED and is shown on the dashboard), but it brings no
heat: `P_heater` reads about 0 W (the INA226 sees only the LED). The tank cools (~1 K/min
while the pump runs) and is refilled between demo acts. The twin models the same (no heat
from `heater_1`), so it raises no divergence in normal operation.

Parameters (not live): `P_nominal` W (datasheet), `T_out_nominal` °C (design),
`T_max` °C (datasheet: the KSD301 cutoff; rule `T_out_nominal <= T_max`), `T_clamp` °C
(design: the STM32 clamp; rule `T_clamp < T_max`), `duty_boot_safe` ratio = **0**
(design: no heat before the first setpoint).

## `tank` / `hot_stratified`: hot buffer tank (node 1)

Hot water rises: the rig has **4 layers** sensed (contract v4, Haffouz's hardware
review; v3 had 3 with `T_mid`).

| Variable | Unit | Kind | 5 s value | Produced by | Used by |
|---|---|---|---|---|---|
| `T_top` | `degC` | measured | mean | STM32: temperature sensor at the top (DS18B20 on 1-wire); pipe_12 draws from here | MPC (usable heat / SOC, bound `T_max_mpc`), RLS (UA_loss), twin, dashboard |
| `T_upper` | `degC` | measured | mean | STM32: sensor in the upper middle | MPC (SOC, gradient shape), RLS, twin, dashboard |
| `T_lower` | `degC` | measured | mean | STM32: sensor in the lower middle | MPC (SOC, gradient shape), RLS, twin, dashboard |
| `T_bot` | `degC` | measured | mean | STM32: sensor at the bottom (return water inflow) | MPC (SOC), RLS, twin, dashboard |
| `leak` | `bool` | status | any | STM32: drip-tray leak sensor under the tank (GPIO, debounced), UART flags bit1 if fitted (`present` bit2). **Optional** (the twin and boards without it never send it) | dashboard safety indicator, records (fraction of the period wet); the STM32 itself latches mode `safe` on it (the bit only reports it) |

The prototype has one probe in the thermos (`T_tank` on the board): it is `T_top`; the
other layers read about the same in a 1 L well-mixed thermos.

Parameters: `volume_m3` m³ (0.001: the 1 L thermos, `to_measure`), `UA_loss` W/K (**estimated_by: rls**, the value
in site.json is the prior), `T_in_min`, `T_out_nominal` °C (design), `T_max` °C
(datasheet). `T_out_nominal` is what the type-check compares with the chiller's
`T_drive_min` across `pipe_12`.

## `tank` / `cold_mixed`: cold tank (node 2)

A **small insulated container on the cold loop**, stirred by the Peltier loop: no
gradient worth measuring, one temperature.

| Variable | Unit | Kind | 5 s value | Produced by | Used by |
|---|---|---|---|---|---|
| `T_cold` | `degC` | measured | mean | STM32: one temperature sensor in the tank | MPC (cold SOC), RLS (UA_loss, COP), twin, dashboard |

Parameters: `volume_m3` m³ (0.00033: the 33 cl can on the Peltier, **design**, `to_measure`), `UA_loss` W/K
(estimated_by: rls), `T_in_max` °C (design), `T_min` °C (datasheet; rule `T_min < T_in_max`).
`"to_measure": true` on a parameter = a placeholder still to be measured on the rig.

## `pump`: 12 V PWM circulation pump (nodes 1 and 2)

One variable for its function (flow), two for its health (power, vibration).

| Variable | Unit | Kind | 5 s value | Produced by | Used by |
|---|---|---|---|---|---|
| `flow_rate` | `L/min` | measured | mean | `pump_1`: **shared sensor** = flowmeter 1, signed as `meter_out_1.flow` (pump_1 drives pipe_12; pump_1 never sends it). `pump_2`: **no flowmeter**: overridden to *estimated, optional* (`flow_max * duty`), sent as `null` | MPC, PdM, twin, dashboard |
| `P_pump` | `W` | estimated | mean | STM32: `P_nominal * duty` (no power sensor on the pumps). **Optional**: `null` allowed, never blocking | PdM (more W for the same flow = wear or blockage), records (kWh, when present), KPI, dashboard |
| `duty` | `ratio` | measured | last | STM32: its own PWM command, 0..1 | MPC, PdM, dashboard |
| `vib_rms` | `m/s2` | measured | mean | STM32: ADXL345 accelerometer on the pump body, RMS over the sample. **Optional**: fitted on pump_1 only (pump_2 never sends it) | logged only: records, dashboard (PdM later); no control, alert or check depends on it |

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
| `T_drive` | `degC` | measured | mean | **Shared sensor**: the pipe inlet probe, signed once as `meter_in_2.T_supply` (same board; `chiller_1` never sends it). The STM32 forces the Peltier duty to 0 while `T_drive < T_drive_min` | MPC (runs only if `T_drive >= T_drive_min`), twin, dashboard |
| `P_peltier` | `W` | **estimated** | mean | STM32: `P_nominal * duty` by default (no power sensor yet): the **Peltier's own electrical power** (shown next to `Q_cold`, never as its cause). Switchable per instance in `site.json` | records (kWh), KPI (electricity), twin, dashboard |
| `duty` | `ratio` | measured | last | STM32: its own PWM command, 0..1 | MPC, twin, dashboard |
| `Q_drive` | `W` | **estimated** | formula | **node 2's ESP32**, every 5 s window: `meter.flow / 60 * meter.rho * meter.c_p * (meter.T_supply - meter.T_return)` = ṁ·c_p·ΔT of `meter_in_2` (`meter` = the pipe meter on the chiller's site port, same board), from the values `meter_in_2` signs in the same window | records (kWh of heat used), KPI, RLS (COP), twin, dashboard |
| `COP_used` | `ratio` | **estimated** | formula | node 2's ESP32: `COP_nominal`, the value it used for `Q_cold` in this window, signed with it | records, RLS, dashboard |
| `Q_cold` | `W` | **estimated** | formula | node 2's ESP32: `COP_used * Q_drive` (not sensed): **emulated absorption chiller (software COP law), not the Peltier's real cooling**; next to it the Peltier's own power `P_peltier` | records (kWh of cold), KPI (cold delivered), twin, dashboard (label "emulated chiller, estimated") |

**Sensors (v4):** `chiller_1.T_drive` is `"shared_sensor": {"T_drive": "meter_in_2.T_supply"}`
(the twin: `twin_chiller_1.T_drive` = `"shared_sensor": {"T_drive": "meter_in_3.T_supply"}`).
`P_peltier` is estimated by default; with a current sensor (INA226) on the Peltier supply,
set `"variable_overrides": {"P_peltier": {"kind": "measured"}}` on the instance: same
name, unit and UART field, no code change.

**Interlock:** the STM32 of node 2 forces the Peltier duty to **0 while
`T_drive < T_drive_min` (45 °C)**, released at 46 °C, and at the cold tank's `T_min`.
On the rig as built it is also off while the drive flow `meter_in_2.flow` is below
`flow_range_min` (1.0 L/min: no drive water, no chiller), so node 2 stops the Peltier by
itself when node 1 stops its pump (mode `safe`).

**Relay (rig as built):** the TEC1-12706 is switched by a relay, not PWM: a commanded
duty **≥ 0.5 closes it** (full power, `duty` reported 1.0, `P_peltier` = `P_nominal` =
17 W = 6 V × 2.8 A), below 0.5 it is open (0, 0 W). The local schedule (0.25) leaves it
open.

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
| `flow` | `L/min` | measured | mean | STM32: turbine flowmeter (YF-S201) at that end of the pipe | settlement (Q = flow/60 · rho · c_p · (T_supply − T_return)), twin, dashboard |
| `T_supply` | `degC` | measured | mean | STM32: temperature sensor on the hot leg | settlement, twin, dashboard |
| `T_return` | `degC` | measured | mean | STM32: temperature sensor on the return leg | settlement, twin, dashboard |

Parameters: `c_p` J/(kg*K) and `rho` kg/L (constant, water: 4186 and 1.0),
`flow_range_min` L/min (datasheet, YF-S201: **1.0**). A reading under `flow_range_min`
(0 included: the sensor cannot tell 0 from 0.9 L/min) is accepted and signed but
flagged `below_range` on the verified feed; a settlement period with any such reading
is **`unmetered`** (not a mismatch, never anchored). Pumps below duty 0.5 (2 L/min max)
are below the range.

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

## `teg`: thermoelectric generator on the hot tank (node 1)

Logged only: not in any energy balance, control, settlement or check.

| Variable | Unit | Kind | 5 s value | Produced by | Used by |
|---|---|---|---|---|---|
| `V_teg` | `V` | measured | mean | STM32: ADC on the TEG output (open-circuit voltage). **Optional**: `null` or absent when not fitted | records, dashboard |

No parameters. `teg_1` is the 6th machine of node 1 (`machine_idx` 5).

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
  * `safe` (node 1, code 3): the drip-tray sensor `tank_hot_1.leak` reads wet, or
    `T_top` reads above `control.T_safe_trip` (55 °C). **Latched**: every actuator of the
    node at 0 (heater, pump), setpoints refused, until an explicit reset (button / power
    cycle → `boot_safe`). It wins over `remote` and `local_fallback`. The heartbeat says
    why: `{"mode": "safe", "trip": "leak" | "overheat"}`; the gateway raises a
    `safety_trip` alert.
* In every mode the interlocks win: `cutoff_tripped` forces heater duty 0, the heater
  is clamped at `T_clamp` (59 °C), the Peltier is off while `T_drive < T_drive_min`
  (45 °C), and the KSD301 cuts the heater by itself (60 °C). The MPC itself stays under
  `control.T_max_mpc` (55 °C).

## Twin (site3)

`twin_heater_1`, `twin_tank_hot_1`, `twin_chiller_1`, `twin_tank_cold_1` and `meter_in_3`
have exactly the variables of the machine they mirror (`twin_of`, same type and
variant: the config check enforces it). Divergence thresholds per unit:
`degC` 2, `W` 25, `L/min` 0.3, `ratio` 0.1; `bool` is not compared. `twin_tank_hot_1`
has the 4 layers; `twin_chiller_1.T_drive` is its own pipe inlet `meter_in_3.T_supply`
(compared through `meter_in_3` vs `meter_in_2`). No twin for `pump_*` or `teg_1`.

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

## Renamed and added in v4

| v3 | v4 |
|---|---|
| `tank_hot_1.T_mid` (3 layers) | `T_upper`, `T_lower` (4 layers: `T_top`, `T_upper`, `T_lower`, `T_bot`); same on `twin_tank_hot_1` |
| `chiller_1.T_drive` sent by the chiller | `"shared_sensor": {"T_drive": "meter_in_2.T_supply"}`: never sent by `chiller_1`, read from the pipe inlet probe (twin: `meter_in_3.T_supply`) |
| `chiller_1.P_peltier` measured | **estimated** `P_nominal * duty` by default, `variable_overrides` → measured per instance |
| `heater_1.P_heater` (power sensor) | measured by an **INA226** (unchanged name and kind) |
| (none) | `heater.T_clamp` param 59 °C (STM32 clamp), `control.T_max_mpc` 55 °C (MPC bound); `T_max` 60 °C = KSD301 |
| (none) | `pipe_meter.flow_range_min` param 1.0 L/min (YF-S201); `below_range` on the verified feed; settlement status `unmetered` |
| (none) | `pump.vib_rms` m/s² (optional; ADXL345 on pump_1 only) |
| (none) | type `teg`, machine `teg_1` (site1, esp32-01), `V_teg` V (optional) |
| `volume_m3` source datasheet | `tank_cold_1` / `twin_tank_cold_1`: source **design**; `"to_measure": true` on both tanks' `volume_m3` |
| `"version": 3` | `"version": 4` (schema const), new units `m/s2`, `V` |
| (none) | 18 Nov, rig as built: `tank_hot_1.leak` bool status (optional, drip-tray sensor); `control.T_safe_trip` 55 °C; STM32 mode `safe` (code 3) with `trip` in the heartbeat |
| `chiller_1.P_nominal` 60 W, `tank_hot_1.volume_m3` 0.002, `tank_cold_1.volume_m3` 0.001 | 18 Nov, rig as built: 17 W (relay, 6 V × 2.8 A), 0.001 (1 L thermos), 0.00033 (33 cl can); same on the twins |
