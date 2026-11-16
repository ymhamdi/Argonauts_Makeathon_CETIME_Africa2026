# ARGONAUTS — 1. Trigeneration & Energy

*Smart & Provable Trigeneration · team handover · 13 Nov 2026*  
**Owner: Ons Sassi (with Youssef El Mhamdi on hydraulics)**


## How to read this file

This is one of five handover files: **Trigeneration**, **AI**, **Dashboard**, **Hardware**, **Security & Networks**.

- **Part A** covers this topic in depth. Every technical term is explained the first time it appears.
- **Part B** is the same in all five files: the whole project on one page, the final decisions, owners, milestones and next steps for everyone.

It merges four sources: the French *Fiche de synthèse*, Haffouz's notes 01 (AAS + OPC UA), 02 (edge + models) and 04 (1→N + state), and everything decided in our chats up to 13 Nov. Where they disagree, **Part B2 wins**.

# Part A — Trigeneration & energy

## A1. The problem in plain words

A factory needs three things: **electricity**, **heat** (pasteurisation, washing, dyeing) and **cold** (cold rooms, process cooling). Today it usually buys them separately: electricity from STEG, gas for a boiler, and electricity again for compressor chillers.

Three losses follow:

1. **Thermal loss.** An engine or boiler turns only part of its fuel into useful energy. The rest leaves as hot exhaust and hot cooling water.
2. **Timing loss.** Heat is available in the morning, while cold is needed on hot afternoons, which is exactly STEG's peak tariff window.
3. **Proof loss.** Energy and CO2 savings are reported in spreadsheets anyone can edit, so buyers and auditors cannot trust them.

Our project attacks all three: **reuse the heat, shift it in time, prove it.**

## A2. Energy concepts, explained

| Concept | What it means | Why it matters here |
|---|---|---|
| **Cogeneration (CHP)** | Producing electricity *and* useful heat from one fuel source (e.g. a gas engine whose exhaust heat is recovered) | The heat that a power plant would throw away becomes useful |
| **Trigeneration (CCHP)** | Cogeneration plus **cold**: part of the recovered heat drives a chiller | The core of the project: one fuel → power + heat + cold |
| **Absorption chiller** | A chiller that makes cold water from **heat** instead of a compressor. A salt solution (usually lithium bromide + water) absorbs water vapour; heat regenerates the solution | Turns waste heat into cold. Needs a minimum driving temperature (often 75–90 °C for single-effect) |
| **COP (coefficient of performance)** | Useful output ÷ energy input. For our chiller: **Q_cold = COP × Q_heat** | Single-effect absorption: COP ≈ 0.6–0.8, so 100 kW of heat → about 70 kW of cold |
| **Electric chiller COP** | Compressor chillers reach COP 3–5 | Absorption is "worse" per unit. The win comes from the heat being **free** and from **time-shifting**, not from a better machine. Say this in Q&A |
| **Thermal storage (buffer tank)** | An insulated tank that stores hot or cold water | Lets us produce when heat is available and use it later |
| **Stratification** | In a still tank, hot water stays on top and cold at the bottom, forming layers | A stratified tank delivers hotter water than a mixed one. We measure it with sensors at several heights (4 layers) |
| **SOC (state of charge)** | How full the storage is, from 0 (empty) to 1 (full), computed from layer temperatures | Main state variable and constraint of the controller |
| **Load shifting** | Moving production or consumption in time | Make cold off-peak, use it at peak → buy less peak electricity |
| **Peak / off-peak tariff (STEG)** | Electricity price depends on the hour; afternoon summer peak is the most expensive | The controller's cost function uses this price profile |
| **UA (heat-loss coefficient)** | U = heat transfer per m² per kelvin, A = area; UA in W/K | Tank losses = UA × (T_tank − T_ambient). A falling heat-exchanger UA means fouling (scaling) |
| **Exergy** | The part of energy that can still do useful work. Heat at 300 °C has much more exergy than heat at 40 °C | Measures energy *quality*: we should not waste high-temperature heat on low-temperature uses |
| **Entropy generation / exergy destruction** | Any irreversible transfer (heat flowing across a large temperature gap) destroys exergy: İ = T0 · S_gen | Penalty term in the MPC: İ = T0 · Q̇ · (1/T_sink − 1/T_source), temperatures in kelvin, T0 = 298.15 K |
| **TEG / Seebeck effect** | A thermoelectric generator makes a voltage from a temperature difference | Symbolic "electricity" output on the rig only (very low efficiency) |
| **Peltier module** | The reverse of a TEG: a current pumps heat from one face to the other | **Emulates** the absorption chiller on the rig. Software forces Q_cold = COP × Q_heat |
| **Pasteurisation window** | Product must be held between 72 and 80 °C | A hard constraint in the dairy scenario |
| **Cold room window** | 2–4 °C | A hard constraint for the cold side |

