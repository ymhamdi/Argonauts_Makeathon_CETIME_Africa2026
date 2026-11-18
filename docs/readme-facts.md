# README facts: every number and claim, with its source

The root `README.md` uses only facts from this table. Each row gives the value, where it comes
from (a file on `main`, or the exact command that produced it) and its status:

- **main**: in a file on `main`.
- **run 18 Nov**: produced by the command shown, on 18 Nov 2026, on `main` @ `6ea14bc`.
- **branch**: only on a branch that is not merged yet. The README may show it only as *in review*, with a link.
- **capture**: read on a committed dashboard screenshot (file given). No fresh capture was taken for this README (18 Nov: skipped); the screenshots are the team's runs of 17 and 18 Nov.

## The project

| # | Claim | Value | Source | Status |
|---|---|---|---|---|
| P1 | Team and event | ARGONAUTS, INSAT · IEEE IAS INSAT SBC; MAKEATHON AFRICA 2026 (17–19 Nov 2026) and the IEEE TSYP14 IAS Challenge (final 12 Dec 2026) | current `README.md` line 3; `docs/handover/01_trigeneration.md` §B4 | main |
| P2 | Nodes | 3 sites: `site1` and `site2` `source: measured` (STM32 + ESP32 each), `site3` `source: simulated` (the digital twin) | `contract/site.example.json`, `sites[].source`, `sites[].hardware` | main |
| P3 | Machines | 17 machines (6 + 5 + 6) of 7 machine types | `contract/site.example.json`, `sites[].machines`, `machine_types` | main |
| P4 | Contract version | v4, the single source of truth for machines, variables, units and parameters | `contract/site.example.json` `version`; `contract/README.md` | main |
| P5 | Shared pipe | `pipe_12` site1 → site2, physical; `pipe_13` site1 → site3, virtual (twin) | `contract/site.example.json`, `pipes` | main |
| P7 | Power | `teg_1`, a thermoelectric generator on the hot tank: `V_teg` (V, optional), "logged only: not in any energy balance, control, settlement or check" | `contract/site.example.json` `machine_types.teg.description` | main |
| P8 | Team roles | the §B3 table, quoted as written ("latest split, confirm at the next sync"), and its note that the Makeathon roster lists four members | `docs/handover/01_trigeneration.md` §B3 | main |
| P9 | Commits and AI use | 138 commits on `main`, authors Mayssam Hergli, Youssef El Mhamdi (also as "Youssef Mhamdi"), Mohamed Amin Haffouz; 94 carry a `Co-authored-by: Claude` trailer | `git log origin/main --oneline \| wc -l`; `git log origin/main -i --grep="Co-authored-by: Claude" --oneline \| wc -l` (18 Nov) | run 18 Nov |
| P10 | `aas/` author | Ons Sassi, integrated on v4 by Mayssam | `aas/README.md` lines 3–5 | main |
| P6 | Chiller | the Peltier module **emulates** an absorption chiller: `Q_cold` = COP_used × Q_drive, labelled "émulé (loi COP)" | `dashboard/README.md` (Labels); `edge_ai/README.md` (table "measured, estimated, emulated") | main |

## Signed data and proof

