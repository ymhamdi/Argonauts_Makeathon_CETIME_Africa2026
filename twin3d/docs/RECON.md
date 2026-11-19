# Recon (M0): what twin3d imports, and what the brief needs adjusted

*18 Nov 2026, `main` @ `6ea14bc` (PRs #7, #8, #9 merged). Read in the brief's §1 order. Nothing below is
copied into twin3d: each line is a module it **imports**.*

## What exists, and what twin3d takes from it

| Layer | Source (import, never copy) | What the twin uses |
|---|---|---|
| Contract | `contract/site.example.json` v4 via `argosec.siteconfig` (`machine_index`, `site_index`); roles via `edge_ai.rig.RigSpec.from_contract()` | site1 (esp32-01, measured): `heater_1`, `tank_hot_1` (T_top / T_upper / T_lower / T_bot), `pump_1`, `meter_out_1`, `ambient_1`, `teg_1`. site2 (esp32-02, measured): `chiller_1`, `tank_cold_1`, `pump_2`, `meter_in_2`, `ambient_2`. site3 (esp32-03, **simulated**): `twin_*`, `meter_in_3`, `ambient_3`. `pipe_12` physical (5 % expected loss), `pipe_13` virtual. `control`: 300 s decisions, 10 s keep-alive, 60 s timeout, 900 s request TTL, `T_max_mpc` 55 °C |
| Plant | `security/tools/rig_model.py` | `Rig.step` (1 s, energy terms per step in `Rig.last`), `Rig.loop` (pipe legs `exp(−UA_leg/G)`, drive exchanger), KSD301 (opens 60, closes 50). `Stm32`: `boot_safe` → `remote` → `local_fallback` (60 s); interlocks heater 59/57 °C, Peltier `T_drive` 45/46 °C and `T_cold` 5/6 °C, missing sensor → 0; fallback is now a **thermostat** (heater 1.0 on ≤ 50, off ≥ 53; Peltier 0.5 on ≥ 12, off ≤ 10; pumps 0.6) |
| Simulator | `security/tools/sim_nodes.PlantSim` | real rig + twin rig (UA +10 % / UA_drive −3 %), the 3 STM32s, `window(t)` = exactly what each ESP32 signs, `energy` integrals, knobs `overclaim_pct`, `twin_offset`; twin takes the board's applied duty in `local_fallback` |
| Planner | `edge_ai.planner_core.Planner` (`ingest`/`decide` → `Decision`), `edge_ai.harness` (`KeeperEmulation`, `run`) | `Plan.duties` (step 0), `Plan.T_pred` (5 states × 37 steps), `solve_time_s`, `slack_K`, `rules`, `notes`; `harness.run` is the reference of the zero-physics test (`edge_ai/results/2026-11-16_v4`: MPC 4463 Wh vs fixed 5645 Wh) |
| Firmware (optional) | `firmware/tests/sil` (`fwnode` = control.c + node_app.c + uart_proto + window + node_logic + argonauts_sign, built in WSL with libsodium) | "firmware-in-the-loop" boards; a 5000-step lockstep test already shows `rig_model.Stm32` ≡ `control.c` |
| Twin monitor | `gateway/argogw/twin.TwinMonitor`, `cusum_step` | same-window pairs (2.5 s); CUSUM per unit k / h: °C 1 / 12, W 12.5 / 150, L/min 0.15 / 1.8, ratio 0.05 / 0.6; raised S > h, cleared S < h/2; board-decided duty/power not compared in `local_fallback` |
| Proof | `argosec` (envelope, records, Merkle), `argogw` gateway (its tests run it with `FakeAnchor` / `FakeGraph` and ephemeral keys), `security/verify.py` (UNTOUCHED / TAMPERED) | in-process: real verification, records and roots, labelled "local, not anchored"; Hedera only in live mode |
| Dashboard | `docs/dashboard-api.md` (`/ws`: `hello`, `state`, `pts`), `dashboard/web/style.css` tokens, `dashboard/web/fonts` (Barlow 400/500/600, OFL), `dashboard/web/store.js` (`soc`, `heatColor`) | palette (light and dark): heat `#e8590c`, cold `#1971c2`, ai `#0b7285`, proof `#6741d9`, ok `#2b8a3e`, caution `#c26a00`, warning `#c92a2a`, sim `#8e7cc3`; SOC indicatif (hot: mean of 4 layers, 40 → 55 °C; cold: T_cold 18 → 5 °C); parity tests can run `store.js` with node (v24 here) |
| Demos | `scripts/demo.py` | control knobs `overclaim`, `twin_offset`, `cut`, `stop`; `tamper` = replayed, altered, forged packets; `drift` = twin bias under 2 °C; `badconfig` = config check |
| Hardware | `docs/handover/04_hardware.md`, contract params | only volumes are given: hot tank 2 L (datasheet), cold tank 1 L (design); every other dimension will be **approx.** |

## Findings that change the brief (decisions for CHECKPOINT 1)

1. **`fallback_twin_side_effect` is no longer reproducible on `main`.** `docs/runs/2026-11-18/README.md`
   still says "open", but `bfe4b38` (PR #9) fixed both sides: the twin follows the board's signed duty in
   `local_fallback`, and the gateway no longer compares board-decided duty/power there. Reproducing the
   alert would mean patching stack code. Proposal: the scenario asserts **no** divergence with both boards
   in fallback, captioned "corrigé le 18 nov. (bfe4b38)".
2. **Planned duties over the horizon are not exposed**: `Plan.duties` is step 0 only. The predicted
   `T_drive` needs no change (`edge_ai.rig.loop_coeffs` applied to `T_pred`, the MPC's own law). Proposal:
   one minimal, separate `edge_ai` commit adding `Plan.U_pred` (the solver's `h`, `c`, pump sequence).
3. **Water colour along a pipe leg:** `Rig.loop` returns the leg ends only. Intermediate points come from
   the same function with the leg's `UA_leg` scaled to the fraction travelled (`dataclasses.replace`), with
   a test that the full fraction equals `T_s2` exactly. No change to `rig_model`.
4. **`fouling`:** `edge_ai/health.py` is not on `main` (branch `mhamdi/edge-ai`): the scenario shows the
   Stage 2 `UA_drive` estimate following the injected drop and says the alert is pending a merge.
5. **Zero-physics test:** `harness.run` returns totals, not per-window state. The in-process source will
   use the same building blocks in the same order (`PlantSim`, `KeeperEmulation`, `Planner`), and the
   test compares its totals with `harness.run` at the same commit and seed, to the last digit.
