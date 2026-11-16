# Proposed contract changes (edge-AI, 16 Nov 2026)

**Status: proposal for review. Nothing here has been written into
`contract/site.example.json`** (that file lives on `mayssam/multi-node`; this branch,
`haffouz/edge-ai`, does not edit it). The edge-AI code already uses these values from
`edge_ai/edge_ai/config.py`, so merging this proposal only makes the contract agree
with the code.

Base: `contract/site.example.json` version 3 on `origin/mayssam/multi-node` (`b795ab6`).

**Key name:** the team asked for `"theta_source": "assumed"`. The current file marks
provenance with `"source"` (datasheet/design/constant) or `"estimated_by": "rls"`. Below
uses `theta_source` as asked; the contract owner may prefer `"source": "assumed"` for
consistency. Either way, one key per parameter.

## 1. `chiller_1.COP_nominal`: fixed, no longer RLS-estimated (decision A1)

| | Value |
|---|---|
| Old | `"COP_nominal": {"value": 0.7, "unit": "ratio", "estimated_by": "rls"}` |
| New | `"COP_nominal": {"value": 0.7, "unit": "ratio", "theta_source": "assumed"}` |

Also update the type description in `machine_types.chiller.params.COP_nominal`
("RLS-refined, drift = degradation") → "fixed software COP law; not estimated on the rig".

**Why:** on the rig `Q_cold = COP_used · Q_drive` is emulated in software; the cold
tank is only cooled by the Peltier's few watts. A cold-tank energy balance would
therefore not measure COP_nominal. The RLS now estimates only the two `UA_loss`
values. COP estimation is still in the code behind `RLSConfig.estimate_cop` (default
`false`), for the simulator.

## 2. New `chiller_1.HX_drive_UA` (decision A3)

| | Value |
|---|---|
| Old | absent |
| New | `"HX_drive_UA": {"value": 6.5, "unit": "W/K", "theta_source": "assumed"}` |

Type addition in `machine_types.chiller.params`:
`"HX_drive_UA": {"unit": "W/K", "required": false, "exclusive_min": 0, "description": "drive heat-exchanger conductance: Q_drive = m_dot c_p (T_drive - T_sink)(1 - exp(-UA / (m_dot c_p)))"}`

**Why:** the MPC needs it to turn a planned Q_drive into a pump_1 duty and to bound
Q_drive. 6.5 W/K is the docs/models.md simulator value, not a measurement.

## 3. New `pipe_12.UA_leg` (decision A3)

| | Value |
|---|---|
| Old | `{"id": "pipe_12", ..., "expected_loss_pct": 5.0}` |
| New | `{"id": "pipe_12", ..., "expected_loss_pct": 5.0, "UA_leg": {"value": 0.19, "unit": "W/K", "theta_source": "assumed"}}` |

**Why:** a percentage loss does not say how the supply-leg temperature drop depends
on flow, and at low flow it dominates: with UA_leg = 0.19 W/K per leg the drop is
~1.8 % of (T_top − T_amb) at 0.15 L/min but ~7 % at 0.04 L/min, enough to push
T_drive under T_drive_min (seen in the closed loop). The code derives from it:
`T_drive_offset = −0.5 K` (drop at the minimum run flow) and
`min_run_flow_lpm = 0.15` (pump_1 floor while the chiller runs).

## 4. `pump_1.duty_curve`: flow from duty below the YF-S201 range (decision A5)

| | Value |
|---|---|
| Old | absent (`flow_rate` = `meter_out_1.flow` only) |
| New | `"duty_curve": {"value": [[0.0, 0.0], [1.0, 2.0]], "unit": "[ratio, L/min]", "theta_source": "assumed", "note": "TODO calibrate on rig"}` |

And on `pipe_meter` (type level): `"flow_trusted_min": {"value": 1.0, "unit": "L/min", "source": "datasheet", "description": "YF-S201: readings below are not used"}`.

**Why:** the YF-S201 only measures from 1 L/min, but pump_1 often runs at 0.15–1 L/min.
Below 1 L/min the code uses `flow = duty_curve(pump_1.duty)` and flags each sample
`flow_source = measured | duty_estimate`. `chiller_1.Q_drive` (ESP32) multiplies the
untrusted flow in that range, so the code recomputes it. Suggest the ESP32 does the
same, or publishes a `flow_valid` bit.

## 5. `tank_hot_1`: 4 layers on the rig vs 3 in the contract (decision A6)

| | Value |
|---|---|
| Old | variant `hot_stratified`: `T_top`, `T_mid`, `T_bot` |
| New (proposal) | `T_top`, `T_mid_hi`, `T_mid_lo`, `T_bot` (4 DS18B20, top → bottom) |

**Why:** the rig has 4 probes in the tank (plus one hot-water and one cold-water
probe). The code defaults to 4 (`make_site(4)`) and still runs the contract's 3
(`make_site(3)`). The names are a proposal; the hardware owner should confirm the
order and which ESP32 publishes them. Heater split for 4 layers is a placeholder
(70 % top, 15 % + 15 % middle).

## 6. Volumes marked TODO (decision A6)

| Param | Old | New |
|---|---|---|
| `tank_hot_1.volume_m3` | `0.002`, `"source": "datasheet"` | `0.002`, `"theta_source": "assumed"`, note "TODO hardware owner" |
| `tank_cold_1.volume_m3` | `0.001`, `"source": "datasheet"` | `0.001`, `"theta_source": "assumed"`, note "TODO hardware owner" |

## 7. pump_2 is the cold demand, not an actuator the planner drives (decision A2)

| | Value |
|---|---|
| Old | pump_2 listed as a `setpoint_request` target (docs/models.md) |
| New | pump_2 follows the scripted demand pattern (`docs/demand_pattern.md`); its local fallback schedule **is** that pattern. The MPC never sends a pump_2 request. |

Suggested contract text on `pump_2`: `"role": "demand_emulator", "schedule": "docs/demand_pattern.md"`.

## 8. Safety margins (decision A4): no contract change, recorded for review

- MPC hot-tank upper bound ≤ 55 °C (`T_out_nominal`), well under the STM32 59 °C
  cut and the KSD301 60 °C thermostat, which the plan never relies on.
- MPC plans the cold tank to `T_cold_nominal − 1.5 K` = 10.5 °C
  (`MPCConfig.cold_backoff_K`).
- `T_drive_min` (45 °C) < 55 °C, checked at start-up.
- MPC policy (no contract field): pump_1 keeps circulating at 0.15 L/min while the
  chiller is off. Found in the 48 h closed loop: with the pump stopped, heat stays in
  the top layer, the plan under-predicted T_top and the hot tank reached 59 °C (the
  STM32 cut took over). Cost: ~0.5 W pump power plus the pipe's standing loss.

## 9. Not in the contract, present on the rig (A6): logged, not modelled

INA226 (measured power), ADXL345 (vibration), TEG (electrical output). The rig
logger (Part C) records them raw if they are published. They need machine ids and
variable names before the estimators can use them.

## Out of scope

Site 3 (digital-twin node, `twin_*` machines, `meter_in_3`) is not modelled by the
edge-AI module.
