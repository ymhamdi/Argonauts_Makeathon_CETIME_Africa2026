# Mismatch plan: edge_ai planner vs the live stack

> **Historical:** the plan written before the planner existed (contract v3). Current state: `edge_ai/README.md` and `docs/edge-ai/CONTRACT_ALIGNMENT.md` (contract v4).

Status: **proposal for G1**. Nothing below is implemented yet.

Sources:
- The stack: `mayssam/multi-node`, mostly `security/tools/rig_model.py`, `security/tools/sim_nodes.py`, `contract/site.example.json`, `docs/models.md` and `docs/uart.md` §5.2.
- The estimator and MPC: `haffouz/edge-ai` (`edge_ai/`).
- The branch survey: `docs/edge-ai/BRANCHES.md`.

**Principle.** The planner models the plant that `rig_model.py` documents, so its plans are physically meaningful. It never reads the simulator's hidden constants as truth:
- The numbers the contract does not carry (`UA_LEG`, `UA_DRIVE`, `K_MIX`, `HEATER_TO_TOP`, Peltier η and `K_BACK`, `rig_model.py:33-38`) enter as **priors** in a planner config file, labelled with their source (`docs/models.md` §2). Stage 2 then refines them from verified data.
- Validation also runs with deliberately wrong priors (e.g. ±30 %), to show that the estimation, not the priors, does the work.

## The 8 mismatches from brief v1

| # | Mismatch (confirmed in code) | Decision | What changes in `edge_ai/` |
|---|---|---|---|
| 1 | `Q_cold` is emulated (COP_used × Q_drive, computed by the ESP32) and does not cool the tank. Only the Peltier does, a few W (`rig_model.py:15-18`, `:151`) | **Change.** The cold-tank model uses the Peltier's real cooling, `η(lift)·P_nom·duty_c − K_back·lift`. `Q_cold` becomes a **KPI output** ("cold delivered by the emulated absorption chiller"), never a model input | `thermal.py`: new cold-tank input term. `mpc.py`: Q_cold is no longer a decision variable |
| 2 | COP is circular: the ESP32 publishes `COP_used` and derives Q_cold from it | **Change.** Stage 2 stops estimating COP and takes `COP_used` as given. It estimates what is identifiable instead: **UA_hot** (heater, stored energy, `meter_out_1` energy, T_amb1), **pipe loss UA_leg** (`meter_out_1` vs `meter_in_2`), **UA_drive** (`Q_drive` vs `T_drive − T_amb2`), **UA_cold** and **Peltier η, K_back** (cold-tank balance with the Peltier off / on) | `rls.py`: new regressions, same RLS core (λ, windup guard, residual records kept) |
| 3 | Actuators are duties 0..1. `Q_drive` follows pump_1 flow and temperatures; the chiller duty only drives the Peltier; `pump_2` has no thermal effect in the simulator (`rig_model.py:124-160`) | **Change.** The decisions are heater duty and chiller duty (continuous), the chiller on/off binary (kept), and pump_1 duty. Flow × temperature is bilinear, so **pump_1 duty is fixed within each solve**: solve the MILP for a small configurable set (e.g. {0.3, 0.45, 0.6, 0.75, 0.9}) and keep the cheapest feasible plan. That is about 5 × 1–2 s, well inside 300 s. **pump_2 sits at a fixed configured duty** (not optimised; its estimated power is still costed) | `mpc.py` |
| 4 | Heater injection: 70 % top / 30 % middle (`rig_model.py:36`). edge_ai heats the bottom (`config.py:73`) | **Change.** The heater split becomes a config vector (prior 0.7 / 0.3 / 0). Advection follows the rig: the pipe draws from the top and the return enters the bottom | `thermal.py`, `config.py` |
| 5 | `T_drive` = (T_s2 + T_r2)/2 at node 2 (`rig_model.py:158`), not "hot top + offset" | **Change.** For a fixed pump_1 flow, the quasi-static pipe/exchanger relations (`rig_model.py:110-122`) make `T_drive` **affine in T_top**, with UA_leg and UA_drive from Stage 2. Step 0 uses the measured `T_drive`. Constraint: chiller on ⇒ `T_drive ≥ T_drive_min + 1` (big-M), which matches the STM32 inhibit and release (`rig_model.py:225-231`) | `mpc.py`, `kalman.py` (T_drive measurement model) |
| 6 | Names: T_amb, pump_1 flow, optional/estimated variables | **Change.** A `SiteConfig` factory reads contract v3: layer variables from type/variant, ambients per site, `shared_sensor` (pump_1 flow = `meter_out_1.flow`), `kind`/`optional`, actuators = machines with a `duty` variable, params from `params.*.value`. No hand-copied names | `config.py` (`SiteConfig.from_contract`) |
| 7 | Period 300 s (`contract/site.example.json:445`) vs 900 s (`mpc.py:41`) | **Change.** The step = `control.decision_period_s`. Horizon in config, default 6 h = 72 steps, with move-blocking (decisions held for 3 steps) to keep solves fast. Requests carry `ttl_s` = `setpoint_request_stale_s` (900) | `mpc.py`, planner |
| 8 | No tariff anywhere | **Keep a placeholder**: `edge_ai/settings/tariff.placeholder.json`, labelled "PLACEHOLDER, not a STEG tariff" (peak 10:00–16:00 at 0.5, off-peak 0.1 per kWh, the values of `edge_ai/examples/closed_loop.py:27-31`). Every report prints the label. The official STEG tariff is the first open question | new config + loader |