## A3. Measurement, reporting and standards

| Term | Meaning | Our use |
|---|---|---|
| **MRV** | Measurement, Reporting, Verification: measure energy/emissions, report them, have a third party verify | Our proof layer makes "V" cheap and fast |
| **ISO 50001** | Energy management system standard (plan–do–check–act on energy) | Our KPIs and records are the "check" evidence |
| **ISO 50006 / 50015** | Energy baselines and indicators / measurement and verification of performance | How we should define the baseline we compare against |
| **ISO 14064-3** | Rules for validating/verifying greenhouse-gas statements | What an accredited verifier follows; we make their job shorter, we don't replace them |
| **ISO 14067** | Carbon footprint of products | Linked to the AAS Carbon Footprint submodel |
| **CBAM** | EU Carbon Border Adjustment Mechanism: importers declare and pay for embedded emissions | Covers **cement, iron and steel, aluminium, fertilisers, electricity, hydrogen**. Dairy, textile and olive oil are **not** covered (see B6.4) |
| **Emission factor** | kg CO2 per kWh of gas or electricity | Converts saved energy into avoided CO2. State the source (e.g. STEG grid factor, IPCC gas factor) |

## A4. The rig (benchtop mini-plant)

The real factory is scaled down to a table-top demo. Each part stands in for an industrial one:

| Factory | Our rig | Node | Principle |
|---|---|---|---|
| Engine / boiler exhaust heat | 12 V heating element in an insulated tank | Node 1 | Heat source |
| Hot buffer tank | Stratified tank with 4 sensors at different heights | Node 1 | Measures the temperature gradient → SOC |
| Pipe network between factories | **Shared pipe**, flow + temperature measured at **both ends** | Between 1 and 2 | Real energy exchange, metered twice |
| Absorption chiller | Peltier module on a cold water loop | Node 2 | Software applies Q_cold = COP × Q_heat |
| Cold storage / cold room | Cold tank | Node 2 | Cold SOC |
| Power generation | TEG module | Node 1 | Seebeck effect, symbolic |
| Pumps | 12 V variable pumps (PWM), silicone tubing, turbine flowmeters | 1 and 2 | Flowmeter counts propeller turns |
| A third factory in the zone | **Digital twin node** (ESP32 + screen), no pipe | Node 3 | Simulated plant, wireless only |

**Energy through the shared pipe** is computed on both sides:

```
Q̇ = ṁ · c_p · (T_supply − T_return)      [W]
ṁ  = mass flow (kg/s), c_p(water) ≈ 4186 J/(kg·K)
E  = Σ Q̇ · Δt over the period            [kWh]
```

Node 1 says "I sent E₁", node 2 says "I received E₂". After pipe losses they should match within a tolerance. If they don't, the system raises a **settlement mismatch** (someone is over-billing, or a sensor is drifting).

**Honest limits to state in Q&A**

- Peltier ≠ absorption. A Peltier reacts in seconds, a real absorption chiller in minutes. The rig validates the **architecture and software**, not real thermal performance.
- Use manufacturer data (COP 0.6–0.8) for real-plant numbers.
- The heating element is capped by a 60 °C hardware thermostat on the rig. Real absorption needs 75 °C+, so on the rig we **scale temperatures** (e.g. the "chiller" needs 45 °C) and say so.

## A5. The energy model the AI uses

The controller (see the AI file) needs a simple, physics-based model of each asset. This is the **grey-box model**: known equations with a few parameters fitted from data.

**Tank (storage balance):**

