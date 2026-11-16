# edge_ai

The planner for the live stack. It reads verified telemetry, runs Stage 1–2 estimation and an MPC in duties, and asks the setpoint keeper for heater_1, pump_1, chiller_1 and pump_2 setpoints every 300 s (`control.decision_period_s`).

There is **one plant model**: `security/tools/rig_model.py`, the rig the simulator runs. The planner imports it; it does not copy its equations or constants. Names and parameters come from the contract (`contract/site.example.json`) through the stack's own parser (`argosec.siteconfig`).

| Module | What |
|---|---|
| `edge_ai/rig.py` | `RigSpec.from_contract()`: machine roles, variable names and parameters from the contract, with no hand-copied machine ids. Any number of hot-tank layers (from the contract's tank variables). `RigTheta`: the parameters Stage 2 estimates, starting at rig_model's and the contract's values. `discrete_model()`: the linear model **evaluated from `rig_model.Rig.step`** around an operating point and composed over the decision period. It equals 300 one-second rig steps to 1e-6 K on the hot tank, and within 0.07 K on the cold tank (Peltier efficiency linearised at the current lift). `loop_coeffs()`: T_drive from `rig_model.Rig.loop` |
| `edge_ai/estimator.py` | Stage 1: Kalman filter on [hot layers top → bottom, T_cold], with the model above. Stage 2: RLS with forgetting (Haffouz's `rls.RLS` core) on UA_hot, the pipe-leg UA, the drive-exchanger UA, cold-tank UA (+K_back) and the Peltier η. COP is **not** estimated (circular, see `docs/edge-ai/MISMATCH_PLAN.md`). Only window pairs with steady inputs update the RLS |
| `edge_ai/rig_mpc.py` | MILP (HiGHS) in duties, one solve per pump_1 duty in `{0, 0.6, 0.9}`, the cheapest kept (contract v4: a duty that moves water stays ≥ 0.55 so pipe_12 is inside the YF-S201 range, `flow_range_min` 1.0 L/min; checked at start-up). 5-min steps, 3 h horizon, every step its own decision (no move-blocking: with blocks the receding horizon kept postponing the reheat, see `results/2026-11-16_rejected_block3/`) |
| `edge_ai/gru.py` | Stage 3 forecaster interface, persistence baseline, optional GRU (PyTorch, lazy import). The planner runs on persistence; it refuses `gru` until a trained checkpoint exists |
| `edge_ai/planner_core.py` | Transport-free planner: `ingest(window, t)`, `decide(t)`, JSON checkpoint |
| `edge_ai/planner.py` | The NATS service (user `planner`, TLS) |
| `edge_ai/harness.py` | Validation track 1, "PlantSim in-process": Mayssam's `PlantSim` imported **unmodified**, plus a labelled keeper emulation outside it |
| `settings/planner.json` | Ceiling, bands, gates, horizon, pump candidates, pump_2's fixed duty; each with its source |
| `settings/tariff.placeholder.json` | **PLACEHOLDER, not a STEG tariff.** `tariff.flat.json` is the flat reference |

## Objective (decided at G1)

Keep both tanks in their bands at minimum electricity cost:
- **Contract v4 (integration):** 4 hot-tank layers from the contract; `T_drive` = the pipe inlet `meter_in_2.T_supply` (shared sensor); `P_peltier` read whatever its kind (estimated by default). Peltier gate = the STM32 hysteresis on that `T_drive`: step 0 allows a running Peltier down to `T_drive_min` (45 °C) and starts a stopped one from 46 °C; predicted steps plan at ≥ 46 °C.
- **Hot-tank ceiling, HARD:** T_top ≤ `T_max_mpc` = 55 °C on every predicted step. The plan keeps 0.5 K of headroom for model error (≤ 54.5 °C). `T_max_mpc` is read from the contract (`control.T_max_mpc`, v4); the 55 °C fallback in `planner.json` only covers a contract without it. If the tank is already above the ceiling, the heater is held at 0 until it is back under.
- **Hot floor, soft:** T_top ≥ `T_in_min` (40 °C).
- **Cold band, soft:** T_cold from `T_min + 1` (6 °C) to `T_cold_nominal` (12 °C).

The soft limits use slack with a heavy penalty, so the MILP is never infeasible; the plan aims 0.3 K inside them.

Safety rules:
- **Heater:** `cutoff_tripped` true or unknown ⇒ heater 0.
- **Chiller:** on only when T_drive is high enough (the STM32's release threshold, T_drive_min + 1, on the measured step 0; +2 K on predicted steps) and T_cold ≥ T_min + 1.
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

`results/2026-11-16/` ("PlantSim in-process", 24 h) holds `summary.md`, `summary.json` (with the stack commit hash and the exact command) and per-run CSV series at 60 s. On the live stack, Mayssam ran the planner when reviewing this branch on 2026-11-16 (before the changes listed in `docs/edge-ai/HANDOVER.md` §0): MPC solved in 3.8 s, the keeper accepted all 4 setpoints, the boards switched to remote with the planner's duties, and the twin mirrored them.

## Open questions

- **Youssef:** the official STEG tariff. Every cost here uses the placeholder; compare with the flat-tariff column.
- **Mayssam:**
  - contract v4 (4 hot-tank layers, `T_max_mpc`): the planner reads both from the contract and rig_model; the tests need their layer names updated;
  - whether pump_2 matters thermally on the physical rig;
  - a demand profile, if objective (b) is ever wanted.
- **Haffouz:**
  - agreement to drop the COP regression;
  - the STM32's real local fixed schedule (the simulator's `FALLBACK` is a stand-in);
  - whether the planner model should move to the STM32 later.

## History

Haffouz's first prototype (its own synthetic rig, RC model, Kalman filter, three-stage state and MPC) was removed from this package so there is one plant model. It is still on branch `haffouz/edge-ai` (`f9b7574`), and his recap is in `docs/edge-ai/HAFFOUZ_PROTOTYPE_RECAP.md`. This package keeps his RLS core (`rls.py`) and forecaster (`gru.py`). The planning notes for this work are in `docs/edge-ai/`.
