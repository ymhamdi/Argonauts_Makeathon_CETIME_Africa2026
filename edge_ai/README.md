# edge_ai

The planner for the live stack. It reads verified telemetry, runs Stage 1–2 estimation and an MPC in duties, and asks the setpoint keeper for heater_1, pump_1, chiller_1 and pump_2 setpoints every 300 s (`control.decision_period_s`).

There is **one plant model**: `security/tools/rig_model.py`, the rig the simulator runs. The planner imports it; it does not copy its equations or constants. Names and parameters come from the contract (`contract/site.example.json`) through the stack's own parser (`argosec.siteconfig`).

| Module | What |
|---|---|
| `edge_ai/rig.py` | `RigSpec.from_contract()`: machine roles, variable names and parameters from the contract, with no hand-copied machine ids. Any number of hot-tank layers (from the contract's tank variables). `RigTheta`: the parameters Stage 2 estimates, starting at rig_model's and the contract's values. `discrete_model()`: the linear model **evaluated from `rig_model.Rig.step`** around an operating point and composed over the decision period. It equals 300 one-second rig steps to 1e-6 K on the hot tank, and within 0.07 K on the cold tank (Peltier efficiency linearised at the current lift). `loop_coeffs()`: T_drive from `rig_model.Rig.loop` (the pipe inlet, contract v4) |
| `edge_ai/estimator.py` | Stage 1: Kalman filter on [hot layers top → bottom, T_cold], with the model above. Stage 2: RLS with forgetting (Haffouz's `rls.RLS` core) on UA_hot, the pipe-leg UA, the drive-exchanger UA, cold-tank UA (+K_back) and the Peltier η. COP is **not** estimated (circular, see `docs/edge-ai/MISMATCH_PLAN.md`). Only window pairs with steady inputs update the RLS |
| `edge_ai/rig_mpc.py` | MILP (HiGHS) in duties, one solve per pump_1 duty in `{0, 0.6, 0.9}`, the cheapest kept (contract v4: a duty that moves water stays ≥ 0.55 so pipe_12 is inside the YF-S201 range, `flow_range_min` 1.0 L/min; checked at start-up). 5-min steps, 3 h horizon, every step its own decision (no move-blocking: with blocks the receding horizon kept postponing the reheat, see `results/2026-11-16_rejected_block3/`). The candidates are solved in parallel, stopping at a 1 % MIP gap: median 0.55 s per decision over 24 h |
| `edge_ai/forecast.py` | Stage 3 for the planner's exogenous inputs, the two room temperatures: `persistence` (default), `seasonal_naive`, `seasonal_damped` (period `forecaster_period_s`: 24 h for a real room; PlantSim's room has a 2 h cycle). Persistence until one period of history exists. Also a time-split benchmark and a labelled **synthetic** heat / cold demand (the rig has none) to benchmark demand forecasters. Concepts from Haffouz's branch (seasonal-naive baseline, time-based evaluation); the code is new |
| `edge_ai/bench_forecast.py` | Writes the Stage 3 benchmark (`results/2026-11-17_forecast/`) |
| `edge_ai/gru.py` | GRU forecaster (PyTorch, lazy import) for tank temperatures, trained on simulator data (`train_gru.py`). The planner refuses `gru` until a checkpoint for its input exists |
| `edge_ai/health.py` | Descaling alert on the drive exchanger: cleanliness factor UA / baseline from Stage 2's raw regression pairs in 30 min bins, raised at ≤ 0.85 (2 bins), trend + linear prognosis reported. The planner logs it; `--publish-alerts` also publishes it on `argonauts.<site>.alert` once the planner user has that NATS permission |
| `edge_ai/planner_core.py` | Transport-free planner: `ingest(window, t)`, `decide(t)`, JSON checkpoint |
| `edge_ai/planner.py` | The NATS service (user `planner`, TLS) |
| `edge_ai/harness.py` | Validation track 1, "PlantSim in-process": Mayssam's `PlantSim` imported **unmodified**, plus a labelled keeper emulation outside it. Options: `--horizon-h`, `--forecaster` / `--forecaster-period-h`, and `--fouling PCT,START_H,RAMP_H` (an **injected** UA_drive drop, for the descaling test) |
| `settings/planner.json` | Ceiling, bands, gates, horizon, pump candidates, pump_2's fixed duty; each with its source |
| `settings/tariff.placeholder.json` | **PLACEHOLDER, not a STEG tariff.** `tariff.flat.json` is the flat reference |

## Objective (decided at G1)

Keep both tanks in their bands at minimum electricity cost. Contract v4: 4 hot-tank layers; `T_drive` = the pipe inlet `meter_in_2.T_supply` (shared sensor); `P_peltier` read whatever its kind.

- **Hot-tank ceiling, HARD:** T_top ≤ `T_max_mpc` = 55 °C (`control.T_max_mpc`, no fallback) on every predicted step; the plan keeps 0.5 K of headroom (≤ 54.5 °C). Already above it: heater 0 until back under.
- **Peltier gate, REQUIREMENT:** the STM32 cuts the Peltier while T_drive < 45 °C and releases it at 46 °C. Step 0 checks the measured T_drive against exactly these (45 if the Peltier runs, 46 to start it).
- **Planning margin (tuning):** the plan aims 0.5 K above the gate (end of step 0 with the Peltier running ≥ 45.5 °C, predicted steps ≥ 46.5 °C), and a soft floor keeps T_drive ≥ 46.8 °C so the hot tank never coasts below the release. Without them (aiming exactly at 45.0 / 46.0) the real inlet landed just under the thresholds and the Peltier stayed off for hours (6 h v4 PlantSim: cold tank in band 11 %).
- **pump_1, REQUIREMENT:** `{0, 0.6, 0.9}` (pipe_12 inside the YF-S201 range).
- **Hot floor, soft:** T_top ≥ `T_in_min` (40 °C), below the drive floor in practice.
- **Cold band, soft:** T_cold from `T_min + 1` (6 °C) to `T_cold_nominal` (12 °C).

The soft limits use slack with a heavy penalty, so the MILP is never infeasible; the plan aims 0.3 K inside them.

Safety rules:
- **Heater:** `cutoff_tripped` true or unknown ⇒ heater 0.
- **Chiller:** on only when the measured T_drive passes the STM32 gate (45 running / 46 to start) and T_cold ≥ T_min + 1; planned on later only with T_drive ≥ 46.5 °C.
- **No solution:** nothing is sent, and the keeper and STM32 fall back as designed.

`chiller_1.Q_cold` (emulated: COP_used × Q_drive, signed by node 2's ESP32) is logged as a KPI only; it cools nothing.

## What the planner uses: measured, estimated, emulated

| Quantity | Source | Kind |
|---|---|---|
| Hot-tank layers, T_cold, T_amb (×2), T_drive, P_heater, P_peltier, pipe-meter flow and temperatures | `*.verified` | measured |
| Q_drive | node 2's ESP32, from `meter_in_2` | estimated (used by Stage 2 for UA_drive) |
| P_pump | P_nominal × duty | estimated (cost only) |
| Q_cold | COP_used × Q_drive | **emulated**, KPI only |
| UA_leg, UA_drive, Peltier η, K_back | `rig_model` constants (imported) | starting values, refined by Stage 2 |
| K_MIX, HEATER_TO_TOP | `rig_model` constants (imported) | used as they are (not identifiable) |
| UA_hot, UA_cold, volumes, powers, flows, thresholds | contract params (via `rig_model.RigParams.from_index`) | contract; UA_hot and UA_cold refined by Stage 2 |

## Run

```sh
# once (repo under OneDrive: uv needs copy mode)
export UV_LINK_MODE=copy
uv venv --python 3.12 .venv
uv pip install --python .venv/Scripts/python.exe -e "./security[tools]" -e ./gateway -e "./edge_ai[test]" bcrypt pytest

# validation track 1 (no NATS, no keys): fixed plan vs MPC, 24 h simulated
.venv/Scripts/python.exe -m edge_ai.harness --hours 24 --theta-scale 1.3 --out edge_ai/results/<date>

# live stack (Mayssam's dev setup: infra/.env, certs, device keys)
python scripts/demo.py start --no-planner
python scripts/demo.py sim
.venv/Scripts/python.exe -m edge_ai.planner --dry-run      # first: decide and log only
.venv/Scripts/python.exe -m edge_ai.planner                # then: send setpoint requests

# Stage 3 GRU on the GPU (optional; RTX 50xx = compute capability 12.0 needs a CUDA >= 12.8 build of torch).
# Use ONLY the PyTorch index: with --extra-index-url pypi.org, uv prefers PyPI and installs the CPU-only build.
uv pip install --python .venv/Scripts/python.exe --reinstall-package torch "torch==2.14.1+cu130" --index-url https://download.pytorch.org/whl/cu130
.venv/Scripts/python.exe -m edge_ai.train_gru --days 24 --epochs 40 --device cuda --out edge_ai/data/gru.pt

# tests
cd edge_ai && ../.venv/Scripts/python.exe -m pytest -q
```

`train_gru` trains on **simulator data** (rig_model under thermostats), not on rig telemetry. `--device cuda` stops with an error if no GPU is usable; it never falls back to the CPU silently (`--device auto` does). Checkpoints are saved with CPU tensors, so a GPU-trained model loads anywhere. The planner still runs Stage 3 on persistence until the GRU is wired in and trained on recorded telemetry.

Run the commands from the repo root as shown.

## Results

`results/2026-11-16_v4/` ("PlantSim in-process", contract v4, 24 h, seed 7) holds `summary.md`, `summary.json` (stack commit, exact command) and per-run CSV series at 60 s:

| | Fixed plan | MPC | MPC, priors ×1.3 |
|---|---|---|---|
| Electricity | 5645 Wh | **4463 Wh (−21 %)** | 4464 Wh |
| Cost, placeholder tariff / flat tariff | 1.129 / 5.645 | 0.883 / 4.463 | 0.884 / 4.464 |
| Time in band hot / cold | 100 % / 100 % | 100 % / 100 % | 100 % / 100 % |
| T_top | 53.3 to 54.0 °C | 46.7 to 54.3 °C | 46.7 to 54.3 °C |
| Peltier cut by the STM32 | 0 | 0 | 0 |
| Solve time per decision | – | median 0.55 s, max 0.87 s | median 0.56 s, max 0.83 s |
| Emulated Q_cold (KPI, not optimised) | 3212 Wh | 2491 Wh | 2492 Wh |

The saving is the same with the flat tariff (−21 %), so it does not come from the placeholder tariff's shape: the MPC runs the hot tank cooler (less loss to the room and the drive exchanger) while keeping both bands. The emulated Q_cold is lower for the same reason (it follows Q_drive); it is a KPI, not an objective. With priors 30 % off, Stage 2 converges and the result is the same.

On the live stack, Mayssam ran the planner when reviewing this branch on 2026-11-16: MPC solved in 3.8 s, the keeper accepted all 4 setpoints, the boards switched to remote with the planner's duties, and the twin mirrored them. **No result here comes from the live NATS stack.**

### 17 Nov: horizon, descaling alert, Stage 3

| Folder | Question | Answer |
|---|---|---|
| `results/2026-11-17_H24/` | Does the sheet's 24 h horizon (N = 288) beat the deployed 3 h? | No. Same heater plan to 1e-11 Wh, 10× the solve time (6.2 s vs 0.6 s per decision). The 2 L tank stores ~18 Wh in its usable band (~7 min of load), so nothing beyond 3 h changes the first action. **3 h stays** |
| `results/2026-11-17_descaling/` | Does the descaling alert catch a fouled exchanger, and only then? | 30 % fouling injected: raised at a true drop of 18 % (estimated 15.7 %), trend decreasing. No alert without fault (MPC, 24 h). Under the same fouling, the fixed plan spends 85 225 s above 55 °C (max 59 °C) and the MPC 0 s (max 54.6 °C) |
| `results/2026-11-17_forecast/` | Stage 3 benchmark (time-based split) | Synthetic demand, 24 h ahead: seasonal naive 7.9 W vs persistence 18.3 W (−57 %), the bar for a learned model. PlantSim's room is a perfect 2 h cycle (0.002 K vs 0.61 K: a simulator artefact). Closed loop: same KPIs as persistence |

## Open questions

- **Youssef:** the official STEG tariff. Every cost here uses the placeholder; compare with the flat-tariff column.
- **Mayssam:**
  - whether pump_2 matters thermally on the physical rig;
  - a demand profile, if objective (b) is ever wanted (the Stage 3 benchmark uses a synthetic one);
  - a NATS permission for the planner user on `argonauts.site2.alert` (descaling alert, `--publish-alerts`).
- **Haffouz:**
  - agreement to drop the COP regression;
  - the STM32's real local fixed schedule (the simulator's `FALLBACK` is a stand-in);
  - whether the planner model should move to the STM32 later.

## History

Haffouz's first prototype (its own synthetic rig, RC model, Kalman filter, three-stage state and MPC) was removed from this package so there is one plant model. It is still on branch `haffouz/edge-ai` (`f9b7574`), and his recap is in `docs/edge-ai/HAFFOUZ_PROTOTYPE_RECAP.md`. This package keeps his RLS core (`rls.py`) and forecaster (`gru.py`). The planning notes for this work are in `docs/edge-ai/`.