## What the branch survey adds

| # | Fact | Proposal | Needs your call? |
|---|---|---|---|
| A1 | The simulator runs on wall-clock time (`sim_nodes.py:106`, `:228-235`): a 24 h comparison through `demo.py sim` takes 24 h | Two validation tracks. **(i) End to end**: `demo.py start --no-planner` + `demo.py sim` + `edge_ai/planner.py` over NATS, fixed vs MPC, for example 2 h each. Real time, so the ambient phase differs slightly between runs (stated). **(ii) Accelerated, in-process**: a harness imports Mayssam's `PlantSim` unchanged (fixed `t0` and seed, hence identical initial state and ambient) and calls the planner's decision function every simulated 5 s, delivering setpoints through `PlantSim.setpoint()` with the keeper's 10 s keep-alive and 15 min staleness. 24 h simulated in minutes. Both reported, each labelled | **Yes**: accept track (ii) as "Mayssam's simulator" evidence? |
| A2 | The simulator has **no cold demand** (pump_2 inert) and no daily cycle, so what the MPC optimises must be defined | Objective **(a)**, recommended for the demo: keep the hot tank under its safety band (T_top ≤ T_max − 1 − margin) and the cold tank in its use band (≤ `T_cold_nominal` 12 °C, ≥ T_min + 1), minimising electricity cost (heater + Peltier + estimated pumps) under the placeholder tariff. Optional **(b)**: add a target for emulated cold production (Q_cold kWh per period ≥ a demand profile). That needs a labelled demand scenario on the planner side | **Yes**: (a) or (a)+(b)? |
| A3 | Stage 3 has almost no signal in the simulator: T_amb is a known 2 h sine, `d_cold` ≈ 0 | Persistence stays the default. The GRU stays pluggable but is expected to lose to the baselines on simulator data, and will then stay off (brief rule). Public load shapes only matter if the simulator gets scenario inputs: a proposal to Mayssam (brief Phase 3 step 5), not a change | Informational |
| A4 | `pump_2`: no flowmeter, no thermal effect in the simulator | Fixed configured duty. Default 0.6, the value `DEMO_PLAN` uses (`rig_model.py:50`), so the comparison with the fixed plan is like for like | **Yes**, or Mayssam/Haffouz |
| A5 | The planner may read heartbeats and status (`infra/gen_auth.py:78-80`) | Track each node's STM32 mode. In `local_fallback` or `boot_safe`, keep requesting (the keeper validates) and log it. Stage 1 already handles missing samples | No |
| A6 | Solver failure | **Send nothing** and log it. The designed chain then applies: the keeper keeps the last plan for at most 15 min, then the STM32 runs its local schedule after 60 s. No improvised fallback in the planner | No (safety design already in the stack) |

## Safety rules kept (v1 Task 4)

