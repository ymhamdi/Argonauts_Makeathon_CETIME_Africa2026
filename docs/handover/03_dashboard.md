# ARGONAUTS — 3. Dashboard

*Smart & Provable Trigeneration · team handover · 13 Nov 2026*  
**Owner: Youssef Atig**


## How to read this file

This is one of five handover files: **Trigeneration**, **AI**, **Dashboard**, **Hardware**, **Security & Networks**.

- **Part A** covers this topic in depth. Every technical term is explained the first time it appears.
- **Part B** is the same in all five files: the whole project on one page, the final decisions, owners, milestones and next steps for everyone.

It merges four sources: the French *Fiche de synthèse*, Haffouz's notes 01 (AAS + OPC UA), 02 (edge + models) and 04 (1→N + state), and everything decided in our chats up to 13 Nov. Where they disagree, **Part B2 wins**.

# Part A — Dashboard

## A1. What the dashboard is for

The dashboard is what judges, operators and auditors actually see. It must answer five questions at a glance:

1. **Is everything alive?** Nodes online or offline, last message.
2. **What is the plant doing?** Temperatures, SOC, pipe flow, power.
3. **Is the AI helping?** Fixed schedule vs predictive control, cost, peak.
4. **Is something going wrong?** Twin divergence, CUSUM alert, settlement mismatch, rejected config.
5. **Can I trust the numbers?** Proof status: signatures valid, latest Merkle root, Hedera link, verifier result.

We build our **own web dashboard** (no Node-RED). It is linked to the cloud and stores and reads data there.

## A2. Where the data comes from: live → local → cloud

```
  ESP32s ──MQTT/TLS──► NATS on laptop ──► gateway (verifies) ──► dashboard backend ──► browser
                                                │
                                   SQLite on laptop (raw + outbox)
                                                │
                                        Neo4j cloud (AuraDB)
```

| Source | When the dashboard uses it | What it holds |
|---|---|---|
| **Live (NATS)** | Normal case | Verified telemetry every 5 s, heartbeats, status, alerts |
| **Local (laptop SQLite)** | If the cloud is unreachable, or for recent raw history | Raw packets, last hours of data, outbox of records not yet uploaded |
| **Cloud (Neo4j)** | If a node is down, for history, from another device | Machines, 15-min records, Merkle batches, Hedera receipts, state checkpoints, settlements |

**Rule:** the dashboard displays only **verified** data. Anything the gateway rejected is shown as a rejection event, never as a value.

## A3. Concepts, explained

| Concept | Explanation |
|---|---|
| **NATS** | A lightweight message system. Programs **publish** messages on a *subject* (a name like `argonauts.site1.tank_hot_1.telemetry`) and others **subscribe** to it. Wildcards: `*` = one token, `>` = everything after |
| **MQTT** | Another publish/subscribe protocol, simpler, ideal for microcontrollers. Our NATS server has MQTT enabled, so ESP32s speak MQTT and laptop programs speak NATS on the same data |
| **Subject / topic** | The "address" of a message stream. Ours: `argonauts.<site>.<machine>.{telemetry,heartbeat,setpoint,record,status}` plus `argonauts.<site>.proof.status` |
| **Heartbeat** | A small "I'm alive" message every few seconds. No heartbeat for N seconds → node shown offline |
| **WebSocket** | A permanent two-way connection between browser and server, so values update live without reloading. NATS has a WebSocket listener, or the backend relays |
| **Backend** | A small server program (Python FastAPI or Node) between data sources and the browser. It subscribes to NATS, reads SQLite and Neo4j, and serves the web page |
| **Neo4j** | A **graph database**: data stored as nodes (machines, sites, records) and relationships (`CONNECTED_TO`, `HAS_RECORD`, `ANCHORED_IN`). Queried with **Cypher** |
| **Cypher** | Neo4j's query language. Example: `MATCH (s:Site)-[:HAS]->(m:Machine) RETURN s, m` |
| **AuraDB** | Neo4j's hosted cloud version (free tier) |
| **SQLite** | A database stored as one file on the laptop. No server needed |
| **Outbox** | A local table of "to send" records. If the cloud is down, records wait there and upload later (store-and-forward) |
| **Merkle root** | A 32-byte fingerprint of all records in a period (see the Security file) |
| **Hedera / HashScan** | Hedera is the public ledger where we anchor the root. HashScan is its public explorer: each anchor has a link a judge can click |
| **Mirror node** | Hedera's public read API: lets us fetch our topic's messages to show "anchored at 14:05:03, sequence 42" |
| **Read-only by default** | Showing data doesn't change the plant. Any write (setpoint, config) goes through the gateway's checks |

