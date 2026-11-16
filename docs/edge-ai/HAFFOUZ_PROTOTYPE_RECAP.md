# Edge-AI module: recap of the work

> **Note (2026-11-16, moved here from `edge_ai/RECAP.md`):** the modules this recap describes (`config.py`, `thermal.py`, `kalman.py`, `state.py`, `mpc.py`, `sim.py`, `examples/closed_loop.py` and their tests) were removed from `edge_ai/` on `mhamdi/edge-ai` so the package has one plant model, `security/tools/rig_model.py`. They are unchanged on branch `haffouz/edge-ai` (`f9b7574`). `rls.py` (the RLS core) and `gru.py` remain in the package.

*Branch `haffouz/edge-ai`, commit `c173e6e` (local, not pushed). 15 Nov 2026.*

## 1. Branch setup

- `haffouz/edge-ai` already existed at the same commit as `main` and `origin/main`
  (`431adb6`), so I worked on it instead of recreating it. `git fetch` confirmed
  that `main` was up to date.

## 2. What I found before writing code

The task named `docs/variables.md` and `contract/site.json` as the source of truth.
**Neither exists on any branch.** The only contract is
`contract/site.example.json` on `mayssam/trust-layer` (not merged into `main`). It
disagrees with the task spec in many places:

- **Variable names:** `P_el` instead of `P_heater`, `flow` instead of `flow_rate`,
  and the chiller has `T_hot_in`/`T_cold_out` with no `Q_cold`.
- **Layer counts:** the hot tank has 2 sensors in the file, 3 in the spec and 4 in
  the handover docs. The cold tank has 2 in the file and 1 in the spec.
- **Missing entirely:** `pump_2`, `cutoff_tripped`, `T_amb`, `UA_loss`.
- **Params:** `volume_l` instead of `volume_m3`; `T_drive_min` exists only as
  `T_in_min: 45`.

So I built against **the task spec** and put every contract name and size in a
single file (`edge_ai/config.py`). The full list of 14 discrepancies is in
`README.md` → "Contract discrepancies".

## 3. What I built

```
edge_ai/
├── edge_ai/
│   ├── config.py    contract mapping (only file that knows telemetry names), priors, noise, RLS settings
│   ├── thermal.py   grey-box RC tank model (N layers), exact discretisation, stored energy (kWh)
│   ├── kalman.py    Stage 1: Kalman filter → x_t
│   ├── rls.py       Stage 2: RLS with forgetting → θ_t (UA_hot, UA_cold, COP) + residuals
│   ├── gru.py       Stage 3: Forecaster interface, persistence baseline, GRU (PyTorch) → h_t
│   ├── state.py     ThreeStageState: runs 1→2→3, hands inputs to the MPC, JSON checkpoint
│   ├── mpc.py       heat-optimisation MPC (receding horizon, 15 min)
│   └── sim.py       synthetic "truth" rig + thermostat baseline + dataset generator
├── tests/           24 pytest tests (≈75 s)
├── examples/closed_loop.py   MPC vs thermostat on the same rig
├── pyproject.toml, .gitignore, README.md
```

