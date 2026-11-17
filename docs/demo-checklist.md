# Demo checklist: Makeathon, Tue 17 Nov

Every command prints `PASS`/`FAIL` lines and ends with `PASS <step> (<s>)`. Run from the
repo root in PowerShell. Setup and troubleshooting: [`docs/run.md`](run.md). What the
dashboard receives: [`docs/dashboard-api.md`](dashboard-api.md).

## Before the judges arrive (≈ 10 min)

1. WiFi: `python scripts\venue_wifi.py`: new IP in the certificate; it prints what to set on each ESP32.
   Admin PowerShell once: the firewall rule it prints (venue WiFi = *Public* profile).
2. `python scripts\demo.py start --native-nats --planner edge_ai` (real boards; drop `--native-nats` for
   simulation only). It starts the gateway, the setpoint keeper, **Mhamdi's MPC planner** (`edge_ai/`; without
   `--planner edge_ai`: the stand-in fixed plan) and **Ons's OPC UA server** (`aas/`, `--no-opcua` to skip).
   UAExpert: `opc.tcp://<laptop>:4840/argonauts`, security None, `Objects / Argonauts`.
3. Real boards: power them, then `python scripts\watch_devices.py --for 30`: every board PASS (signature, seq, skew).
   No boards: `python scripts\demo.py sim`.
4. `python scripts\demo.py status --links`: everything `up`, outbox empty, Neo4j counts growing. Open the HashScan topic link and the dashboard.

## The demos, in order

