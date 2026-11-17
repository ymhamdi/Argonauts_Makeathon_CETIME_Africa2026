# Handover: edge-AI planner (branch `mhamdi/edge-ai`)

## 0. Update, 2026-11-16 night: contract v4

The planner runs on contract v4 (`mayssam/integration`, merged into this branch): 4 hot-tank
layers, `control.T_max_mpc` 55 °C (no fallback), `T_drive` = `meter_in_2.T_supply`, the STM32
Peltier gate 45/46 °C and pump_1 `{0, 0.6, 0.9}` as requirements. Mayssam's last review points:

- **Tank coasting to ~44 °C: fixed** (`8c1ee92`). The plan aimed exactly at the STM32
  thresholds and the real inlet landed just under them, so the Peltier stayed off for hours. The
  plan now aims 0.5 K above them and keeps a soft T_drive floor at 46.8 °C.
- **Solve times: 6.3–7.7 s → median 0.55 s** (1 % MIP gap, candidates in parallel, tight big-M).
- **24 h v4 validation:** `edge_ai/results/2026-11-16_v4/` (MPC −21 % electricity, both tanks
  100 % in band, Peltier never cut). Details: `docs/edge-ai/CONTRACT_ALIGNMENT.md`.

## 0a. Update, 2026-11-16 evening (after Mayssam's first review)

Sections 1–10 below are the handover written **before** the planner existed; they are kept as the record of the decisions. Since then the planner was built (`5636cbb`) and Mayssam's four review points were applied:

1. **Hot ceiling is HARD at `T_max_mpc` = 55 °C** (was a soft 58 °C band). It is read from the contract (`control.T_max_mpc` since v4; the temporary 55 °C fallback is gone).
2. **One plant model:** the planner's linear model is evaluated from `security/tools/rig_model.py` (`Rig.step`, `Rig.loop`, `RigParams.from_index`, its constants). `settings/priors.json` and the hand-written equations are gone. Any number of hot-tank layers works (v4 has 4), provided rig_model and the contract agree.
3. **Haffouz's synthetic prototype removed from the package** (it stays on `haffouz/edge-ai`). `rls.py` is reduced to the RLS core; `gru.py` stays, and its test now trains on rig_model data.
4. **Notes moved** from `notes/` to `docs/edge-ai/`; the root README is updated.

For the current state, read `edge_ai/README.md` first.

From Youssef El Mhamdi, 2026-11-16. Read this first, then `docs/edge-ai/BRANCHES.md` and `docs/edge-ai/MISMATCH_PLAN.md`.

**Goal of the work.** Turn Haffouz's `edge_ai/` (three-stage state estimator + MPC) into the real planner of Mayssam's live stack:
- read verified telemetry,
- send `setpoint_request`s every 300 s,
- show "fixed plan vs MPC" with honest numbers.

The critical path is the planner plus its validation. Public-data work (Phase 1 / Phase 3) must never block it.

## 1. Where things stand

| Phase | Status |
|---|---|
| **Phase 0**: branch survey, venv, tests, mismatch plan | **Done**, passed gate G1 (decisions in §4) |
| **Phase 2**: implement the planner (SiteConfig factory, rig-consistent model, MPC in duties, `planner.py`) | **Not started.** Next job, see §5 |
| **Track 1 validation**: PlantSim in-process | **Not started.** After Phase 2, see §6 |
| **Track 2 validation**: live NATS stack | **Blocked**: no device keys on this laptop (§7) |
| **Phase 1**: public-dataset shortlist, gate G2 | **Not started.** Research only, nothing downloaded before G2 (§8) |
| Phases 3–4: data pipeline, GRU, final report | Later |

Commits on this branch so far:
- `451c878`: merge of `origin/haffouz/edge-ai` into `origin/mayssam/multi-node` (no conflicts).
- `06193bc`: `docs/edge-ai/BRANCHES.md`, `docs/edge-ai/MISMATCH_PLAN.md`.
- `3805d6f`: Phase 0 test results.
- This file.

No code has been changed yet.

## 2. Setup (Windows, PowerShell or Git Bash)

Python is not installed system-wide; use `uv`. The repo sits in OneDrive, which refuses hard links (os error 396), so **set `UV_LINK_MODE=copy`**.

```sh
# from the repo root
export UV_LINK_MODE=copy                      # PowerShell: $env:UV_LINK_MODE = "copy"
uv venv --python 3.12 .venv
uv pip install --python .venv/Scripts/python.exe -e "./security[tools]" -e ./gateway -e "./edge_ai[test]" bcrypt pytest
echo /.venv/ >> .git/info/exclude             # keep the venv out of git (local only)
```

Versions used: Python 3.12.15, numpy 2.5.5, cvxpy 1.9.3 (solvers CLARABEL, SCS, SCIPY, HIGHS, OSQP). torch is not needed until Phase 3; the GPU is an RTX 5050 (sm_120), so torch must come from the CUDA 12.8+ index.

