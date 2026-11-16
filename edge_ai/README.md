# edge_ai: three-stage state estimator + heat-optimisation MPC

Hub/training-side Python module (on-device deployment is a later step). It
estimates the rig's state in three recurrent stages and feeds a receding-horizon
MPC that picks heater, chiller and pump_1 duties. Names and topology follow
contract v3 (`contract/site.example.json` + `docs/models.md` on `mayssam/multi-node`).

```
*.verified telemetry (5 s windows, contract v3 names)
   │  config.Measurement.from_telemetry      ← the ONLY place that knows contract names
   ▼
Stage 1  kalman.TankKalmanFilter     x_t = [T_hot layers, T_cold layers, d_cold]
Stage 2  rls.ThermalParamEstimator   θ_t = UA_hot, UA_cold, COP   (+ a-priori residuals)
Stage 3  gru.GRUForecaster           h_t = forecast of x_t over the horizon (or Persistence)
   │  state.ThreeStageState.mpc_inputs()
   ▼
mpc.HeatMPC.solve()  →  MPCResult.setpoint_requests()   every decision_period_s (300 s)
```

## Layout

| File | What |
|---|---|
| `edge_ai/config.py` | Contract mapping (`SiteConfig`, `VarRef`, `MeterConfig`), physical params, priors, noise and RLS settings, `Measurement` adapter (incl. pipe-meter heat `Q = flow·ρ·c_p·ΔT`) |
| `edge_ai/thermal.py` | Grey-box RC model `C dT/dt = Q_in − Q_out − UA (T − T_amb)` with N layers per tank, pipe_12 advection (top out, bottom in), drive-exchanger heat, exact ZOH discretisation, `stored_energy_kwh` |
| `edge_ai/kalman.py` | Stage 1: linear time-varying KF, per-row missing-data handling, Joseph update, innovation + NIS exposed |
| `edge_ai/rls.py` | Stage 2: RLS with forgetting factor λ ∈ [0.99, 0.999], windup guard, `RLSUpdate` residual records |
| `edge_ai/gru.py` | Stage 3: `Forecaster` protocol, `PersistenceForecaster`, `GRUForecaster` (PyTorch, lazy import) |
| `edge_ai/state.py` | `ThreeStageState`: runs stages 1→2→3, `snapshot()`, `mpc_inputs()`, JSON `checkpoint()`/`restore()` |
| `edge_ai/mpc.py` | `HeatMPC`: cvxpy MILP (HiGHS), or convex QP (OSQP) when the chiller schedule is fixed; outputs duties 0..1 |
| `edge_ai/sim.py` | `Twin` (simulation twin, true params in `TWIN_TRUTH`), `RuleController` baseline, dataset generator |
| `tests/` | 26 tests (pytest), including an 8 h closed-loop MPC run on the twin |
| `examples/closed_loop.py` | MPC vs rule baseline on the same twin, seed and tariff |

## Setup and run

```bash
cd edge_ai
uv venv --python 3.12 .venv            # or python -m venv .venv
uv pip install --python .venv/bin/python -e '.[test]'
uv pip install --python .venv/bin/python torch --index-url https://download.pytorch.org/whl/cpu   # Stage 3 only
.venv/bin/python -m pytest              # ~2.5 min (-m "not slow" skips the closed loop)
.venv/bin/python examples/closed_loop.py --hours 48 [--gru]
```

Dependencies: numpy, scipy, cvxpy (brings OSQP and HiGHS), plus optional torch and pytest. Nothing else.

## Design notes

**Stage 1: why a linear KF, not an EKF.** The pipe flow (`meter_out_1.flow`, the
same sensor as `pump_1.flow_rate`) is a measured input, so for a given sample the
RC model, advection included, is linear in the state. A linear time-varying KF (A
re-discretised each step) is exact for that model, so an EKF would add nothing.
Inputs: `P_heater`, pipe flow, `meter_out_1.T_return` (the water re-entering the
bottom), `chiller_1.Q_drive`, `ambient_1/2.T_amb`. Measurements: the 4 DS18B20
layers plus, while water flows, `meter_out_1.T_supply` as a second view of the top
layer. Sensor noise defaults to the DS18B20's ±0.5 °C (σ ≈ 0.29 K).
`chiller_1.Q_cold` is never used: the ESP32 computes it as `COP_used · Q_drive`,
so it carries no information beyond Q_drive.

