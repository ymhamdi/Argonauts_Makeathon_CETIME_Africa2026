# Branch survey and project map

> **Historical:** the branch survey of 2026-11-16 (contract v3). Current state: `edge_ai/README.md` and `docs/edge-ai/CONTRACT_ALIGNMENT.md` (contract v4).

Survey of every remote branch on 2026-11-16 (after `git fetch --all --prune`), written on
`mhamdi/edge-ai-planner`. Branches were read with `git log` / `git show`, never checked out.
Paths below are on the branch named in the heading; `file:line` refers to that branch's tip.

## Branches at a glance

| Branch | Owner (commit authors) | Tip, date | vs `main` | Status |
|---|---|---|---|---|
| `main` | Youssef El Mhamdi | `431adb6`, 2026-11-14 | — | LICENSE + root README only |
| `mayssam/trust-layer` | Mayssam Hergli (11 commits) | `ff0dbf7`, 2026-11-13 | +11 / −1 | Superseded: an ancestor of `mayssam/multi-node` |
| `mayssam/multi-node` | Mayssam Hergli (49 commits) | `b795ab6`, 2026-11-16 | +49 / −1 | **The live stack.** Working, many tests, dry run 16 Nov all PASS |
| `haffouz/edge-ai` | Mohamed Amin Haffouz (2 commits) | `f9b7574`, 2026-11-15 | +2 / 0 | `edge_ai/` package, tested on its own synthetic rig only |
| `ons` | Ons Sassi (3 commits) | `d107dfd`, 2026-11-16 | no merge base | **Tip is an empty tree** (see below) |
| `mhamdiyjarebfdash` | Youssef El Mhamdi (2) on top of Mayssam (49) | `5e3439c`, 2026-11-16 | +51 / −1 | Dashboard groundwork: `PRODUCT.md`, `.impeccable/config.json`; no UI code yet |
| `mhamdi/edge-ai-planner` (this branch, local) | — | `451c878` | = `multi-node` + merge of `haffouz/edge-ai` | Planner work starts here |

## main

- Purpose: landing branch. `README.md` (written 14 Nov) describes `mayssam/trust-layer` and `ons` as they were then.
- For the planner: nothing.
- Out of date: `README.md:14` still lists `ons` as holding `integration_machines_etapes_1_a_7/`, which the `ons` tip has deleted. It does not mention `multi-node` or `edge-ai`.

## mayssam/trust-layer

- Purpose: first version of the trust layer (13 Nov): Ed25519 envelopes, gateway, Merkle batches, Hedera, Neo4j, verifier, NATS + TLS infra, 5 handover docs.
- Status: fully contained in `mayssam/multi-node` (its tip is the merge base). Nothing unique left.
- For the planner: none directly; its `contract/site.example.json` (one site, 5 machines) is the **old** contract that `edge_ai/README.md` "Contract discrepancies" was written against.

## mayssam/multi-node (the live stack)