Tests:

```sh
(cd edge_ai && ../.venv/Scripts/python.exe -m pytest -q)       # 22 passed, 1 skipped (no torch), ~70 s
.venv/Scripts/python.exe -m pytest security/tests gateway/tests infra/tests scripts/tests -q
```

Phase 0 result: 299 passed, 18 skipped, 0 failed. Every skip needs a native binary or a live service; see `docs/edge-ai/MISMATCH_PLAN.md` "Phase 0".

## 3. The two pieces you are joining (short version)

- **The stack** (`mayssam/multi-node`, Mayssam's):
  - Contract v3: `contract/site.example.json`, `control` at :443-449, decision period 300 s.
  - Simulator: `security/tools/rig_model.py` (physics + STM32 model) and `security/tools/sim_nodes.py` (`PlantSim` + signed MQTT nodes).
  - Keeper: `gateway/argogw/keeper.py`. Stand-in planner: `scripts/demo_planner.py`.
  - Docs: `docs/models.md` §1 (planner → keeper), §2–3 (rig and STM32 models).
- **The estimator + MPC** (`edge_ai/`, Haffouz's): `config.py`, `thermal.py`, `kalman.py`, `rls.py`, `gru.py`, `state.py`, `mpc.py`, `sim.py`. His −22 % cost figure comes from **his own** `sim.py` and is never evidence about the stack.
- **The plant the planner controls** (all in `rig_model.py`):
  - Heater: 300 W × duty, 70 % into the top layer, 30 % into the middle (:36).
  - Hot tank: 3 layers. The pipe draws from the top and the return enters the bottom.
  - pump_1: flow = 2 L/min × duty. The pipe and the node-2 drive exchanger are quasi-static (`loop()`, :110-122).
  - `T_drive` = (T_s2 + T_r2)/2 (:158).
  - Peltier: 60 W × duty; real cooling is `max(0, 0.7 − 0.02·lift)·P − 0.2·lift` (:151). The emulated `Q_cold` (COP × Q_drive, signed by the ESP32) does not cool anything.
  - pump_2: **no thermal effect** (`step()` :124-160 never reads it).

## 4. Decisions already taken (G1, by Youssef)

1. **Validation, both tracks.**
   - Main evidence: an **in-process run of Mayssam's `PlantSim`, imported unmodified** from the stack. Never copy or fork it. Every results file carries the `origin/mayssam/multi-node` commit hash (currently `b795ab6`).
   - Fixed plan and MPC runs share the start state, sim time step, ambient, load profile and seed. Simulate **24 h**. The MPC decides every **300 s of simulated time**. If `PlantSim` forces something else, report it.
   - Wherever `PlantSim` leaves out the keeper's TTL or the STM32 clipping and interlocks, emulate it in a **thin wrapper outside `PlantSim`**, following `docs/models.md` §1/§3, and label it.
   - Short **real-time NATS runs** are the end-to-end check. Compare them with the in-process run over the same window (same start, same plan), with a stated tolerance, before trusting the 24 h numbers.
   - Label every result by track ("PlantSim in-process" or "live NATS stack") and never mix the two.
2. **Objective (a) only.**
   - Keep both tanks in their bands at minimum electricity cost. The bands are **soft constraints with slack and a heavy penalty**, so the MILP is never infeasible; report the slack used.
   - Log `chiller_1.Q_cold` (emulated cold) as a KPI only. Optimising it (option b) comes later, and only if Mayssam and Haffouz agree a demand profile written down in `docs/edge-ai/`.
   - The tariff is a placeholder, so also report what does not depend on it: electrical Wh per actuator and in total, time in band, largest violation, and the **cost under a flat tariff**.
   - The fixed plan gets the same metrics and the same tariff.
3. **pump_2 fixed at 0.6.**
   - 0.6 = `DEMO_PLAN` in `security/tools/rig_model.py:50`, which `scripts/demo_planner.py` imports at :29 and sends at :77 (docstring :11).
   - Make it a config value whose comment cites `rig_model.py:124-160` (no thermal effect in the simulator).
   - Still send its `setpoint_request` every period so the keeper keeps the plan alive.
4. **Device keys: do not generate your own** (§7).

## 5. Next job: Phase 2, implement the planner (on this branch, inside `edge_ai/`)

Follow `docs/edge-ai/MISMATCH_PLAN.md` (the decision table for all 8 mismatches). Concrete starting points in Haffouz's code:

| Change | Where today |
|---|---|
| `SiteConfig.from_contract(path)` | Read layer variables from type/variant, ambients per site (`ambient_1`, `ambient_2`), `shared_sensor` (pump_1 flow = `meter_out_1.flow`), `kind`/`optional`, actuators = machines with a `duty` variable, params from `params.*.value`. Replaces the hand-coded defaults in `edge_ai/edge_ai/config.py:99-128` (wrong today: heater node `:73`, pump_1 `flow_var` `:121`, `node1`/`node2` T_amb `:127-128`) |
| Rig-consistent thermal model | `thermal.py:56-92`: heater column (:79) → split vector. Advection (:81-87) → pipe draws from the top; return enters the bottom at `T_r1`, which is affine in `T_top` for a fixed flow. The `Q_cold` columns (:88-91) → Peltier cooling `η(lift)·60·duty − K_back·lift`, linearised at the current lift |
| Stage 1 measurement model | `kalman.py:49-56`, :65: `T_drive` is no longer "top layer + offset" but the affine pipe/exchanger expression. Inputs :100-104: replace `Q_cold` with `P_peltier`; use the measured `meter_out_1.T_return` where it helps |
| Stage 2 regressions | `rls.py:1-16`: drop the COP/Q_cold regression (circular). Estimate UA_hot, the pipe loss UA_leg (`meter_out_1` vs `meter_in_2`), UA_drive (`Q_drive` vs `T_drive − T_amb2`), UA_cold, and Peltier η and K_back. Keep the `RLS` core class (:42-64) |
| MPC in duties | `mpc.py`: `MPCConfig` dt 900 (:41) → `control.decision_period_s` (300), horizon from config (default 6 h = 72 steps, move-blocking by 3). Decisions :146-152 → heater duty, chiller duty + binary `z`, with pump_1 duty **fixed per solve, enumerated over a small set** and the cheapest kept. `T_drive` constraint :154-178 → affine pipe model, on ⇒ `T_drive ≥ T_drive_min + 1` and `T_cold ≥ T_min + 1` (the STM32 release thresholds, `rig_model.py:225-231`). Cost :195-204 → price × (300·h + 60·c + 6·d_p1 + 6·0.6) W. `setpoints()` :86-92 → duties for the 4 actuators |
| `mpc_inputs()` | `state.py:125-157` |
| Priors | New `edge_ai/settings/priors.json`, each value with its source: `UA_LEG` 0.19, `UA_DRIVE` 6.5, `K_MIX` 2, `HEATER_TO_TOP` 0.7, Peltier η0 0.7 and slope 0.02, `K_BACK` 0.2 (`rig_model.py:33-38`, `docs/models.md` §2). Also plan runs with deliberately wrong priors (±30 %) |
| Tariff | New `edge_ai/settings/tariff.placeholder.json`, labelled **PLACEHOLDER, not a STEG tariff** (peak 10:00–16:00 0.5, off-peak 0.1 per kWh, from `edge_ai/examples/closed_loop.py:27-31`), plus a flat tariff for comparison |
| `edge_ai/edge_ai/planner.py` | NATS user `planner` over TLS (`infra/nats/certs/ca.pem`). Subscribes to `argonauts.<site>.*.verified` (+ heartbeat/status for the STM32 mode; allowed by `infra/gen_auth.py:75-81`); body = `json.loads(msg["body"])`, `ts` in ms. Every 300 s, `nc.request("argonauts.<site>.<machine>.setpoint_request", {"value", "ttl_s": 900, "ts", "plan_id"})` for heater_1, pump_1, chiller_1, pump_2; check `{"ok": ...}` (pattern in `scripts/demo_planner.py:47-56`). JSON checkpoint every 15 min, clean shutdown, **no secrets in logs**. Solver failure ⇒ send nothing and log it (the keeper keeps the last plan ≤ 15 min, then the STM32 falls back) |
| Stage 3 | Pluggable: `persistence` (default) or `gru` (only with a trained checkpoint and torch). The planner must run without torch |

Write tests for every new piece. Keep Haffouz's own tests and `sim.py` working (or keep his model available alongside), and never use `sim.py` as evidence about the stack.

## 6. Track 1 harness (in-process PlantSim): facts checked in the code

- Import `PlantSim` from `security/tools/sim_nodes.py` (add `security/` and `security/tools/` to `sys.path` as that file does). Do not modify it.
- Constructor (`sim_nodes.py:101-103`): `PlantSim(index=None, rng=random.Random(seed), t0=<fixed epoch>, plan=None, warm=True, keepalive_s=10, timeout_s=60)`.
  - `plan=None`: no built-in plan feed, so setpoints come only through `plant.setpoint(machine, value, t, ttl_s)` (:137).
  - `warm=True`: settles the rig for 6 h on `DEMO_PLAN` before `t0` when `plan` is `None` (:124-128). Identical start for both runs if `t0` and the seed match.
  - Ambient depends on absolute `t` (`rig_model.py:54-55`), so fix `t0`.
- Loop: `vals = plant.window(t)` every 5 s of simulated time (:237). It advances the 1 s physics to `t` and returns each machine's 5 s window, the ESP32 estimates included (`Q_drive`, `COP_used`, `Q_cold`).
- **Included in PlantSim:** STM32 clipping to [0, 1] (`rig_model.py:192`), the `boot_safe` → `remote` → `local_fallback` timeout (:199-202), and all interlocks (`applied()` :212-232).
- **Not included (emulate in a labelled wrapper):** the keeper. It validates requests, re-sends the current setpoint every 10 s with `ttl_s` 60, and stops 900 s after the planner's last request (`docs/models.md` §1, `docs/dashboard-api.md` §10).
- Ground truth for metrics: `plant.energy` (true integrals in J: `P_heater`, `P_peltier`, `Q_sent`, `Q_drive`, …, :181-184), `plant.duty` (applied duties, :186), `plant.rig.T` / `plant.rig.T_cold`. Pump energy = `P_pump` (6 W × duty) from the windows.
- The fixed-plan run is the same harness with `DEMO_PLAN` sent every 300 s.
- Save raw logs + a script that regenerates every number in `edge_ai/results/<date>/`, labelled "PlantSim in-process", with the stack commit hash.

## 7. Blocker: track 2 (live NATS) needs Mayssam's dev setup

- The repo bootstraps `infra/.env` and NATS users (`python infra/gen_auth.py`) and the TLS certs (`sh infra/gen-certs.sh`), see `docs/run.md:21-22`. It has **no bootstrap for device keys**: they come only from `security/keytool.py gen`, which writes the tracked `security/devices.json` (`security/README.md:6-7`).
- **Do not generate keys or touch `devices.json`.** Youssef is asking Mayssam for the dev setup. Once it arrives, follow `docs/run.md` §1–2: `demo.py start --no-planner`, `demo.py sim`, then run the planner.
- Keys, passwords and certs never go into git, logs or messages.

## 8. Phase 1: dataset shortlist (research only, then gate G2)

Deliverable: `edge_ai/datasets/SHORTLIST.md`, a table with name, URL/DOI, exact licence, size, variables and units, time step, period, which stage it serves, how it would be used, limits, and use / maybe / skip.

Check each candidate yourself:
- Open-Meteo archive (Tunis 36.81 N, 10.18 E).
- Building Data Genome 2 (chilledwater / hotwater; hot-climate sites).
- Honda R&D Europe CHP building (Dryad 10.5061/dryad.73n5tb363).
- Izmir solar process heat + absorption chiller (Zenodo 10.5281/zenodo.18798441, CC BY-SA 4.0).
- Campus 20-year CHP / absorption system (Sci Data 10.1038/s41597-024-04244-6).
- Eurac KOOLTANK (Mendeley 10.17632/t2vr872rjv.2).
- 150 L horizontal heater stratification (10.17632/ddmv4w434g.1).
- 150 L standby loss (10.17632/pbgrmwf7k7.1).

Also look for better matches: chilled-water tank data, absorption chiller part-load data with generator temperatures, Tunisian sources (ANME, STEG, CETIME, INS).

Rules:
- **Nothing downloaded before G2**, except format checks under 5 MB.
- Skip anything behind a login or with an unclear licence.
- Public data gives shapes and offline checks only, never claims about our rig.
- Tariff: search **once** on steg.com.tn and in JORT. Show any official dated document to Youssef before using it; otherwise keep the placeholder.

Be aware: the simulator has no cold demand and an ambient sine with a 2 h period (`rig_model.py:41-43`), so the Stage 3 targets carry little signal there. Persistence will probably stay the default, and that is an acceptable outcome.

## 9. Rules and gates

- **G2**: Youssef approves the dataset list before any download.
- **G3**: Youssef's OK before any push, any change to `contract/`, `gateway/`, `security/` or `infra/` (write proposals in `docs/edge-ai/` instead), or any change to someone else's branch.
- Work and commit often on `mhamdi/edge-ai`.
- Facts only from code, docs and sources you opened (cite file:line or URL/DOI). Never invent data, numbers, licences or column meanings. Every number states its data, run and assumptions.
- Don't touch hardware or firmware code.

## 10. Open questions

- **Youssef:** the official STEG tariff (until then, placeholder).
- **Mayssam:**
  - the dev setup (device keys) for the live NATS track;
  - whether `pump_2` matters thermally on the physical rig (if yes, revisit after the demo);
  - a demand profile, if option (b) is ever wanted.
- **Haffouz:**
  - agreement that Stage 2 drops the COP regression;
  - whether the GRU should target exogenous signals only;
  - the STM32's real local fixed schedule (the simulator's `FALLBACK` at `rig_model.py:47` is a stand-in).
- **Ons:** the `ons` branch tip (`d107dfd`, "dashboard") deleted every file. Was that intended? The integration toolkit is still at `8db8920`.