**Stage 1: pump_2.** It has no flow sensor, so nothing uses its flow. Its thermal
effect on the cold tank is the augmented state `d_cold` (W, random walk), which
the KF estimates as an unknown. Its `flow_rate` is null in the contract and is not
read at all; only its `duty` is used, to know whether it runs.

**Stage 2: regressions.** Whole-tank energy balances, where mixing and advection
cancel out:
- hot: `P_heater − Q_out − C_hot·dT̄/dt = UA_hot·(T̄ − T_amb_1)`, with `Q_out` the
  heat leaving through pipe_12, *measured* by `meter_out_1`. Only UA_hot is left.
- cold: `C_cold·dT̄/dt = UA_cold·(T_amb_2 − T̄) − COP·Q_drive`, with `Q_drive`
  measured at `meter_in_2`. UA_cold and COP are estimated jointly. This updates
  only while pump_2 is known to be off (`duty` < `pump_2_on_duty`). If its duty is
  missing, the sample is skipped.
- Windows of `RLSConfig.window_s` = 300 s; a window whose inputs are < 80 % present
  is skipped rather than biasing the balance.

Priors are constructor arguments (`ThetaPrior`). Every update returns
`RLSUpdate(e_prior, s_prior, …)`, and the KF returns `innovation`, `S_diag` and
`nis`, so a CUSUM/plausibility check can be added on top without touching the
estimators.