## A4. Screens (MVP for the Makeathon)

| Screen | Contents | Priority |
|---|---|---|
| **1. Overview** | 3 site tiles (site1 hot, site2 cold, site3 twin), each with online/offline, last update, main temperature, SOC bar; shared pipe drawn between site1 and site2 with flow and energy | Must |
| **2. Site detail** | Live charts: tank layers T1–T4, SOC, pump %, heater/Peltier power, setpoint vs actual | Must |
| **3. Pipe & settlement** | Energy sent (site1) vs received (site2) per period, difference, tolerance band, **mismatch flag**, λ price when ADMM runs | Must |
| **4. Twin vs reality** | Twin prediction overlaid on measurement, residual, CUSUM curve with threshold, **divergence alert** | Must |
| **5. Proof** | Per period: n records, Merkle root, Hedera link (HashScan), status UNTOUCHED / TAMPERED, rejected packets (bad signature, replay, unknown key) | Must |
| **6. Control comparison** | Fixed schedule vs MPC: cost, peak cost, % saving (Demo 1) | Must |
| **7. Machines & config** | Machines from Neo4j / site.json, add machine by JSON, accepted or **rejected with reason** (Demo 5) | Should |
| **8. Graph view** | The Neo4j graph of sites, machines and pipes | Nice |
| **9. Maintenance** | Vibration spectrum (FFT), health parameters (UA, COP trend) | Nice |

**Colour and state rules**

- Simulated data from node 3 always carries a visible **"SIMULATED"** badge and a different colour.
- Offline nodes are greyed out, showing "last seen".
- Alerts are one consistent component (severity, source, time, message).

## A5. What the dashboard must show during each demo

| Demo | What the viewer must see |
|---|---|
| 1. Fixed vs MPC | Cost curves side by side; peak saving in % |
| 2. Network cut | Node goes **offline**; on return, buffered packets arrive with **continuous sequence numbers** and backfill the chart |
| 3. Tamper | Verifier first says UNTOUCHED; after editing 1 byte in the store → **TAMPERED**, with the failing period highlighted |
| 4. Mechanical fault | Residual rises, CUSUM crosses threshold, alert |
| 5. Add machine by JSON | Valid file → machine appears; invalid (chiller needs 75 °C, tank gives 55 °C) → **rejected with reason** |
| 6. Settlement mismatch | Node 1 claims more than node 2 received → mismatch flag |
| 7. Twin divergence | Node 3 shows twin ≠ reality → alert |
| 8. Virtual pipe | Declare a pipe to node 3 → it joins the negotiation; the settlement goes to `settlement_sim` |

## A6. Security rules for the dashboard

- The dashboard has its **own NATS user**, allowed to **read** (subscribe) only. It cannot publish setpoints unless a separate control role is added.
- Neo4j credentials are kept in `.env` on the backend. They are **never** in browser code or the repo.
- Any config edit made in the cloud is applied only **after the laptop validates it** (type check).
- No raw 5 s data in Neo4j; the dashboard reads raw only from the laptop.

## A7. Dashboard next steps (Youssef Atig)

1. Pick the stack (suggestion: FastAPI or Node backend + React or plain JS + a chart library). Work on branch `youssef/dashboard`.
2. Subscribe to `argonauts.>` with the read-only user, using the simulators first (M1).
3. Build screens 1, 2 and 5 first. They are needed for M1–M2.
4. Add the fallback: if NATS is silent, read SQLite; if a node is down, read Neo4j.
5. Then screens 3, 4 and 6 for the demos (M2–M3); 7 if time allows.
6. Agree with Mayssam on the exact JSON of `proof.status` and `record`, and with Ons on the units in `site.json`.
7. Confirm whether you are on site at the Makeathon. If not, hand a 1-page run guide to whoever will run the dashboard there.


---

# Part B — The whole project (shared by all five files)

## B1. The project in one page

**Problem.** Tunisian factories lose energy three ways:

- **Thermal:** engines and boilers throw most of their heat into the air.
- **Financial:** in summer they buy expensive STEG peak electricity to make cold.
- **Regulatory:** EU buyers (CBAM) and ISO 50001 audits need verified energy and CO2 data, while today's data lives in editable spreadsheets.

**Solution.** We tackle all three with three pillars:

| Pillar | Idea | Main techniques |
|---|---|---|
| 1. Capture and store | Turn waste heat into cold and store it, then release it at the right moment | Trigeneration, absorption chiller, stratified thermal storage, MPC |
| 2. Safety and AI at the edge | Decide locally, keep running without the network | STM32 + ESP32 split, distilled neural policy, digital twin |
| 3. Cryptographic proof | Make every saving verifiable and tamper-evident | Ed25519 signatures, Merkle trees, Hedera Consensus Service |