| # | Claim | Value | Source | Status |
|---|---|---|---|---|
| S1 | Packet rate | one signed telemetry packet per machine every 5 s; heartbeat every 5 s; offline after 15 s without one | `contract/README.md` lines 140–142 | main |
| S2 | Signature | Ed25519 over the exact bytes of `body`, envelope `{v, kid, body, sig}` | `contract/README.md` §4; `docs/handover/01_trigeneration.md` §B2 | main |
| S3 | Gateway checks | subject, signature, kid ↔ device ↔ machine, clock skew, open period, replay window, value checks against the contract | current `README.md` "Gateway (argogw)" | main |
| S4 | Record period | 1 min in dev mode, 15 min in production | `gateway/argogw/config.py` lines 9–10 | main |
| S5 | Hedera topic | testnet topic `0.0.11444106`, https://hashscan.io/testnet/topic/0.0.11444106 | `docs/hedera.md` | main |
| S6 | Messages on the topic | **3,699** messages, of which **1,913** Merkle batch roots, **891** `pipe_12` settlements, **879** twin (`pipe_13`) settlements, 16 contract / key entries; last one at consensus `1795013896` (18 Nov 2026) | public mirror node, paged: `GET https://testnet.mirrornode.hedera.com/api/v1/topics/0.0.11444106/messages?limit=100&order=asc`, counted by `type` (18 Nov, 20:3x) | run 18 Nov |
| S7 | Verifier | `security/verify.py`: UNTOUCHED / TAMPERED against the Hedera root; one flipped byte in a copy of the DB → TAMPERED | `docs/hedera.md` "First live end-to-end run" | main |
| S8 | Tamper demo | 3 rejects from `esp32-01`: `replay`, `bad_sig` ×2; DB copy TAMPERED | `docs/demo-checklist.md` row 2; `docs/runs/2026-11-17/README.md` | main |
| S9 | Outages | Neo4j, Hedera or internet down: ingestion continues, the outbox sends later with the original period (runs of 15 Nov: Neo4j killed 92 s, drained 9 s after restart) | `docs/run.md` §6 | main |

## Settlement