```
SOC(k+1) = SOC(k) + (Δt / E_cap) · ( η_in · Q_in − Q_out / η_out − UA · (T_tank − T0) )
SOC_min ≤ SOC ≤ SOC_max
```

- E_cap = storage capacity (kWh); η_in, η_out = charge/discharge efficiencies.
- UA · (T_tank − T0) = heat lost to the room.

**4-layer tank (for the Kalman filter):** each layer i has a temperature T_i. Heat moves between neighbouring layers and to the ambient. This is an **RC thermal network**: R = thermal resistance, C = heat capacity, the same maths as an electrical RC circuit.

**Chiller:** Q_cold = COP(T_drive, T_cold) × Q_heat, and it only runs if T_drive ≥ T_drive_min.

**Cost function** minimised by the MPC every 5 minutes:

```
min Σ_k [ C_elec(k)·P_grid(k) + C_gas(k)·ṁ_gas(k) + w_x·İ_destroyed(k) ]
```

- C_elec = STEG price at step k; P_grid = power bought from the grid.
- C_gas · ṁ_gas = cost of gas burned.
- w_x = a weight on exergy destruction.

## A6. KPIs we report

| KPI | Formula | Note |
|---|---|---|
| Overall efficiency | (P_elec + Q_heat_useful + Q_cold_useful) / fuel energy | Target 70–90 % vs 35–50 % for separate production |
| Primary energy saving | 1 − fuel_CCHP / (fuel_separate) | Standard way to compare against the baseline |
| Peak cost reduction | (peak cost_fixed − peak cost_MPC) / peak cost_fixed | Demo 1 target: > 30 % |
| Avoided CO2 | saved gas × gas factor + saved grid kWh × grid factor | State both factors |
| Exergy efficiency | useful exergy out / exergy in | Shows energy *quality* is respected |
| Settlement balance | E_sent − E_received per period | Should be ≈ pipe loss; mismatch flag otherwise |

**Impact figures from the handover**, which must be labelled with assumptions (see B6.3):

| Metric | AS-IS | TO-BE | Status |
|---|---|---|---|
| Overall thermal efficiency | 35–50 % | 70–90 % | Literature range for CCHP |
| Exhaust heat used | 0 % | 96 % | **Too high**; flue gas is not cooled below ~120–150 °C. Justify or drop |
| Boiler fuel | 100 % | −59 % | Needs plant size, load profile |
| Avoided carbon | 0 | 7.6 t/week ≈ 395 t/yr | Needs emission factors |
| Savings | 0 | 5,082 TND/week ≈ 264,000 TND/yr | Needs gas price, STEG tariff |
| Proof delay (MRV) | 1–2 months | minutes (one period + 3–5 s Hedera consensus) | |

## A7. Scenarios for the simulator and demos

The demand profiles (24 h of heat, cold and power) come from synthetic sector profiles:

- **Dairy:** pasteurisation heat in the morning, cold rooms all day.
- **Textile dyeing:** heat-heavy, batch-shaped.
- **Olive mill:** seasonal (Nov–Feb), heat-heavy.

Each scenario has: a STEG tariff schedule, an outdoor temperature curve (hot afternoon → more cooling) and a production schedule. These feed the forecaster and the MPC.

**Demo 1 (fixed schedule vs MPC).** Run the same 24 h demand, accelerated:

- **Fixed:** heat is dumped and cold is made on demand at peak price.
- **MPC:** heat is stored in the morning and released in the afternoon.

Compare peak cost. Always state the baseline and the STEG tariff used.

## A8. Trigeneration next steps (Ons, Youssef El Mhamdi)

1. Write the values in `contract/site.json` for nodes 1, 2, 3: machines, params (volume, UA, COP, T_in_min, T_out), units, carriers (heat / cold / elec).
2. Write the grey-box models in Python: 4-layer tank, chiller COP curve, pipe energy Q̇ = ṁ c_p ΔT.
3. Build the simulator: each node publishes signed envelopes at 5 s (use the signing helper from the trust layer).
4. Create 3 sector profiles + STEG tariff + weather curve as CSV files.
5. KPI module with every assumption written next to the number.
6. Decide the rig temperature scaling (what replaces 75 °C) with Haffouz.
7. Pipe tolerance: estimate normal pipe loss so the settlement mismatch threshold is defensible.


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