**What we demo at the Makeathon: 3 nodes.**

```
  NODE 1 (site1)              shared pipe (water + heat)              NODE 2 (site2)
  STM32 + ESP32       ════════════════════════════════════════       STM32 + ESP32
  heater, hot tank, pump                                             Peltier "chiller", cold tank
        │                                                                  │
        └──────────────── WiFi · MQTT over TLS ──────┬─────────────────────┘
                                                     │
  NODE 3 (site3) = DIGITAL TWIN ─── WiFi ─────►  LAPTOP
  ESP32-S3 + screen, no pipe                     NATS · gateway · AI · dashboard backend
                                                     │
                                   Hedera (fingerprints)  ·  Neo4j cloud (logbook)
```

**The full chain, step by step**

1. **Measure:** sensors read temperature, flow, power and vibration.
2. **Control:** the STM32 reads them at 1 Hz, enforces safety and runs the local policy.
3. **Seal:** the ESP32 signs each packet (Ed25519) with a sequence number.
4. **Send:** packets go over WiFi with TLS to the NATS server on the laptop.
5. **Check:** the gateway verifies every seal and rejects fakes and replays.
6. **Summarise and fingerprint:** records are grouped per period into a Merkle tree.
7. **Anchor:** the 32-byte root goes to Hedera, which timestamps it permanently.
8. **Plan:** a 24 h forecast feeds the MPC, which sends setpoints back down.
9. **Audit:** anyone recomputes the root from the records and compares it with Hedera.

## B2. Final decisions (they override older documents)

The French handover ("Fiche de synthèse") predates some of this week's decisions. Where they differ, use this table.

| Topic | Older handover said | Decision now | Why |
|---|---|---|---|
| Gateway hardware | Raspberry Pi 4 | **The laptop** (separate programs: gateway, AI, dashboard backend) | No Pi needed; simpler |
| Messaging | MQTT broker | **NATS with MQTT enabled**: ESP32s speak MQTT, laptop programs speak NATS | MQTT is easy on the ESP32; NATS links several sites |
| Nodes | 1 real node + simulated nodes | **2 real nodes** (STM32 + ESP32 each) + **1 twin node** (ESP32, wireless only) | Real energy sharing through the pipe + wireless functions |
| Signed message | JSON payload signed after re-serialisation | **Envelope** `{v, kid, body, sig}`; signature over the exact bytes of `body` | Float formatting differs between C and Python; re-serialising breaks signatures |
| Packet rate | One signed frame per second | STM32 reads at **1 Hz**; ESP32 sends a signed packet every **5 s** | Less traffic, same information |
| Merkle window | 5 min of raw frames (300 leaves) | **Records per period** (15 min in production, 1 min in dev mode); raw packets keep their signatures and are re-checked by the verifier | Matches note 04 (accounting-grade records) and keeps cost low |
| Hedera cost | "about USD 10/year" | **USD 0.0008 per message since Jan 2026** → 5-min anchoring ≈ USD 84/yr, 15-min ≈ USD 28/yr | Hedera raised the HCS message fee |
| Storage | Not specified | Raw data local (laptop); **Neo4j cloud** for machines, 15-min records, proof chain; dashboard reads live → local → cloud | Recovery if a node dies; privacy |
| Scaling layer | Future work | **In scope:** AAS + OPC UA, ADMM multi-site, Neo4j + GNN (built after the trust layer) | Team decision |

## B3. Team and ownership (latest split, confirm at the next sync)

| Area | Owner | Main deliverables |
|---|---|---|
| Trigeneration and energy | **Ons Sassi** (with Youssef El Mhamdi on hydraulic design) | Thermal models, exergy, STEG tariffs, KPIs, scenarios, simulator |
| AI and edge AI | **Mohamed Amin Haffouz** | Forecaster, MPC, policy distillation, EKF / RLS / GRU state, predictive maintenance, GNN |
| Dashboard | **Youssef Atig** | Web dashboard: 3 sites, pipe, twin vs reality, alerts, proof status |
| Hardware | **Haffouz + Youssef El Mhamdi** | Rig, 2 STM32 + 3 ESP32, sensors, safety, wiring, firmware |
| Security, networks, cloud, blockchain | **Mayssam Hergli** | NATS/TLS, signing, gateway, Merkle, Hedera, Neo4j, config check, verifier, key registry |

