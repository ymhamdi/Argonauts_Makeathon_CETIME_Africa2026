# edge_ai

Two layers live in this package:

1. **The planner for the live stack** (this section, added 2026-11-16 on `mhamdi/edge-ai`). It reads verified telemetry, runs Stage 1–2 estimation and an MPC in duties, and asks the setpoint keeper for heater_1, pump_1, chiller_1 and pump_2 setpoints every 300 s. It is built on contract v3 and the rig of `mayssam/multi-node`.
2. **Haffouz's original estimator + MPC** (everything below the line), built on its own synthetic rig (`sim.py`). It is kept, with its tests, but its numbers are never evidence about the stack.

## Planner for the live stack

| Module | What |
|---|---|
| `edge_ai/rig.py` | `RigSpec.from_contract()`: machine roles, variable names and parameters read from `contract/site.example.json`, with no hand-copied machine ids. `RigTheta`: contract values plus labelled priors (`settings/priors.json`). Linear model matching `security/tools/rig_model.py`: 3-layer hot tank (heater 70 % top / 30 % middle, pipe draws from the top, return into the bottom), pipe_12 and the node-2 drive exchanger (T_drive affine in T_top for a given flow), Peltier-cooled cold tank |
| `edge_ai/estimator.py` | Stage 1: Kalman filter on [T_top, T_mid, T_bot, T_cold]. Stage 2: RLS (Haffouz's `rls.RLS` core) on UA_hot, pipe-leg UA, drive-exchanger UA, cold-tank UA (+K_back) and Peltier η. COP is **not** estimated (circular, see `notes/MISMATCH_PLAN.md`). Only window pairs with steady inputs update the RLS |
| `edge_ai/rig_mpc.py` | MILP (HiGHS) in duties, one solve per pump_1 duty in `{0, 0.3, 0.6, 0.9}`, the cheapest kept. 5-min steps, 3 h horizon, step 0 in its own block and then blocks of 3. Soft bands with slack and a heavy penalty, planned 0.3 K inside the bands |
| `edge_ai/planner_core.py` | Transport-free planner: `ingest(window, t)`, `decide(t)`, JSON checkpoint. Stage 3 is pluggable: `persistence` (default) or `gru` (refused until a trained checkpoint exists; the planner never needs torch) |
| `edge_ai/planner.py` | The NATS service (user `planner`, TLS) |
| `edge_ai/harness.py` | Validation track 1, "PlantSim in-process": Mayssam's `PlantSim` imported **unmodified**, plus a labelled keeper emulation outside it |
| `settings/planner.json` | Bands, gates, horizon, pump candidates, the fixed `pump2_duty` 0.6, each with its source |
| `settings/tariff.placeholder.json` | **PLACEHOLDER, not a STEG tariff.** `tariff.flat.json` is the flat reference |

### Objective (decided at G1)

Keep both tanks in their bands at minimum electricity cost:
- **Hot band:** T_top from `T_in_min` (40 °C) to `T_max − 2` (58 °C).
- **Cold band:** T_cold from `T_min + 1` (6 °C) to `T_cold_nominal` (12 °C).

All bands are taken from the contract.

Safety rules:
- **Heater:** `cutoff_tripped` true or unknown ⇒ heater 0.
- **Chiller:** on only when T_drive is high enough (the STM32's release threshold, T_drive_min + 1, on the measured step 0; +2 K on predicted steps) and T_cold ≥ T_min + 1.
- **No solution:** nothing is sent, and the keeper and STM32 fall back as designed.

`chiller_1.Q_cold` (emulated: COP_used × Q_drive, signed by node 2's ESP32) is logged as a KPI only; it cools nothing.

### What the planner uses: measured, estimated, emulated

| Quantity | Source | Kind |
|---|---|---|
| T_top, T_mid, T_bot, T_cold, T_amb (×2), T_drive, P_heater, P_peltier, pipe-meter flow and temperatures | `*.verified` | measured |
| Q_drive | node 2's ESP32, from `meter_in_2` | estimated (used by Stage 2 for UA_drive) |
| P_pump | P_nominal × duty | estimated (cost only) |
| Q_cold | COP_used × Q_drive | **emulated**, KPI only |
| UA_leg, UA_drive, K_mix, heater split, Peltier η, K_back | `settings/priors.json` (from `rig_model.py:33-38`) | prior; refined by Stage 2 except K_mix and the heater split |

### Run

```sh
# once (repo under OneDrive: uv needs copy mode)
export UV_LINK_MODE=copy
uv venv --python 3.12 .venv
uv pip install --python .venv/Scripts/python.exe -e "./security[tools]" -e ./gateway -e "./edge_ai[test]" bcrypt pytest

# validation track 1 (no NATS, no keys): fixed plan vs MPC, 24 h simulated, ~25 min
.venv/Scripts/python.exe -m edge_ai.harness --hours 24 --theta-scale 1.3 --theta-scale 0.7 --out edge_ai/results/<date>

# live stack (needs Mayssam's dev setup: infra/.env, certs, device keys)
python scripts/demo.py start --no-planner
python scripts/demo.py sim
.venv/Scripts/python.exe -m edge_ai.planner --dry-run      # first: decide and log only
.venv/Scripts/python.exe -m edge_ai.planner                # then: send setpoint requests

# tests
cd edge_ai && ../.venv/Scripts/python.exe -m pytest -q
```

Run the commands from the repo root as shown. The JSON settings live in `edge_ai/settings/`, not `config/`: a `config/` folder would shadow `edge_ai/config.py` when the package is resolved from the repo root.

### Results

`results/2026-11-16/` ("PlantSim in-process", 24 h) holds `summary.md`, `summary.json` (with the stack commit hash and the exact command) and per-run CSV series at 60 s. **No result here comes from the live NATS stack yet** (blocked on the dev device keys), and none comes from `sim.py`.

### Open questions

- **Youssef:** the official STEG tariff. Every cost here uses the placeholder; compare with the flat-tariff column.
- **Mayssam:**
  - the dev setup (device keys) for the live NATS track;
  - whether pump_2 matters thermally on the physical rig;
  - a demand profile, if objective (b) is ever wanted.
- **Haffouz:**
  - agreement to drop the COP regression;
  - the STM32's real local fixed schedule (the simulator's `FALLBACK` is a stand-in);
  - whether the planner model should move to the STM32 later.

---

## Haffouz's original package: three-stage state estimator + heat-optimisation MPC

Hub/training-side Python module (on-device deployment is a later step). It
estimates the rig's state in three recurrent stages and feeds a receding-horizon
MPC that picks heater, chiller and pump_1 setpoints.

```
telemetry (5 s, contract names)
   │  config.Measurement.from_telemetry      ← the ONLY place that knows contract names
   ▼
Stage 1  kalman.TankKalmanFilter     x_t = [T_hot layers, T_cold layers, d_cold]
Stage 2  rls.ThermalParamEstimator   θ_t = UA_hot, UA_cold, COP   (+ a-priori residuals)
Stage 3  gru.GRUForecaster           h_t = forecast of x_t over the horizon (or Persistence)
   │  state.ThreeStageState.mpc_inputs()
   ▼
mpc.HeatMPC.solve()  →  MPCResult.setpoints(site)   every 15 min
```

## Layout

| File | What |
|---|---|
| `edge_ai/config.py` | Contract mapping (`SiteConfig`, `VarRef`), physical params, priors, noise and RLS settings, `Measurement` adapter |
| `edge_ai/thermal.py` | Grey-box RC model `C dT/dt = Q_in − Q_out − UA (T − T_amb)` with N layers per tank, exact ZOH discretisation, `stored_energy_kwh` |
| `edge_ai/kalman.py` | Stage 1: linear time-varying KF, per-row missing-data handling, Joseph update, innovation + NIS exposed |
| `edge_ai/rls.py` | Stage 2: RLS with forgetting factor λ ∈ [0.99, 0.999], windup guard, `RLSUpdate` residual records |
| `edge_ai/gru.py` | Stage 3: `Forecaster` protocol, `PersistenceForecaster`, `GRUForecaster` (PyTorch, lazy import) |
| `edge_ai/state.py` | `ThreeStageState`: runs stages 1→2→3, `snapshot()`, `mpc_inputs()`, JSON `checkpoint()`/`restore()` |
| `edge_ai/mpc.py` | `HeatMPC`: cvxpy MILP (HiGHS), or convex QP (OSQP) when the chiller schedule is fixed |
| `edge_ai/sim.py` | Synthetic "truth" rig + thermostat baseline + dataset generator |
| `tests/` | 24 tests (pytest), including an 8 h closed-loop MPC run on the synthetic rig |
| `examples/closed_loop.py` | MPC vs thermostat on the same rig, seed and tariff |

## Setup and run

```bash
cd edge_ai
uv venv --python 3.12 .venv            # or python -m venv .venv
uv pip install --python .venv/bin/python -e '.[test]'
uv pip install --python .venv/bin/python torch --index-url https://download.pytorch.org/whl/cpu   # Stage 3 only
.venv/bin/python -m pytest              # ~70 s
.venv/bin/python examples/closed_loop.py --hours 48 [--gru]
```

Dependencies: numpy, scipy, cvxpy (brings OSQP and HiGHS), plus optional torch and pytest. Nothing else.

## Design notes

**Stage 1: why a linear KF, not an EKF.** Pump_1 flow is a measured input, so for a
given sample the RC model, advection included, is linear in the state. A linear
time-varying KF (A re-discretised each step) is exact for that model, so an EKF
would add nothing. One real nonlinearity is left unmodelled: buoyancy mixing when
the bottom heater makes a lower layer hotter than the one above. The synthetic rig
includes it, and the filter absorbs it through a larger hot-tank process noise
(`q_temp_hot`, tuned on the sim; re-tune on rig data). If real data shows
persistent layer inversions, add a mixing step after the prediction (that *is*
the EKF-style extension).

**Stage 1: pump_2.** It has no flow sensor, so nothing uses its flow. Its thermal
effect on the cold tank is the augmented state `d_cold` (W, random walk), which
the KF estimates as an unknown. On the sim it tracks a 15 W load to about 2 W RMSE.

**Stage 2: regressions.** Whole-tank energy balances, where mixing and advection
cancel out:
- hot: `P_heater − C_hot·dT̄/dt = UA_hot·(T̄ − T_amb) + (1/COP)·Q_cold`. UA_hot and
  1/COP are estimated jointly because both enter linearly.
- cold: `C_cold·dT̄/dt + Q_cold = UA_cold·(T_amb − T̄)`. This updates only while
  pump_2 is known to be off. If P_pump_2 is missing, the sample is skipped.

Priors are constructor arguments (`ThetaPrior`). Every update returns
`RLSUpdate(e_prior, s_prior, …)`, and the KF returns `innovation`, `S_diag` and
`nis`, so a CUSUM/plausibility check can be added on top without touching the
estimators.

**Stage 3.** The GRU takes the decimated Stage-1 history (15-min means of `x_t`,
including `d_cold`) plus sin/cos time of day, and outputs direct multi-step
deltas from the last state. It doesn't take θ_t as input and produces no
predictive-maintenance output. Any object with `step_s`, `horizon`, `lookback`
and `predict(history, t_last)` can replace it.

**MPC: why MILP and not a QP.** "T_drive ≥ T_drive_min *whenever the chiller runs*"
is a conditional constraint. It needs an on/off binary per step (big-M), and no
convex QP can express it exactly. Everything else is linear, so the exact problem
is a small MILP (~24 binaries). The simplest solver is **HiGHS**, which already
ships with cvxpy and scipy: no new dependency, ~0.5–1.5 s per solve. When the
on/off schedule is fixed (`MPCInputs.chiller_schedule`), the problem becomes
convex and is solved with **OSQP**. Its cost matches the MILP's to within 2%
(tested). The OSQP path needed variable/objective scaling and moderate penalty
weights to converge. With `w_safety ≥ 1e3`, ADMM stalls.

MPC details:
- **Cutoff:** `cutoff_tripped` forces `P_heater = 0` over the whole horizon. An
  unknown bit is treated as tripped (`cutoff_missing_is_tripped`).
- **Drive temperature:** step 0 uses the *measured* T_drive. Later steps use the
  predicted top-layer temperature, checked at both the start and the end of each
  step.
- **Temperature bands:** soft, with heavy penalties. "Safety" ≫ "use" ≫ energy.
  `use_backoff_K` tightens the usable bands to absorb plan/model mismatch.
- **Linearisation:** pump_1 advection is linearised at the last measured flow.
  The pump_1 flow target is computed from Q_cold, COP and a nominal ΔT across the
  drive heat exchanger.
- **Pump power:** pump_1 power is *estimated* (`P_nominal · flow/flow_max`)
  because its sensor may be missing.
- **pump_2:** not a decision variable, and absent from `setpoints()`.

**How the MPC uses h_t, and why only part of it.** A forecast of tank temperatures
depends on the policy that ran while the training data was recorded. The MPC
changes that policy, so it can't use those temperature trajectories as a
prediction. It takes x_t as the initial state and uses its own RC model for the
controlled dynamics. From h_t it uses **only the `d_cold` channel**, as the
disturbance forecast (the pump_2 load the MPC can't control). The forecast
temperatures go to the dashboard/twin. Recommendation for the next iteration:
make the GRU target the exogenous signals (d_cold, T_amb, demand) explicitly.

## Synthetic validation (what the tests check)

| Check | Result on the sim |
|---|---|
| KF RMSE vs raw sensor (σ = 0.1 K) | 0.07 / 0.08 / 0.10 / 0.04 K, below raw on every layer |
| RLS from wrong priors (UA_hot 1.0→1.4, UA_cold 0.5→0.35, COP 0.7→0.6), 24 h | all within 5% (typically < 1%) |
| RLS tracking UA_hot drift (doubling in a day, λ = 0.99) | within 8% |
| d_cold (pump_2 load) estimate | ≈ 2 W RMSE on a 15 W step |
| GRU vs persistence on held-out days | lower RMSE (test) |
| MPC: cutoff, drive temperature, missing pump_2, fallback, peak shifting, MILP≈OSQP | pass |
| Closed loop 8 h (KF + RLS + MPC on the rig) | hot tank < 60 °C, cold tank within use band + 1.5 K, no chiller start below T_drive_min |

### Closed loop, 24 h, same rig/seed/TOU tariff (`examples/closed_loop.py`, peak 0.5 vs off-peak 0.1 per kWh, 10:00–16:00)

| Policy | Energy cost | Heater kWh in peak | Cold tank > 12 °C | K·h above | Worst overshoot | Mean solve |
|---|---|---|---|---|---|---|
| Thermostat baseline | 0.276 | 0.345 | 0.00 h | 0.00 | 0.00 K | – |
| MPC, persistence, back-off 0 | 0.208 (−25%) | 0.253 | 1.75 h | 0.39 | 0.94 K | 1.7 s |
| MPC, persistence, back-off 0.5 K | 0.212 (−23%) | 0.261 | 0.34 h | 0.42 | 2.46 K | 1.9 s |
| MPC, GRU, back-off 0.5 K | 0.214 (−22%) | 0.260 | 0.34 h | 0.42 | 2.46 K | 1.1 s |
| **MPC, GRU, back-off 1.0 K (default)** | 0.215 (−22%) | 0.262 | 0.28 h | 0.27 | 1.97 K | 1.1 s |

Read honestly: the cost saving is real on the sim. **But the MPC is not yet as good
as the thermostat on cold comfort.** A short ~2 K overshoot remains (~15–20 min).
The thermostat avoids it by over-cooling to 8 °C, at extra cost. On this sim, the
GRU forecast of `d_cold` gives no measurable gain over persistence. Not yet
investigated: whether the spike comes from the pump_2 load starting mid-step under
the 15-min ZOH, or from the chiller being blocked by T_drive at that moment. A
shorter MPC step (handover: 5 min) or a 1–2-step input hold are the obvious knobs.
These numbers come from the synthetic rig only: real-rig numbers need real data.

## Contract discrepancies (flagged, not guessed)

The task says `docs/variables.md` and `contract/site.json` are the source of truth.
**Neither exists on any branch.** The only contract is
`contract/site.example.json` on `mayssam/trust-layer` (not merged to `main`), and
it disagrees with the task spec:

| # | Topic | Task spec | `site.example.json` / handover | What the code does |
|---|---|---|---|---|
| 1 | Source of truth | `docs/variables.md`, `contract/site.json` | absent; only `site.example.json` on `mayssam/trust-layer` | defaults follow the task spec; all names in `config.py` |
| 2 | heater_1 vars | `P_heater` | `T_out`, `P_el` | `HeaterConfig.power_var` |
| 3 | tank_hot_1 layers | `T_top, T_mid, T_bot` (3) | `T_top, T_bottom` (2); handover A3/A5: **4-layer** EKF | N layers = `len(node_vars)`; any N works |
| 4 | tank_cold_1 | `T_cold` (1) | `T_top, T_bottom` (2) | same, N from `node_vars` |
| 5 | pump_1 vars | `flow_rate`, `P_pump` | `flow`, `P_el` | `PumpConfig` |
| 6 | chiller_1 vars | `T_drive`, `Q_cold` | `T_hot_in`, `T_cold_out`, `P_el`; **no Q_cold** | `ChillerConfig` |
| 7 | params | `UA_loss`, `volume_m3`, `COP_nominal`, `T_drive_min` | `volume_l`; `cop_nominal`; **no UA_loss**; T_drive_min only as `inputs[0].T_in_min = 45` | priors are constructor args; UA priors (1.0 / 0.5 W/K) are placeholders |
| 8 | pump_2 | P_pump only, no flow | **not in the contract**; which loop it serves is unspecified | *assumed* cold-side distribution pump; load = `d_cold` |
| 9 | `cutoff_tripped`, `T_amb` | interlock bit; one T_amb per node | **absent**; no machine id. `site.example` is one site with 2 ESP32s; handover B1 says node1 = site1, node2 = site2 | placeholders `heater_1.cutoff_tripped`, `node1.T_amb`, `node2.T_amb` |
| 10 | **Q_cold provenance** | measured | handover A4: "software forces Q_cold = COP × Q_heat" on the Peltier | ⚠ if firmware *computes* Q_cold from a fixed COP, RLS will just recover that constant. COP needs an independent Q_cold (cold-loop flow + ΔT, or the cold-tank balance) |
| 11 | COP definition | COP_nominal | Peltier: Q_cold/P_el; absorption: Q_cold/Q_heat | absorption convention (Q_drive drawn from the hot tank) |
| 12 | MPC period | ~15 min | handover A2/A5: 5 min | `MPCConfig.dt` |
| 13 | Setpoint message | — | `*.setpoint` "owned by control team", no schema | `MPCResult.setpoints()` returns `{machine: {var: value}}`, chiller as `run` + `Q_cold` |
| 14 | Bounds | safety + usability | hot `T_max 60` (hardware thermostat), cold `T_min 5`, chiller cold `T_out 12`, cold tank `T_in_max 18` | hot safety ≤ 58 °C (2 K under cutoff), cold safety ≥ 5 °C, cold use ≤ 12 °C; all in `SiteConfig` |

Building a `SiteConfig` from a settled `site.json` should be a short factory in
`config.py`, once the contract has the fields above (layer variables, UA priors,
T_drive_min, pump_2, cutoff, T_amb).

## Non-goals (not built)

Predictive maintenance, STM32/C port, federated/ADMM, GNN, CUSUM fault check
(hooks only), exergy term in the MPC (it would make the problem non-convex: CasADi/IPOPT territory).