- `cutoff_tripped` true **or unknown** → heater duty 0 over the whole horizon (`mpc.py` `cutoff_missing_is_tripped`, kept).
- Hot tank: T_top ≤ T_max − 1 − margin as a heavily penalised soft constraint. It mirrors the STM32 inhibit (`rig_model.py:218-224`); the STM32 and the KSD301 stay the real interlocks.
- Chiller: on only when `T_drive ≥ T_drive_min + 1` and `T_cold ≥ T_min + 1` (the STM32's release thresholds, `rig_model.py:225-231`).
- All duties clipped to [0, 1]; only the 4 keeper-accepted actuators are ever requested.
- Each rule that triggers is counted and reported (brief Phase 4).

## Files this plan creates or changes (all on `mhamdi/edge-ai-planner`, inside `edge_ai/` and `docs/edge-ai/`)

- `edge_ai/edge_ai/config.py`: `SiteConfig.from_contract()`, heater split, pump_2 duty, priors file loader.
- `edge_ai/edge_ai/thermal.py`: 3-layer hot tank (rig topology), Peltier cooling term, affine `T_drive`.
- `edge_ai/edge_ai/kalman.py`, `edge_ai/edge_ai/rls.py`: new measurement model and regressions.
- `edge_ai/edge_ai/mpc.py`: duties, pump_1 enumeration, 300 s step, move-blocking.
- `edge_ai/edge_ai/planner.py`: NATS planner. `edge_ai/edge_ai/harness.py`: in-process `PlantSim` harness (track ii).
- `edge_ai/settings/`: priors and the tariff placeholder.
- Tests for each.

Nothing changes in `contract/`, `gateway/`, `security/` or `infra/`. `edge_ai/sim.py` stays, for its own unit tests only.

## Phase 0: environment and test results (2026-11-16)

Setup: `uv venv --python 3.12 .venv` (Python 3.12.15) at the repo root (excluded locally through `.git/info/exclude`), then `uv pip install -e "./security[tools]" -e ./gateway -e "./edge_ai[test]" bcrypt pytest`. The repo is under OneDrive, so uv needs `UV_LINK_MODE=copy`: hard links fail with os error 396. numpy 2.5.5, cvxpy 1.9.3 (solvers: CLARABEL, SCS, SCIPY, HIGHS, OSQP). torch is not installed (Phase 3).

| Suite | Result | Skips (reason) |
|---|---|---|
| `edge_ai/tests` | 22 passed, 1 skipped, 70.9 s | `test_gru.py`: torch not installed |
| `security/tests` | 136 passed, 4 skipped | C host binaries not built (`ARGO_HOST_SIGN`, `ARGO_HOST_VECTORS`) |
| `gateway/tests` | 129 passed, 5 skipped | live NATS / Hedera tests (`ARGO_NATS_SERVER`, dev keys) |
| `infra/tests` | 7 passed, 8 skipped | no `nats-server` binary (`ARGO_NATS_SERVER`) |
| `scripts/tests` | 5 passed | — |

No failures: 299 passed, 18 skipped. One harmless config warning: `asyncio_default_fixture_loop_scope` is set but pytest-asyncio is not installed.

**Prerequisites for track (i), the end-to-end run through NATS.** None exist on this laptop: `infra/.env`, `infra/nats/certs/` and the dev device keys (`security/keys/`). All three are gitignored. The certs and `.env` can be generated locally (`infra/gen-certs.sh`, `infra/gen_auth.py`) without touching tracked files. The private keys for `esp32-01` to `esp32-03` are on Mayssam's laptop. Making new ones with `keytool gen --rotate` would rewrite the tracked `security/devices.json` (gate G3). The alternative is local-only keys plus a local devices file through `--devices`, `--keys-dir` and `DEVICES_JSON`, still to be checked against the gateway's key-registry check. Track (ii), the in-process `PlantSim` run, needs none of this.

## As built (2026-11-16, commit `5636cbb` and later)

Implemented as planned above, with these deviations. Each one came from a PlantSim in-process run, as noted.

| Item | Plan | As built | Why |
|---|---|---|---|
| Code layout | Change Haffouz's modules in place | **New modules** next to his: `rig.py`, `estimator.py`, `rig_mpc.py`, `planner_core.py`, `planner.py`, `harness.py`, `tariff.py`. His `config.py`/`thermal.py`/`kalman.py`/`mpc.py`/`sim.py` and their tests are untouched (the `rls.RLS` core is reused) | His sim-based model and tests keep working; the stack-facing code does not depend on `sim.py` |
| Settings folder | `edge_ai/config/` | `edge_ai/settings/` | A `config/` folder shadows `edge_ai/config.py` when the package resolves as a namespace from the repo root (the editable finder runs after the path finder) |
| Horizon | 6 h, blocks of 3 | **3 h** (36 steps), **no move-blocking** (every 5-min step is a decision) | Blocks of 3 failed the 24 h PlantSim run of 2026-11-16: the plan always put the reheat in the next block and the receding horizon postponed it forever (cold tank to 22.5 °C, in band 56 %, `edge_ai/results/2026-11-16_rejected_block3/`). Regression test: `test_mpc_starts_reheating_now_not_next_block` |
| pump_1 candidates | {0.3 … 0.9} | {0, 0.3, 0.6, 0.9} | 0 lets the plan stop the hot loop when no drive heat is needed |
| Chiller gate | T_drive ≥ T_drive_min + 1 | Step 0: **measured** T_drive ≥ T_drive_min + 1 (the STM32 release). Predicted steps: **+2 K** (`drive_gate_margin_K`) | +1 K on predicted steps let model error trip the STM32 inhibit (1 h run: 511/720 windows inhibited). Then judging the measured step 0 against the +2 K planning gate made the plan postpone cooling forever (T_drive settled at 46.97 < 47; the cold tank reached 13.8 °C) |
| Band back-off | — | Plan 0.3 K inside each band (`plan_backoff_K`); reports use the contract bands | Without it the cost optimum rode the 12 °C edge and the true T_cold sat 0.01 K above it 37 % of the time (3 h run) |
| Stage 2 data | Every 60 s window pair | Only pairs with **steady inputs** (heater power within 10 W, flow within 0.05 L/min, Peltier within 3 W) | Pairs straddling a duty change gave UA_hot samples of −2 W/K and pulled the estimate to 0.34 against a true 0.50 (1.5 h run with switching duties) |
| Cold-tank parameters | UA_cold and K_back | Their **sum** `UA_cold_eff` (and Peltier η0, slope) | Only the sum is identifiable from the cold-tank balance |
| Keeper emulation | Validate, re-send every 10 s, stop at ttl | As planned, **plus mirroring to the twin** (`twins_of`), as the real keeper does | Fidelity; the twin does not affect site1/site2 physics |