- Purpose: everything the demo runs. Contract v3 (`contract/site.example.json`: `machine_types`, 3 `sites`, 2 `pipes`, `control`), gateway with the verified feed, settlement, twin divergence and the setpoint keeper, the energy-balanced simulator, ESP32 signing component and UART spec, demo scripts.
- Key files:
  - Contract and docs: `contract/site.example.json` (`control` at :443-449), `docs/models.md`, `docs/variables.md`, `docs/uart.md`, `docs/dashboard-api.md`, `docs/run.md`, `docs/demo-checklist.md`, `docs/design/07_machine_variables_proposal.md` (Haffouz's variables, adopted in v3).
  - Gateway: `gateway/argogw/{keeper,settle,twin,service,ingest}.py`.
  - Simulator: `security/tools/rig_model.py` (physics + STM32 model), `security/tools/sim_nodes.py` (3 signed nodes over MQTT).
  - Scripts: `scripts/demo.py`, `scripts/demo_planner.py` (stand-in fixed planner).
- Status: working. 18 gateway test files, 11 security, 2 infra, 1 scripts. `docs/demo-checklist.md` reports a 16 Nov dry run, every step PASS.
- What it means for the planner, from the code:
  - **Inputs.** NATS user `planner` may subscribe to `*.verified`, `*.heartbeat`, `*.record`, `*.status`, `*.setpoint`, `proof.status`, settlement, `alert` and `_INBOX.>`. It may publish only `argonauts.<site>.<machine>.setpoint_request` for the actuators (`infra/gen_auth.py:75-81`).
  - **Request format.** The stand-in planner shows the exact request: `{"value", "ttl_s", "ts", "plan_id"}` through `nc.request`, every `decision_period_s` = 300 s, with ttl = `setpoint_request_stale_s` = 900 s (`scripts/demo_planner.py:47-56`, `:80-82`).
  - **Physics.** `rig_model.py:124-160`. Heater 70 % top / 30 % middle (:36). Pipe and drive exchanger, quasi-static (`loop()` :110-122). `T_drive` = (T_s2 + T_r2)/2 (:158). Peltier real cooling `max(0, 0.7 − 0.02·lift)·P_pelt − 0.2·lift` (:151). `pump_2` duty is passed in but unused by `step()`.
  - **Ground-truth constants the contract does not carry.** `UA_LEG`, `UA_DRIVE`, `K_MIX`, `HEATER_TO_TOP`, Peltier η and `K_BACK` (:33-38).
  - **STM32 model** (`rig_model.py:172-232`). boot_safe, then remote, then local_fallback after 60 s. Heater inhibited at T_top ≥ T_max − 1 (released 2 K lower). Chiller inhibited at T_drive < T_drive_min or T_cold ≤ T_min. Fallback schedule: heater 0.6, pumps 0.5, chiller 0.25 (:47).
  - **The simulator runs in wall-clock time.** `PlantSim` advances to `time.time()` in 1 s steps, publishes every 5 s and catches up at most 6 h (`sim_nodes.py:68`, :106, :228-235, :437). `PlantSim` takes `t0`, `plan`, `setpoint()`, `advance()` and `window()` and can be driven in-process without NATS.
  - **Ambient.** A ±0.6 K sine with a 2 h period around 24 / 23 °C (`rig_model.py:41-43`, :54-55). No daily cycle, no cold demand, no tariff in the simulator.
- Overlaps / conflicts:
  - With `haffouz/edge-ai`: both model the same rig differently (the 8 mismatches in brief v1, all confirmed here).
  - With `mhamdiyjarebfdash`: none (that branch only adds two files on top of this one).

## haffouz/edge-ai

- Purpose: three-stage state estimator (Kalman, RLS, GRU) and a heat MPC (`edge_ai/`), built against a task spec plus his own synthetic rig (`edge_ai/sim.py`). Recap: `edge_ai/RECAP.md`, design: `edge_ai/README.md`.
- Key files:
  - `edge_ai/edge_ai/config.py`: contract names, priors, noise.
  - Estimators: `kalman.py`, `rls.py`, `gru.py` (PyTorch, optional).
  - `state.py`: `ThreeStageState`, `mpc_inputs()`, checkpoint.
  - `mpc.py`: `HeatMPC`, MILP via HiGHS or OSQP.
  - `sim.py`, `examples/closed_loop.py`, `tests/` (24 tests; `test_gru.py` skips without torch, one `slow` closed-loop test).
- Status: works on its own sim (his numbers: −22 % cost vs thermostat, about 2 K cold-tank overshoot). Not connected to NATS.
- What it means for the planner: the core to adapt. Its contract assumptions are partly outdated:
  - **Fixed by v3:** `P_heater`, `T_top`/`T_mid`/`T_bot`, `T_cold`, `T_drive`, `Q_cold`, `cutoff_tripped`, `pump_2`.
  - **Still wrong:** T_amb machine ids (`config.py:127-128` `node1`/`node2` vs `ambient_1`/`ambient_2`), `pump_1.flow_rate` (live it is `meter_out_1.flow`, `config.py:121`), heater node (`config.py:73` bottom vs rig top/middle), MPC step 900 s (`mpc.py:41`) vs contract 300 s, the cold-side physics (mismatches 1–3), and the price (no tariff).
- Overlaps / conflicts: none at file level (new `edge_ai/` folder; it merged cleanly into this branch). Semantic conflict: `edge_ai/sim.py` must never be used as evidence about the stack.

## ons

- History: `cdd3cde` "first" (14 Nov) added `integration_machines_etapes_1_a_7/` (8 machine families, JSON schema validation, physical compatibility rules, controlled integration, Flask UI) plus a committed `.venv/`. `8db8920` "Suppression" (14 Nov) removed the `.venv/`. `d107dfd` "dashboard" (16 Nov 15:28) **deleted every remaining file**: 25 files, −5,899 lines. The tip now has no files.
- The branch has no common history with `main` (`git merge-base` finds none).
- For the planner: nothing. The toolkit's asset schema (`asset_type`, `site_id: SITE-001`) is separate from `site.json`. `docs/design/07_machine_variables_proposal.md` on `multi-node` proposes that `site.json` wins.
- Question for Ons: was the deletion intended (work moving elsewhere, e.g. a dashboard), or should `8db8920` be restored?

## mhamdiyjarebfdash

- Purpose: groundwork for the live dashboard. `PRODUCT.md` (users, purpose, labelling rules, evidence) and `.impeccable/config.json` on top of `multi-node`.
- For the planner: none. `PRODUCT.md` "Undecided" already notes that the fixed-vs-MPC comparison has no data source until the planner runs.

## Contradictions with brief v1

The brief's facts all check out against the code. The survey adds facts v1 did not state:

1. **Validation duration.** The simulator is wall-clock (`sim_nodes.py:106`, :228-235), so v1 Task 6's "same simulated period" through `demo.py sim` costs that much real time. 24 h of simulated rig = 24 h of running. An accelerated, in-process run of Mayssam's own `PlantSim` (unchanged) is possible; see the mismatch plan.
2. **More planner inputs.** The planner user may also read heartbeats (the STM32 mode), status, records, settlements and alerts (`infra/gen_auth.py:78-80`), not only `*.verified`.
3. **Little for Stage 3 to forecast in the simulator.** It has no cold load (`pump_2` has no thermal effect) and an ambient sine with a 2 h period, not a day (`rig_model.py:41-43`). The `d_cold` and T_amb forecast targets carry almost no signal there.
4. **`edge_ai` checked against the wrong contract.** `edge_ai/README.md` "Contract discrepancies" compares against the old `trust-layer` contract. Most of its items are resolved by v3 on `multi-node` (see the haffouz/edge-ai section above).

## Project map

```
site1 (esp32-01, measured)        pipe_12 (physical, ~5 % loss)        site2 (esp32-02, measured)
heater_1 -> tank_hot_1 -> pump_1 -> meter_out_1 ==================> meter_in_2 -> chiller_1 drive side
                                                                     chiller_1 Peltier -> tank_cold_1, pump_2
site3 (esp32-03, simulated twin)  <== pipe_13 (virtual, settlement_sim only)
   twin_heater_1, twin_tank_hot_1, twin_chiller_1, twin_tank_cold_1, meter_in_3, ambient_3
```

### NATS subjects (`argonauts.<site>.…`, `docs/dashboard-api.md` §2)

| Subject | Producer | Readers |
|---|---|---|
| `<machine>.telemetry` | ESP32 (raw, unverified) | gateway, devwatch only |
| `<machine>.verified` | gateway, after every check | planner, dashboard, aas |
| `<machine>.heartbeat` | ESP32 (`{"mode": …}`) | planner, dashboard |
| `<machine>.status` | gateway | planner, dashboard |
| `<machine>.record` | gateway, per closed period | planner, dashboard, aas |
| `proof.status`, `settlement` / `settlement_sim`, `alert`, `security.reject` | gateway | dashboard (planner: all but rejects) |
| `<machine>.setpoint_request` | planner | keeper |
| `<machine>.setpoint` | keeper (every 10 s) | ESP32 → STM32, planner, dashboard |

### Where each quantity comes from (contract v3, `machine_types` + per-machine overrides)

| Machine | Measured | Estimated (formula) | Emulated / status |
|---|---|---|---|
| heater_1 | `P_heater` W, `duty` | — | `cutoff_tripped` is a **status** bit (KSD301) |
| tank_hot_1 | `T_top`, `T_mid`, `T_bot` °C | — | — |
| pump_1 | `duty`; `flow_rate` = **shared** flowmeter `meter_out_1.flow` | `P_pump` = P_nominal × duty (optional) | — |
| meter_out_1 / meter_in_2 | `flow` L/min, `T_supply`, `T_return` °C | — | — |
| ambient_1 / ambient_2 | `T_amb` °C (one DS18B20 per node) | — | — |
| chiller_1 | `T_drive` °C, `P_peltier` W, `duty` | `Q_drive` = ṁ·c_p·ΔT from `meter_in_2`; `COP_used` (= COP_nominal) | `Q_cold` = COP_used × Q_drive: the **emulated** absorption chiller, not the Peltier's real cooling |
| tank_cold_1 | `T_cold` °C | — | — |
| pump_2 | `duty` | `P_pump` (optional), `flow_rate` (optional, `null`: no flowmeter) | — |
| site3 `twin_*`, `meter_in_3`, `ambient_3` | — | — | **simulated** predictions (`source: simulated`), even where the type says `measured` |
| heater_1 / chiller_1 | — | — | stand-ins: heater for the CHP heat output, Peltier for the absorption chiller |

Actuators (keeper-accepted): `heater_1`, `pump_1` (site1), `chiller_1`, `pump_2` (site2). Duty 0..1. Decision period 300 s, keep-alive 10 s, STM32 timeout 60 s, plan stale after 900 s (`contract/site.example.json:443-449`).

## Update 2026-11-16 17:53

- `nouvelle-version` (Ons, `d845e05`, 17:26, "ya mayssem hani pushit"): new branch with no common history. It holds `argonauts_aas_v3/`, Ons's AAS / OPC UA / dashboard tool rebuilt on **Mayssam's contract v3**: its `contract/site.json` is JSON-identical to `contract/site.example.json`, plus `contract_v3.py` and a NATS feed (`nats_feed.py`). It supersedes `ons` (`6a2de6a`, `argonauts_aas/` with its own 4-layer `site.json`).
- Decision (Youssef): Mayssam's contract v3 is the single source, so the hot tank has 3 layers. See `docs/edge-ai/CONTRACT_ALIGNMENT.md`.