| # | Command | What the judges see on the dashboard | Time (dry runs) | If it fails |
|---|---|---|---|---|
| 1 | `python scripts\demo.py sim` (or the real boards already running; `sim --nodes site3` = only the twin) | 3 site tiles; 17 machines **online** (contract v4: 4 hot-tank layers, `teg_1`), live values every 5 s; boards `boot_safe` until the planner's first plan (edge_ai: ≈ 50 s after the first telemetry: 30 s warm-up + its MILP solves), then `remote`; the boot period's settlement is **unmetered** (boot-safe pumps 0.3 = 0.6 L/min, under the YF-S201's 1.0), the next ones `ok`; after ≤ 1 min the proof panel shows the batch **anchored** with its HashScan link (the command prints it too: open it) | 40–75 s stand-in; ≈ 66–150 s edge_ai | no anchor: `demo.py status` → outbox error. Stuck `boot_safe`: `demo.py status` shows the planner's last plan; `gateway/data/demo/planner.log` |
| 1b | `python scripts\demo.py aas` | terminal: contract check (the gateway's own) **ACCEPTED** + hash, demo 5 on the AAS side (75 °C chiller **REJECTED** with the reason), AAS JSON built (7 Types, 17 Instances) | 2 s | – (offline) |
| 1c | `python scripts\demo.py opcua` (and UAExpert) | Ons's OPC UA server: feed connected, every machine online, site1/site2 Proof root + Hedera seq, site3 Proof **n/a (simulated)**, pipe_12/pipe_13 settlement status, live v4 values (4 layers, `T_drive` from the pipe inlet, `vib_rms`, `V_teg`) | 2 s | server down: `demo.py start` restarts it; log `gateway/data/demo/opcua.log` |
| 2 | `python scripts\demo.py tamper` | security feed: 3 rejects from `esp32-01`: `replay`, `bad_sig` ×2. Terminal: an edited value in a **copy** of the DB → verify says **TAMPERED** against the Hedera root | 10–30 s | DB part needs internet (mirror node) + one anchored batch from the last 4 min: show the packet rejects only |
| 3 | `python scripts\demo.py overclaim` | pipe_12 goes **red**: `settlement_mismatch` (critical) on site1+site2, ~27 % loss vs 10 % tolerance, proof state **flagged** (never anchored as a settlement). Turns back to ok by itself | 30–150 s (dry runs: 58 s, 84 s; waits for the period) | no alert after 150 s: `demo.py overclaim --pct 60` |
| 4 | `python scripts\demo.py netcut` | site2 off the network for 75 s: tiles **offline** after ~15 s; its STM32 gets no setpoint and goes **`local_fallback`** (amber) after 60 s; back **online** showing `local_fallback`, then **`remote`** on the next keep-alive (≤ 10 s); the sequence continues (14544 → 14545), nothing rejected | ~91 s | short version: `netcut --down 20` (offline/online, stays `remote`). Real boards: switch the router/hotspot off for 75 s and watch `watch_devices.py` |
| 5 | `python scripts\demo.py divergence` | `twin_divergence` **raised** (twin tank T_top +4 °C vs measured, threshold 2 °C) on site1+site3, then **cleared** | ~9 s | `demo.py divergence --offset 8` |
| 6 | `python scripts\demo.py badconfig` | terminal only: invalid `site.json` (chiller needs ≥ 75 °C, pipe delivers 55 °C) **REJECTED** with the reason, nothing anchored | < 1 s | – (offline, no dependency) |
| 6b | (optional) `python scripts\demo_planner.py --once --set heater_1=0.5` | keeper log `CHANGE heater_1: 0.72 -> 0.5`; the heater's `duty` follows in the next 5 s window, the hot tank starts cooling slowly (2 L, minutes); the next plan (≤ 5 min) puts 0.72 back | < 2 s | – |
| 7 | `python gateway\scripts\neo4j_check.py` | terminal + Neo4j browser (http://localhost:7474): Site → Machine → Record ← Batch → HederaReceipt, settlements between the two pipe meters | ~2 s | Neo4j down: records wait in the outbox (row 8) |
| 8 | (story, optional) `python scripts\resilience.py neo4j` / `hedera` / `internet` | Neo4j killed / Hedera cut / no internet: tiles stay live, batches `retrying`, then everything lands later **with its original period** (mirror node check) | 2–4 min each | skip: all three passed on 15 Nov (docs/run.md §6) |

Whole sequence 1–6: `python scripts\demo.py all` (`--planner edge_ai` for Mhamdi's MPC; dry runs on 15 Nov: 188 s
with NATS in Docker, 152 s with `--native-nats`; on 16 Nov with the energy-balanced rig, keeper and planner, from
cold: **201 s, every step PASS**: start 9, sim 28, tamper 17, overclaim 35, netcut 91, divergence 8, badconfig 0.3,
status 15 s). Integration run, 16 Nov evening (contract v4, `--native-nats --planner edge_ai`, OPC UA): start 15,
aas 2, opcua 2, tamper 19, overclaim 70, netcut 92, divergence 7, badconfig 0 s, every step PASS; `sim` waited for
the planner's first plan (see row 1). `status` any time.

## Fallbacks

| Problem | Do |
|---|---|
| Docker / WSL fails at `start` | `wsl --shutdown`, then `demo.py start` again. Still failing: `start --native-nats` (Neo4j writes wait in the outbox) |
| ESP32s can't connect | `venue_wifi.py` again; firewall rule; phone hotspot for laptop + boards (venue client isolation); show the simulation instead |
| Board rejected `clock_skew` | no internet for SNTP: see the NTP lines printed by `venue_wifi.py`, or run that node in simulation |
| No internet at all | everything runs except Hedera: anchors queue (`status` shows `retrying`) and go out when the internet is back. Show yesterday's HashScan links in `docs/hedera.md` |
| Gateway crashed | `demo.py start` (state is in SQLite: no data or seq lost) |
| Boards stuck in `boot_safe` / `local_fallback` | `demo.py status`: keeper and planner up, setpoints listed, edge_ai last plan? `demo.py start` restarts what is missing |
| edge_ai planner fails | `demo.py stop`, then `demo.py start` (without `--planner edge_ai`: the stand-in plan), then `sim` |
| Anything weird | `demo.py stop`, then `start`, then `sim` (≈ 1 min) |

After the demo: `python scripts\demo.py stop --stack`.