> **To confirm:** the older handover gave AAS/OPC UA, vibration and the dashboard to Ons, and thermal modelling to Youssef El Mhamdi. Also, the Makeathon roster lists four members (Youssef El Mhamdi, Mayssam, Haffouz, Ons). If Youssef Atig is not registered for the Makeathon, someone on site must run the dashboard during the event.

## B4. Milestones

**Makeathon Africa (17–19 Nov 2026, awards 20 Nov)**

| # | Date | Milestone | Done when |
|---|---|---|---|
| M0 | Fri 13 Nov | Contract and roles locked; parts ordered | `contract/` merged (envelope, topics, site.json, Neo4j model); owners confirmed; +2 ESP32, +1 STM32, pipe sensors ordered |
| M1 | Sat 14 Nov (AM) | Pipeline on simulators | 3 simulated nodes → NATS (TLS) → gateway verifies → dashboard shows live data and online/offline |
| M2 | Sat 14 Nov (PM) | Proof and intelligence on simulators | Records in Neo4j, root on Hedera testnet, verifier UNTOUCHED / TAMPERED; fixed schedule vs predictive control compared; site.json check rejects a bad config |
| M3 | Sun 15 Nov | Real hardware | Nodes 1 and 2 send real signed data; twin node runs on ESP32; hardware cut-off tested; pipe metered on both sides |
| M4 | Mon 16 Nov | Full dry run | All demos run end to end twice; spares packed; pitch rehearsed |
| — | 17–19 Nov | Makeathon | Build, measure, present |

**TSYP14 IAS Challenge final (12 Dec 2026)**

| # | By | Milestone |
|---|---|---|
| T1 | 24 Nov | Retro; Makeathon data saved; θ identified from real rig data |
| T2 | 30 Nov | AAS + OPC UA adapter (BaSyx, asyncua) and signed releases / A-B OTA |
| T3 | 4 Dec | ADMM on 3 sites with Hedera settlement; distilled policy running on STM32 |
| T4 | 8 Dec | Graph layer + GNN experiments, benchmarked against the GRU / LightGBM baseline |
| T5 | 11 Dec | Report, impact numbers with stated assumptions, pitch rehearsal |
| — | 12 Dec | Final submission |

## B5. Next steps for everyone (next 72 hours)

| Who | Next steps |
|---|---|
| **Everyone** | Read section B2 and say today if you disagree. Agree `contract/` (envelope, topics, site.json). Work on branches, one review per PR, never push to `main` |
| **Ons** | Write site.json values (machines, params, units); thermal models (tank RC, chiller COP); simulator publishing signed envelopes; KPI formulas (efficiency, exergy, cost, CO2) with stated assumptions |
| **Haffouz** | STM32 firmware (1 Hz read, interlocks, UART frame); integrate `sign_packet()` in ESP32 firmware; predictor (LightGBM baseline); MPC v1 on the simulator; twin estimator (EKF + RLS) for node 3 |
| **Youssef El Mhamdi** | Rig mechanics and hydraulics: tanks, pipe, pumps, sensor placement; power and safety wiring with Haffouz; repo admin (add everyone as collaborator) |
| **Youssef Atig** | Dashboard v1 reading NATS: 3 site tiles, pipe flow, online/offline, proof status, twin vs reality; local fallback when cloud is unreachable |
| **Mayssam** | Trust layer on `mayssam/trust-layer`: NATS + TLS + permissions, keys for 3 ESP32s, gateway, Hedera topic, Neo4j, verifier; settlement + mismatch on the pipe; key registry on Hedera; then the scaling layer |

## B6. Open decisions (need an owner and a date)

1. **MPC solver.** With the exergy term the problem is non-linear and non-convex: use CasADi + IPOPT. Without it, OSQP (convex QP) is enough. Decide whether the exergy penalty is in v1. *(Haffouz + Ons)*
2. **Embedded inference toolchain.** TensorFlow Lite Micro or STM32Cube.AI (X-CUBE-AI). Pick one before writing the export. *(Haffouz)*
3. **Impact numbers.** −59 % boiler fuel, 7.6 t CO2/week, 5,082 TND/week: label them "simulation" or "sizing", with assumptions (plant size, gas price, STEG tariff, load profile). The 96 % exhaust-heat figure must be justified or dropped, because flue gas is not cooled below about 120–150 °C. *(Ons)*
4. **CBAM framing.** CBAM covers cement, iron and steel, aluminium, fertilisers, electricity and hydrogen. Dairy, textile and olive oil are not covered. Present the proof layer as sector-neutral MRV (ISO 50001, buyer reporting), useful for CBAM sectors too. *(Mayssam + Ons)*
5. **Time sync.** NTP on the laptop and ESP32s; RTC module if NTP is unavailable at the venue. *(Haffouz + Mayssam)*