**Stage 3.** The GRU takes the decimated Stage-1 history (means of `x_t` per
`decision_period_s`, 300 s by default,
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
(tested). The OSQP path needed variable/objective scaling, moderate penalty
weights and frequent ρ adaptation (`adaptive_rho_interval=25`) to converge. With
`w_safety ≥ 1e3` or OSQP's default ρ schedule, ADMM stalls.

Decision variables per step: `P_heater`, `Q_drive` (drive heat sent to the
chiller; cold = COP·Q_drive) and the chiller's on/off bit. The loop is closed as a
heat draw: the hot tank loses `Q_drive / (1 − expected_loss_pct)`.

MPC details:
- **Cutoff:** `cutoff_tripped` forces `P_heater = 0` over the whole horizon. An
  unknown bit is treated as tripped (`cutoff_missing_is_tripped`).
- **Drive temperature:** step 0 uses the *measured* T_drive, but only while pump_1
  flows (a stagnant pipe reads its own cooled water, not the tank). Otherwise, and
  for later steps, `T_top + T_drive_offset`, checked at both the start and the end
  of each step, with a `drive_margin_K` (1 K) above `T_drive_min`.
- **Minimum run flow:** while the chiller runs, pump_1 gets at least
  `min_run_flow_lpm` (0.15 L/min), and the plan's `Q_drive` is at least what that
  flow moves. Below it the supply leg loses more than `T_drive_offset` and the
  chiller drops out on T_drive (found in the closed loop: at 0.04 L/min the leg
  lost ~1.5 K).
- **Temperature bands:** soft, with heavy penalties. "Safety" ≫ "use" ≫ energy.
  `use_backoff_K` tightens the usable bands to absorb plan/model mismatch.
- **Linearisation:** advection is linearised at `max(measured flow,
  min_run_flow_lpm)`. At 0 (pipe idle) the model would miss that starting the
  chiller pulls cold return water up through the 2 L tank within minutes.
- **Output:** `MPCResult.duties` = first-step duty (0..1) for `heater_1`, `pump_1`
  and `chiller_1`; `setpoint_requests(plan_id)` gives the `{"value", "plan_id"}`
  payloads for `argonauts.<site>.<machine>.setpoint_request`. The pump_1 duty comes
  from the planned `Q_drive` by inverting the drive-exchanger law
  (`UA_drive_prior`); the chiller duty is the fixed `on_duty`.
- **Electricity:** heater + Peltier (`P_nominal · on_duty` while running) + pump_1
  (estimated, ∝ Q_drive; `P_pump` is optional/estimated in the contract).
- **pump_2:** not a decision variable, and absent from the setpoint requests (see
  open point below).

**How the MPC uses h_t, and why only part of it.** A forecast of tank temperatures
depends on the policy that ran while the training data was recorded. The MPC
changes that policy, so it can't use those temperature trajectories as a
prediction. It takes x_t as the initial state and uses its own RC model for the
controlled dynamics. From h_t it uses **only the `d_cold` channel**, as the
disturbance forecast (the pump_2 load the MPC can't control). The forecast
temperatures go to the dashboard/twin. Recommendation for the next iteration:
make the GRU target the exogenous signals (d_cold, T_amb, demand) explicitly.

## Synthetic validation (what the tests check)

All on `sim.Twin` (true parameters in `TWIN_TRUTH`: UA_hot 0.5, UA_cold 0.3, COP 0.7,
40 W pump_2 cold load 12:00–18:00), driven by `RuleController`, DS18B20 noise
(σ 0.29 K) and 1 % dropouts.

| Check | Result on the twin |
|---|---|
| KF RMSE vs raw sensors | 0.13 / 0.13 / 0.13 / 0.12 K vs 0.29 K raw, below raw on every layer |
| RLS from wrong priors (UA_hot 1.0, UA_cold 0.6, COP 0.4), 24 h | all within 5 % (test bound 10 %) |
| RLS tracking a UA_hot step ×2 at 12 h (λ = 0.99), 30 h | 0.97 vs 1.0 W/K |
| Cold RLS without pump_2 state | no update, prior untouched |
| d_cold (pump_2 load) estimate | ≈ 4.7 W RMSE on a 0/40 W schedule (incl. the steps) |
| `Q_cold` from the ESP32 ignored | filter output identical for any `Q_cold` |
| GRU vs persistence on held-out days | lower RMSE (test) |
| MPC: cutoff, drive temperature, stagnant-pipe T_drive, missing pump_2, fallback, peak shifting, MILP≈OSQP | pass |
| Closed loop 8 h (KF + RLS + MPC on the twin) | hot tank < 60 °C, cold tank within use band + 1.5 K, no chiller start below T_drive_min |

### Closed loop, same twin/seed/TOU tariff (`examples/closed_loop.py`, peak 0.5 vs off-peak 0.1 per kWh, 10:00–16:00)

The rule baseline acts every 5 s window (local thermostat); the MPC every 300 s.
Energy cost counts heater + pump_1 + Peltier.

| Run | Policy | Energy cost | Heater kWh in peak | Cold tank > 12 °C | K·h above | Worst overshoot | Mean solve |
|---|---|---|---|---|---|---|---|
| 24 h | Rule baseline | 0.240 | 0.355 | 0.00 h | 0.00 | 0.00 K | – |
| 24 h | **MPC, persistence (default)** | 0.223 (−7 %) | 0.322 (−9 %) | 0.12 h | 0.07 | 1.41 K | 0.39 s |
| 48 h | Rule baseline | 0.483 | 0.718 | 0.00 h | 0.00 | 0.00 K | – |
| 48 h | **MPC, persistence (default)** | 0.445 (−8 %) | 0.643 (−10 %) | 0.12 h | 0.07 | 1.41 K | 0.44 s |

The 48 h overshoot equals the 24 h one: it all happens on day 1, at the first
pump_2 load start; day 2 stays in band (not yet checked why: likely better-settled
θ_t and d_cold estimates).
Earlier figures (−22 % vs a thermostat) were on the old rig, tariff and cost
accounting and are not comparable.

Read honestly: the MPC saves money and shifts heater energy out of the peak, but
**the rule baseline still has better cold comfort**: the MPC lets the 1 L cold tank
go ~1.4 K over 12 °C for a few minutes when the 40 W pump_2 load first switches
on at 12:00. The persistence forecast can't see that step coming, and at 40 W the tank
warms ~0.6 K/min, faster than a 5-min decision can react. A real demand forecast
(GRU retargeted at d_cold, or a known schedule) is the lever; a larger
`use_backoff_K` is the cheap one. These numbers come from the twin only.

Two closed-loop failures found and fixed while porting to contract v3:
1. OSQP stalled (`user_limit`) on the fixed-schedule QP → `adaptive_rho_interval=25`.
2. The chiller kept dropping out: the MPC asked for tiny Q_drive → pump_1 at 2 %
   duty → ~1.5 K supply-leg loss → T_drive < 45 °C. Cold tank up to +12 K over
   bound (17 K·h in 24 h). Fixed with `min_run_flow_lpm`, `drive_margin_K` and the
   linearisation floor (→ 0.07 K·h).

## Contract v3: remaining gaps (flagged, not guessed)

Names now follow `contract/site.example.json` v3 and `docs/models.md` on
`mayssam/multi-node` (not yet merged into `main`). What the contract still doesn't
settle, and what the code does meanwhile:

| # | Topic | Contract v3 | What the code does |
|---|---|---|---|
| 1 | **COP on the real rig** | `Q_cold` is *emulated* (`COP_used · Q_drive`); the Peltier's real cooling is "a few W", never compare it with Q_cold | ⚠ the cold-tank RLS regresses the tank on Q_drive. On the twin the emulated cold really cools the tank, so COP is recovered. **On the rig it will converge to the Peltier's tiny real effect, not COP_nominal.** Decide: keep COP as a software constant (`COP_used`) and only estimate UA_cold, or model the Peltier separately |
| 2 | pump_2 setpoint | `setpoint_request` accepted for `heater_1`, `pump_1`, `chiller_1` **and `pump_2`** | the MPC sends no pump_2 request (demand side, no flow sensor). If the keeper/STM32 expects one, pump_2 falls back to its local schedule. Decide who owns pump_2 |
| 3 | Drive exchanger UA | not in the contract | `ChillerConfig.UA_drive_prior = 6.5 W/K` (docs/models.md simulator value), used for `Q_drive_max` and the pump_1 duty |
| 4 | Supply-leg loss | only `pipe_12.expected_loss_pct = 5` | `T_drive_offset = −0.5 K`, `min_run_flow_lpm = 0.15`, `pipe_loss_frac = 0.05`; twin uses UA_leg 0.19 W/K |
| 5 | `cutoff_tripped` | status bit, "logging/alerts only, never the interlock" | the MPC still forces the heater to 0 when it is set, and treats a *missing* bit as tripped (`cutoff_missing_is_tripped`). Conservative; switch off if the bit is unreliable |
| 6 | Hot-tank bounds | `T_max 60`, `T_in_min 40`, `T_out_nominal 55` | safety ≤ 58 °C (STM32 cuts at 59, KSD301 at 60); `T_in_min` unused |
| 7 | Cold-tank bounds | `T_min 5`, `T_in_max 18`, chiller `T_cold_nominal 12` | safety ≥ 5 °C, use ≤ 12 °C |
| 8 | Site 3 (digital twin node) | `twin_*` machines, `meter_in_3` | not modelled: one `SiteConfig` = site1 + site2 |
| 9 | `P_pump` | estimated, optional | read if present, never required |

Building a `SiteConfig` from `site.json` should be a short factory in
`config.py`; all names and params above already live there.

## Non-goals (not built)

Predictive maintenance, STM32/C port, federated/ADMM, GNN, CUSUM fault check
(hooks only), exergy term in the MPC (it would make the problem non-convex: CasADi/IPOPT territory).
