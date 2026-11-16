# Edge-AI module: recap of the work

*Branch `haffouz/edge-ai`. Sections 1–7: first version, commit `c173e6e`, 15 Nov 2026.
Section 8: port to contract v3, 16 Nov 2026. Where they differ, section 8 wins.*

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

## 8. Update, 16 Nov 2026: port to contract v3

Contract v3 (`contract/site.example.json` + `docs/models.md`, `docs/variables.md` on
`mayssam/multi-node`) settles most of section 2 and open decisions 1, 3 and 4.
The module now follows it.

**What changed**
- **Names and topology:** hot tank `T_top/T_mid/T_bot`, cold tank `T_cold`, pipe
  meters `meter_out_1` / `meter_in_2` (`flow`, `T_supply`, `T_return`),
  `ambient_1/2.T_amb`, `heater_1.cutoff_tripped`, chiller `T_drive`, `Q_drive`,
  `COP_used`, `Q_cold`, `P_peltier`, `duty`. pump_1's flow *is* `meter_out_1.flow`.
- **Heater** heats 70 % top / 30 % mid. pipe_12 draws from the top, the return
  enters the bottom.
- **Q_cold is no longer used anywhere.** The ESP32 computes it as
  `COP_used · Q_drive`, so it carries nothing new (old open decision 2). The
  RLS now uses the *measured* heat flows instead: `Q_out` (meter_out_1) on the hot
  side → UA_hot alone; `Q_drive` (meter_in_2) on the cold side → UA_cold and COP.
- **MPC** every 300 s (`decision_period_s`). It decides `P_heater` and `Q_drive`
  and outputs **duties 0..1** for `setpoint_request` (`heater_1`, `pump_1`,
  `chiller_1`).
- **Sim:** `SyntheticRig`/`ThermostatPolicy` replaced by `Twin` + `RuleController`
  (KSD301 at 60/50 °C, STM32 hold at 59/57 °C, pipe-leg and drive-exchanger losses
  from docs/models.md, all true params in one `TWIN_TRUTH` dict).
- Tests and the example were ported to the new API: **26 tests pass**.

**Bugs found while porting**

| Problem | Fix |
|---|---|
| OSQP hit its iteration limit on the fixed-schedule QP | `adaptive_rho_interval=25` (converges in ~0.4 s, cost = MILP) |
| Closed loop: chiller kept dropping out, cold tank +12 K over bound | the MPC asked for tiny drive heat → pump_1 at 2 % → ~1.5 K pipe loss → T_drive < 45 °C. Added `min_run_flow_lpm` (0.15 L/min), a 1 K `drive_margin_K`, and linearised advection at ≥ that flow. 17 K·h → 0.07 K·h over bound in 24 h |
| Stagnant pipe: measured T_drive shows cooled pipe water | step-0 T_drive is trusted only while pump_1 flows |

**Results (twin, 48 h):** MPC −8 % energy cost vs the rule baseline, −10 % heater
energy in peak hours; worst cold overshoot +1.4 K for a few minutes when the
pump_2 load starts (baseline: none). Full table in README.

**Open decisions now**
1. **COP on the real rig.** On the rig the cold tank is only cooled by the
   Peltier's few watts, so the cold-tank RLS will not find COP_nominal there.
   Keep COP as a software constant and estimate only UA_cold, or model the Peltier?
2. **pump_2 setpoint.** The keeper accepts `pump_2` requests; the MPC sends none.
   Who owns pump_2?
3. `UA_drive` (6.5 W/K) and the supply-leg loss are not in the contract.
4. Site 3 (digital-twin node) is not modelled.

