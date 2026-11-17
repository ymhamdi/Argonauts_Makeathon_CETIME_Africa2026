# Contract alignment: contract v4

**Single source of truth: Mayssam's contract v4**, `contract/site.example.json` on
`origin/mayssam/integration` (with Ons's `aas/` and this planner). `main` still has v3 until
the integration PR. The planner reads every name and parameter below from the contract
(`RigSpec.from_contract`) and its plant model is `security/tools/rig_model.py` (v4, 4 layers).

## What v4 changed, and what the planner does with it

| v4 (contract / simulator) | Planner (`edge_ai/`) |
|---|---|
| Hot tank `tank_hot_1`: **4 layers** `T_top`, `T_upper`, `T_lower`, `T_bot` (v3: `T_mid`, 3 layers) | Layer count from the contract, checked against rig_model's; state = 4 layers + `T_cold` |
| `control.T_max_mpc` = **55 °C**: hard bound on the hot-tank top for the MPC | Hard constraint on every predicted step (plan ≤ 54.5); read from the contract only, no fallback |
| Heater `T_clamp` 59 °C (STM32 software clamp, released 2 K lower), below the KSD301 `T_max` 60 °C | In PlantSim's STM32; the plan stays under 54.5, so never reached (24 h: max 54.33) |
| `chiller_1.T_drive` = **`meter_in_2.T_supply`** (`shared_sensor`, the pipe inlet) | T_drive read from the meter that signs it; `loop_coeffs` = pipe inlet `T_s2`, as rig_model and the STM32 |
| Peltier gate (STM32): duty 0 while `T_drive < 45 °C`, released at **46 °C** (and at `T_min` 5 / 6 °C) | **Requirement.** Step 0 checks the measured T_drive against exactly 45 (running) / 46 (to start). The plan aims 0.5 K above (45.5 / 46.5) and keeps a soft floor at 46.8 °C so the tank does not coast below the release |
| Pipe meters: `flow_range_min` **1.0 L/min** (YF-S201); below it `verified.below_range: ["flow"]` and the settlement period is *unmetered* | **Requirement.** pump_1 duties `{0, 0.6, 0.9}`; a non-zero duty must keep pipe_12 ≥ 1.1 × 1.0 L/min, checked at start-up |
| `P_peltier` kind estimated by default | Read whatever its kind |
| New `teg_1` (site1, type `teg`) | Not used by the planner |

## Validation on v4 (track 1, PlantSim in-process, 24 h, `edge_ai/results/2026-11-16_v4/`)

| | Fixed plan | MPC |
|---|---|---|
| Electricity | 5645 Wh | 4463 Wh (−21 %) |
| Time in band hot / cold | 100 % / 100 % | 100 % / 100 % |
| T_top | 53.3 to 54.0 °C | 46.7 to 54.3 °C (never below 45, never above 55) |
| Peltier cut by the STM32 (5 s windows) | 0 | 0 |
| Solve time per decision | – | median 0.55 s, max 0.87 s |

Before the planning margin and the drive floor (same simulator, 6 h): cold tank in band
11 %, Peltier cut in 97 % of the windows, T_cold up to 21.9 °C: the plan aimed exactly at
45.0 / 46.0 and the real inlet landed just under them.

## Still open (hardware facts)

- The physical cold reservoir behind `tank_cold_1` and its real volume (contract: 1 L,
  cold_mixed, one probe); measured hot-tank volume (2 L), heater rating (300 W) and pump
  flow (`flow_max` 2 L/min).
- YF-S201 below 1.0 L/min: handled by the contract (`flow_range_min`) and the pump options;
  to confirm on the rig that 0.6 × 2 L/min reads cleanly.
- Vibration: `pump.vib_rms` (m/s², ADXL345 on pump_1 only, optional, logged only) is in v4;
  the planner does not use it.

## History

- v3 (decided 2026-11-16 afternoon): 3 layers `T_top`/`T_mid`/`T_bot`, `chiller_1.T_drive`
  its own UART field, no `T_max_mpc` (the planner used a 55 °C fallback). Ons's
  `nouvelle-version` used it verbatim; her code now lives in `aas/` on `mayssam/integration`.
- Ons's earlier `origin/ons` version (4 layers, 5 L tanks, 100 W heater) was superseded by v3.
