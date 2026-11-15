# Machine variables (for Haffouz, Ons and Youssef Atig)

The single list of what every machine sends, in which unit, and who uses it. It follows
Haffouz's proposal (`docs/design/07_machine_variables_proposal.md`) plus the team
additions (duty, cutoff, ambient, pipe meters, estimated `Q_cold`).

**Source of truth: `contract/site.example.json` → `machine_types`.** This page explains
it; `gateway/tests/test_variables_doc.py` fails if a name, unit or measured/estimated tag
here differs from the contract. Change the contract first (PR + team ping), then this page.

## How to read the tables

* **Unit**: the contract token (shown as): `degC` (°C), `W`, `L/min`, `ratio` (0..1 or a
  plain number like a COP), `bool` (JSON `true` / `false`), `m3` (m³), `W/K`,
  `J/(kg*K)`, `kg/L`. No other unit is accepted.
* **Kind**: `measured` = a sensor (or the STM32's own actuator command, for `duty`);
  `estimated` = computed from other values, not sensed. Show estimated values as such.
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

| Variable | Unit | Kind | Produced by | Used by |
|---|---|---|---|---|
| `P_heater` | `W` | measured | STM32: power sensor on the heater supply (INA219/INA226) | records (kWh of electricity), RLS (tank energy balance), KPI, twin, dashboard |
| `duty` | `ratio` | measured | STM32: its own PWM command, 0..1 | MPC (actuator state), twin, dashboard |
| `cutoff_tripped` | `bool` | measured | STM32: state of the KSD301 60 °C thermostat (heater commanded on but no supply). *How it is sensed: to confirm with Haffouz* | safety alarm on the dashboard, MPC (heater unavailable), records (fraction of the period tripped) |

Parameters (not live): `P_nominal` W (datasheet), `T_out_nominal` °C (design),
`T_max` °C (datasheet; rule `T_out_nominal <= T_max`).

## `tank` / `hot_stratified`: hot buffer tank (node 1)

Hot water rises: three layers are the minimum to tell a real gradient from a mixed
tank (the older handover said 4 sensors; the team chose **3**).

| Variable | Unit | Kind | Produced by | Used by |
|---|---|---|---|---|
| `T_top` | `degC` | measured | STM32: temperature sensor at the top (DS18B20 on 1-wire) | MPC (usable heat / SOC), RLS (UA_loss), twin, dashboard |
| `T_mid` | `degC` | measured | STM32: sensor at mid height | MPC (SOC, gradient shape), RLS, twin, dashboard |
| `T_bot` | `degC` | measured | STM32: sensor at the bottom (cold inflow) | MPC (SOC), RLS, twin, dashboard |

Parameters: `volume_m3` m³ (datasheet), `UA_loss` W/K (**estimated_by: rls**, the value
in site.json is the prior), `T_in_min`, `T_out_nominal` °C (design), `T_max` °C
(datasheet). `T_out_nominal` is what the type-check compares with the chiller's
`T_drive_min` across `pipe_12`.

## `tank` / `cold_mixed`: cold tank (node 2)

Small and stirred by the Peltier loop: no gradient worth measuring, one temperature.

| Variable | Unit | Kind | Produced by | Used by |
|---|---|---|---|---|
| `T_cold` | `degC` | measured | STM32: one temperature sensor in the tank | MPC (cold SOC), RLS (UA_loss, COP), twin, dashboard |

Parameters: `volume_m3` m³ (datasheet), `UA_loss` W/K (estimated_by: rls),
`T_in_max` °C (design), `T_min` °C (datasheet; rule `T_min < T_in_max`).

## `pump`: 12 V PWM circulation pump (nodes 1 and 2)

One variable for its function (flow), one for its health (power).

| Variable | Unit | Kind | Produced by | Used by |
|---|---|---|---|---|
| `flow_rate` | `L/min` | measured | STM32: turbine flowmeter, pulses/s × calibration | MPC, PdM, twin, dashboard |
| `P_pump` | `W` | measured | STM32: power sensor on the pump supply | PdM (more W for the same flow = wear or blockage), records (kWh), KPI, dashboard |
| `duty` | `ratio` | measured | STM32: its own PWM command, 0..1 | MPC, PdM, dashboard |

Parameters: `flow_max` L/min, `P_nominal` W (datasheet).

> To confirm (hardware): the parts list has 2 flowmeters (pipe ends) and 2–3 power
> sensors (heater, Peltier). If `pump_1` drives the pipe loop, its `flow_rate` and
> `meter_out_1.flow` come from the same flowmeter (send it twice, that's fine). `P_pump`
> needs a power sensor per pump, or send `null` until there is one.

## `chiller`: Peltier module emulating the absorption chiller (node 2)

The chiller is one equation: `Q_cold = COP · drive`. `T_drive` is its input side,
`Q_cold` its output side.

| Variable | Unit | Kind | Produced by | Used by |
|---|---|---|---|---|
| `T_drive` | `degC` | measured | STM32: temperature of the heat arriving from `pipe_12` (drive side) | MPC (runs only if `T_drive >= T_drive_min`), twin, dashboard |
| `P_peltier` | `W` | measured | STM32: power sensor on the Peltier supply | records (kWh), KPI, RLS (COP), twin, dashboard |
| `duty` | `ratio` | measured | STM32: its own PWM command, 0..1 | MPC, twin, dashboard |
| `Q_cold` | `W` | **estimated** | STM32 firmware: `COP_nominal * P_peltier` (not sensed) | records (kWh of cold), KPI (cold delivered), twin, dashboard (label "estimated") |

Parameters: `COP_nominal` ratio (**estimated_by: rls**, prior 0.7), `T_drive_min` °C
(datasheet; scaled to 45 °C on the rig because the thermostat caps water at 60 °C),
`T_cold_nominal` °C (design), `P_nominal` W, `T_max` °C (datasheet).

> Note for RLS: `Q_cold` is computed *from* `COP_nominal`, so it cannot be used to
> re-estimate the COP. Estimate COP from the cold tank instead
> (`m·c_p·dT_cold/dt + UA_loss·(T_cold − T_amb)` vs `P_peltier`).

## `pipe_meter`: heat meter at each end of `pipe_12`

Node 1 meters what leaves (`meter_out_1`), node 2 what arrives (`meter_in_2`); the
gateway settles the two. `meter_in_3` is the twin's simulated inlet (virtual
`pipe_13`, `settlement_sim` only).

| Variable | Unit | Kind | Produced by | Used by |
|---|---|---|---|---|
| `flow` | `L/min` | measured | STM32: turbine flowmeter at that end of the pipe | settlement (Q = flow/60 · rho · c_p · (T_supply − T_return)), twin, dashboard |
| `T_supply` | `degC` | measured | STM32: temperature sensor on the hot leg | settlement, twin, dashboard |
| `T_return` | `degC` | measured | STM32: temperature sensor on the return leg | settlement, twin, dashboard |

Parameters: `c_p` J/(kg*K) and `rho` kg/L (constant, water: 4186 and 1.0).

## `ambient`: room temperature (one per site)

Input of every heat-loss model (`UA_loss · (T − T_amb)`).

| Variable | Unit | Kind | Produced by | Used by |
|---|---|---|---|---|
| `T_amb` | `degC` | measured | STM32: one temperature sensor in the air next to the node (site3: the ESP32-S3's own sensor or model input) | RLS (UA_loss of both tanks), MPC, KPI, dashboard |

`ambient_3` has no `twin_of`: the twin's room temperature is its own, it is not
compared with site1/site2.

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
| `pump_*.flow`, `pump_*.P_el` | `flow_rate`, `P_pump` (+ `duty`) |
| `chiller_1.T_hot_in`, `.P_el` | `T_drive`, `P_peltier` (+ `duty`, + `Q_cold` estimated) |
| `chiller_1.T_cold_out` | removed: the cold side is `tank_cold_1.T_cold` |
| (none) | `ambient_1/2/3.T_amb` (new machines, type `ambient`) |
| type `heat_meter` | type `pipe_meter` (variables unchanged) |