| # | Claim | Value | Source | Status |
|---|---|---|---|---|
| T1 | Statuses | `ok`, `mismatch`, `unmetered` (a reading below the flowmeter's range), `warming_up` (a board in `boot_safe`) | `security/argosec/settlement.py` lines 12–16 | main |
| T2 | Tolerance | expected loss 5 %, tolerance 10 % (expected + 5 % margin), received > sent allowed down to −5 % | `contract/site.example.json` `pipes[].expected_loss_pct`; `security/argosec/siteconfig.py` lines 70, 336 | main |
| T3 | Flowmeter range | YF-S201 `flow_range_min` 1.0 L/min | `contract/site.example.json`, `flow_range_min` | main |
| T4 | Overclaim demo | `settlement_mismatch` (critical), ~27 % loss vs 10 % tolerance; live 17 Nov: "perte 21,9 % > 10 %" after 51 s | `docs/demo-checklist.md` row 3; `docs/runs/2026-11-17/README.md` (vue table) | main |
| T5 | Story hook values | **154 W sent, 146 W received** (pipe_12, "Vue d'ensemble" 10:49:01, 17 Nov, simulated rig); last settlement "conforme : perte 5,7 %" | `docs/runs/2026-11-17/vue/vue-normal-clair.png` (→ `assets/readme/hero.jpg`) | capture |
| T6 | Overclaim on the hook image | "perte 15,6 % hors tolérance (max 10,0 %)", sent 0.0031 kWh, received 0.0026 kWh (04:06 period, 17 Nov) | `docs/runs/2026-11-17/c-tuyau.png` (→ `pipe-overclaim.jpg`) | capture |
| T7 | Not anchored | `unmetered` ("neither compared nor anchored") and `warming_up` ("never anchored") | `security/argosec/settlement.py` lines 10–16 | main |

## Planner (edge AI)

| # | Claim | Value | Source | Status |
|---|---|---|---|---|
| A1 | Plant model | `security/tools/rig_model.py` imported, not copied | `edge_ai/README.md` | main |
| A2 | Estimation | Stage 1 Kalman filter; Stage 2 RLS with forgetting; Stage 3 forecaster on persistence (GRU refused until trained) | `edge_ai/README.md` module table | main |
| A3 | MPC | MILP (HiGHS) in duties, every 300 s, 5-min steps, 3 h horizon, pump_1 ∈ {0, 0.6, 0.9} | `edge_ai/README.md`; `contract/site.example.json` `control.decision_period_s` | main |
| A4 | Hard ceiling | T_top ≤ `T_max_mpc` 55 °C on every predicted step | `contract/site.example.json` `control.T_max_mpc`; `edge_ai/README.md` | main |
| A5 | Result | MPC **4463 Wh** vs fixed plan **5645 Wh** over 24 h (**−21 %**), both tanks 100 % in band; same −21 % with a flat tariff | `edge_ai/results/2026-11-16_v4/summary.md` | main |
| A6 | Result conditions | "PlantSim in-process": the stack's simulator imported unmodified, 24 h simulated, seed 7, keeper **emulated**, tariff **PLACEHOLDER, not a STEG tariff**; no result from the live NATS stack | `edge_ai/results/2026-11-16_v4/summary.md`; `edge_ai/README.md` "Results" | main |
| A7 | Solve time | median 0.55 s, max 0.87 s per decision (288 decisions) | `edge_ai/results/2026-11-16_v4/summary.md` | main |
| A8 | Live check | on the live stack (16 Nov): MPC solved in 3.8 s, keeper accepted all 4 setpoints, boards switched to `remote` | `edge_ai/README.md` "Results" | main |
| A9 | Descaling alert, Stage 3 forecasters, 24 h horizon option | – | `mhamdi/edge-ai` (2 commits not on `main`) | branch |

## Safety without the network

| # | Claim | Value | Source | Status |
|---|---|---|---|---|
| F1 | Keeper | re-sends each setpoint every 10 s; a board without a valid setpoint for 60 s goes `local_fallback`; the keeper stops 900 s after the planner's last request | `contract/site.example.json` `control` | main |
| F2 | Fallback | local thermostat: heater 1.0 at T_top ≤ 50 °C, 0 from 53 °C; pumps 0.6; Peltier 0.5 from T_cold ≥ 12 °C, 0 at 10 °C | `docs/uart.md` line 388 | main |
| F3 | Interlocks | heater 0 from T_top ≥ 59 °C, released at 57 °C; KSD301 opens at 60 °C in hardware; Peltier gate T_drive 45 / 46 °C | `docs/uart.md` lines 336–348; `firmware/README.md` "Safety rules" | main |
| F4 | Netcut demo | site2 offline after ~15 s, `local_fallback` after 60 s, back to `remote` on the next keep-alive (≤ 10 s), sequence continuous, nothing rejected | `docs/demo-checklist.md` row 4 | main |
| F5 | Virtual boards | 18 Nov: site1 and site2 run the firmware's own C on the live stack; 0 rejects; `pipe_12` `ok` at 6.0 % loss; keeper stopped → both `local_fallback` 60 s after the last keep-alive; heater cut at 53 °C, the tank never above 53 °C | `docs/runs/2026-11-18/README.md` | main |

## Twin

| # | Claim | Value | Source | Status |
|---|---|---|---|---|
| W1 | Divergence | threshold 2 °C (25 W, 0.3 L/min); demo +4 °C → raised in 5 s on the live overview | `contract/site.example.json` `site3.divergence_thresholds`; `docs/runs/2026-11-17/README.md` | main |
| W2 | Slow drift | CUSUM on \|gap\|, margin 1 °C, threshold 12; live 17 Nov: raised for a 1.79 °C residual (under 2 °C) | `contract/site.example.json` `site3.drift_cusum`; `docs/runs/2026-11-17/README.md` | main |

## Dashboard

| # | Claim | Value | Source | Status |
|---|---|---|---|---|
| D1 | Screens | 8: Vue d'ensemble, Preuve, Tuyau & règlement, Alertes, IA, Jumeau vs réel, Machines (AAS), Détail par site | `dashboard/README.md` "Screens" | main |
| D2 | Rules | read-only NATS user; verified values only; no fake data ("en attente de données"); site3 always SIMULÉ | `dashboard/README.md` "Data path and rules" | main |
| D3 | Offline | no build step, no internet: uPlot 1.6.32 and Barlow vendored | `dashboard/README.md` "Run" | main |
| D4 | Credit | look and components from the CASSANDRA dashboard | `dashboard/README.md` "Credit" | main |
| D5 | Demo reaction times | tamper 2.5 s, overclaim 51 s, netcut 15 s, divergence 5 s (live, 17 Nov) | `docs/runs/2026-11-17/README.md` (vue table) | main |
| D6 | AAS | 7 Types, 17 Instances; OPC UA read-only at `opc.tcp://<laptop>:4840/argonauts` | `docs/demo-checklist.md` row 1b; `aas/README.md` | main |

## 3D simulation (twin3d)

| # | Claim | Value | Source | Status |
|---|---|---|---|---|
| X1 | Zero physics | 540 / 540 values identical to `edge_ai.harness`, max \|diff\| 0.0 (1 h, seed 7) | `twin3d/docs/RESULTS.md`; `twin3d/tests/test_zero_physics.py` | branch (`mhamdi/twin3d`, PR #10, draft) |
| X2 | Energy balance | 1.2 × 10⁻¹⁴ over 1 h with 12 plan changes | `twin3d/docs/RESULTS.md` | branch |
| X3 | Industrial scale | sizing assumptions (`configs/factory/sizing.yaml`), validated by the stack's own `argosec.siteconfig` | `twin3d/docs/RESULTS.md` "Industrial-scale plant" | branch |

## Firmware and hardware

| # | Claim | Value | Source | Status |
|---|---|---|---|---|
| H1 | Portable firmware | STM32 control, application core, sensor arithmetic; ESP32 window, decisions; frame codec: host-tested; ESP32 node app builds (ESP-IDF v5.5.6) | `firmware/README.md` "Status" | main |
| H2 | STM32 board code | to do: needs the hardware answers | `firmware/README.md` "Status" | main |
| H3 | Signing on a real ESP32 | 11/11 vectors match the Python reference | `firmware/esp32/sign_check/README.md` on `youssef/firmware` (`3a70c75`); `main` still says "waiting for an ESP32 on USB" | branch |

## Tests

| # | Claim | Value | Source | Status |
|---|---|---|---|---|
| Q1 | Tests run | **403 passed**, 28 skipped, 0 failed (431 collected) | `python -m pytest -q <pkg>/tests` for security (153 / 4 skipped), gateway (157 / 5), dashboard (33 / 2), firmware (0 / 5), infra (7 / 8), aas (23 / 1), scripts (5 / 0), edge_ai (25 / 3) | run 18 Nov |
| Q3 | Quick start | the clone, `uv venv`, `uv pip install … pytest …`, `gen_auth.py` and `keytool.py gen` lines ran in PowerShell on 18 Nov (a throwaway checkout of `main`); `sh infra/gen-certs.sh` ran in Git Bash (no `sh` on the PowerShell PATH); the test loop gave the Q1 result line for line. `demo.py start/sim/…` were **not** run for the README (capture skipped; one interrupted `start` only launched NATS) | this session's terminal | run 18 Nov |
| Q2 | What the skips need | a `nats-server` binary (`ARGO_NATS_SERVER`), dev device keys, Hedera credentials, the C host builds, a C compiler + libsodium (virtual boards), torch, Playwright | the skip reasons printed by `pytest -rs` | run 18 Nov |

## Images

Every image is this project's own output. Screenshots: 1920×1080 PNG → 1600×900 JPG (Pillow,
quality 85, no metadata written). Checked by eye on 18 Nov: no password, token, key or `.env`
content visible; values carry their dashboard labels (SIMULÉ, estimé, émulé).

| `assets/readme/` | Source | Run |
|---|---|---|
| `hero.jpg` | `docs/runs/2026-11-17/vue/vue-normal-clair.png` | 17 Nov 10:49, simulated rig, Hedera testnet |
| `vue-dark.jpg` | `docs/runs/2026-11-17/vue/vue-normal-sombre.png` | 17 Nov 10:49 |
| `proof-tamper.jpg` | `docs/runs/2026-11-17/b-preuve.png` | 17 Nov 04:06, after `tamper` |
| `pipe-overclaim.jpg` | `docs/runs/2026-11-17/c-tuyau.png` | 17 Nov 04:07, after `overclaim` |
| `ai-plan.jpg` | `docs/runs/2026-11-17/e-ia.png` | 17 Nov 04:05, edge_ai MPC |
| `twin-divergence.jpg` | `docs/runs/2026-11-17/f-divergence-jumeau.png` | 17 Nov 04:08, during `divergence` |
| `twin-drift.jpg` | `docs/runs/2026-11-17/f-drift-jumeau.png` | 17 Nov 04:10, `twin_drift` raised |
| `fallback-vboards.jpg` | `docs/runs/2026-11-18/vboard-fallback-vue.png` | 18 Nov 09:00, firmware C on virtual boards, keeper stopped |
| `diagram-proof-chain.svg`, `diagram-fallback.svg` | drawn for the README from S1–S7 and F1–F3 | – |