### Stage 1: Kalman filter
- State: hot-tank layers, cold-tank layers, plus `d_cold` (the pump_2 load, which
  isn't measured and is estimated as an unknown).
- A **linear** Kalman filter is enough: the pump_1 flow is measured, so the model
  is linear in the state at each step and an EKF would add nothing.
- Missing sensors are dropped row by row. Missing inputs are held at their last
  value and reported.
- Process and measurement noise are configurable (`KalmanConfig`).

### Stage 2: RLS with forgetting
- Hot tank: UA_hot and 1/COP are estimated together from one energy balance.
- Cold tank: UA_cold updates **only when pump_2 is known to be off**, because its
  load is unknown when it runs.
- Priors are constructor arguments. λ must be in [0.99, 0.999] (it raises an error
  otherwise).
- Residuals are exposed (`RLSUpdate`, plus the Kalman innovation and NIS), so a
  later fault check can be added without touching the estimators.

### Stage 3: GRU forecaster
- Input: Stage-1 history (15-min means) plus time of day. Output: future x_t over
  the horizon.
- Clean `predict(history, t_last)` interface, with a persistence fallback until a
  model is trained. Save/load supported.

### MPC
- Decides heater power, chiller on/off and cold output, and the pump_1 flow target.
  Minimises electricity cost under a time-of-use tariff.
- **It's a MILP, not a QP.** "T_drive ≥ T_drive_min whenever the chiller runs" is
  a conditional constraint and needs an on/off variable per step. Solved with
  **HiGHS**, which ships with cvxpy (no new dependency), in about 1–2 s.
- If the chiller schedule is fixed upstream, the problem becomes a QP and is
  solved with **OSQP**. Its cost matches the MILP within 2%. OSQP needed rescaling
  and moderate penalty weights to converge.
- **Constraints:**
  - `cutoff_tripped` forces the heater to 0 over the whole horizon; an unknown
    bit counts as tripped.
  - Tank temperature bands are soft, with safety penalised much more than
    usability. A 1 K margin is applied on the usable bands.
  - pump_2 is never a decision variable and its flow is never invented.
- **How it uses the forecast:** only the forecast pump_2 load. The forecast tank
  temperatures depend on the policy that ran when the data was recorded, so the
  MPC predicts temperatures with its own physics model instead.

### Synthetic rig
- Uses true parameters that differ from the priors.
- Adds things the estimators don't model: buoyancy mixing, a pump_2 load nobody
  measures, the 60 °C hardware cutoff, sensor noise and 2% dropouts.
- Emits telemetry under the contract names, so the adapter is tested too.

## 4. Problems hit and fixed along the way

| Problem | Fix |
|---|---|
| The rig's bottom layer reached 100 °C (no buoyancy) | Added standard inversion mixing to the truth rig |
| The filter was worse than the raw sensors on the hot tank | Separate process noise per tank (`q_temp_hot` = 3e-3, tuned with a sweep) |
| OSQP never converged on the fixed-schedule problem | Scaled variables to [0, 1], normalised the objective, lowered the safety weight to 10, added a small quadratic term |
| The MPC sat exactly on the 12 °C bound and kept overshooting it | Added `use_backoff_K` (default 1.0 K) |
| A short price or forecast array crashed the solver | Profiles are now padded by holding the last value |

## 5. Results (synthetic rig only, no real data yet)

| Check | Result |
|---|---|
| Kalman filter vs raw sensors (0.1 K noise) | 0.04–0.10 K RMSE, better on every layer |
| pump_2 load estimate | ≈ 2 W RMSE on a 15 W load |
| RLS from wrong priors, 24 h | UA_hot, UA_cold, COP within 1% |
| RLS tracking a drifting UA | within 8% |
| GRU vs persistence | lower error on held-out days |
| MPC vs thermostat, 24 h | **−22% energy cost** |
| Cold comfort, MPC vs thermostat | MPC: 0.28 h above 12 °C, worst overshoot ≈ 2 K. Thermostat: 0 h |

**Limits:** the MPC is not yet as good as the thermostat on cold comfort, and its
cause is not tracked down. Using the GRU instead of persistence made no
measurable difference to the MPC.

## 6. Open decisions for the team

1. **Settle the contract** (`site.json` and the variable list): layer sensors,
   UA priors, T_drive_min, pump_2, cutoff and T_amb machine ids. Then write a short
   `SiteConfig` factory from it.
2. **Where Q_cold comes from.** The handover says the Peltier firmware computes
   Q_cold = COP × Q_heat. If so, the RLS just gives back that constant. A measured
   Q_cold is needed (cold-loop flow + ΔT, or the cold-tank energy balance).
3. **pump_2:** confirm it is the cold-side distribution pump (my assumption).
4. **MPC period:** 15 min (task spec) or 5 min (handover). It's a config value.

## 7. Suggested next steps

- Find the cause of the cold-tank overshoot; try a 5-min MPC step first.
- Retarget the GRU at the external inputs (pump_2 load, T_amb, demand) instead of
  tank temperatures.
- Re-tune the noise settings and validate on real rig data once it's available.
- Add the CUSUM/plausibility check on the residuals that are already exposed.

## Dependencies

numpy, scipy, cvxpy (includes OSQP and HiGHS), torch (CPU, Stage 3 only), pytest.
Nothing else. The venv is in `edge_ai/.venv` (gitignored).
