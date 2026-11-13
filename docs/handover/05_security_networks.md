# ARGONAUTS — 5. Security, Networks, Cloud & Blockchain

*Smart & Provable Trigeneration · team handover · 13 Nov 2026*  
**Owner: Mayssam Hergli**


## How to read this file

This is one of five handover files: **Trigeneration**, **AI**, **Dashboard**, **Hardware**, **Security & Networks**.

- **Part A** covers this topic in depth. Every technical term is explained the first time it appears.
- **Part B** is the same in all five files: the whole project on one page, the final decisions, owners, milestones and next steps for everyone.

It merges four sources: the French *Fiche de synthèse*, Haffouz's notes 01 (AAS + OPC UA), 02 (edge + models) and 04 (1→N + state), and everything decided in our chats up to 13 Nov. Where they disagree, **Part B2 wins**.

# Part A — Security, networks, cloud & blockchain (the trust layer)

## A1. Goal in one sentence

Make any change to energy data **after it was measured** detectable by anyone, **without publishing the data itself**, and keep the plant safe and running whatever happens to the network.

## A2. The trust chain

```
ESP32 signs ─► NATS (TLS, per-device user) ─► gateway checks signature + sequence
     ─► raw stored locally (SQLite) ─► 15-min record per machine ─► Merkle tree
     ─► root anchored on Hedera ─► records + receipt in Neo4j ─► verifier: UNTOUCHED / TAMPERED
```

## A3. Cryptography, explained

| Concept | Explanation | Our use |
|---|---|---|
| **Hash (SHA-256)** | A function that turns any data into a 32-byte fingerprint. Deterministic, one-way, and changing 1 bit changes everything | Merkle leaves and nodes |
| **Digital signature** | A private key signs data; anyone with the public key can check it. Proves **who** sent it (authenticity) and that it **wasn't changed** (integrity) | Every packet |
| **Ed25519** | A fast elliptic-curve signature scheme: 32-byte private key, 32-byte public key, 64-byte signature. It hashes internally, so pre-hashing is redundant | Device signing key, one per ESP32 |
| **ECDSA (secp256k1)** | Another signature scheme, used by our Hedera **operator** account (0.0.9397741) | Paying for Hedera messages. **Separate from device keys** |
| **kid (key id)** | A name for a key, e.g. `esp32-01`. The gateway looks up the public key by kid and checks that this kid is allowed to speak for this machine (**per-kid machine binding**) | In every envelope |
| **Signed envelope** | `{"v":1,"kid":"esp32-01","body":"<JSON string>","sig":"<base64>"}`. The signature covers the **exact UTF-8 bytes** of `body` | Avoids C vs Python float formatting breaking signatures |
| **Sequence number** | A counter that only increases. A gap shows a lost or deleted packet; a repeat shows a **replay** (an attacker re-sending an old valid packet) | Gateway rejects seq ≤ last seen |
| **Merkle tree** | Hash pairs of hashes up to one root. Leaf = H(0x00 ‖ record), node = H(0x01 ‖ left ‖ right), odd node **promoted** (not duplicated). The prefixes stop a leaf being passed off as a node | One tree per period, one leaf per machine record |
| **Merkle root** | The 32-byte top hash: a fingerprint of every record in the period | What we anchor |
| **Inclusion proof** | The sibling hashes on the path from one leaf to the root. With 300 leaves: 9 levels → 9 × 32 = 288 bytes. Proves one record is in the batch **without revealing the others** | **Selective disclosure** to an auditor |
| **Hash commitment** | Publishing a hash commits you to data without revealing it. **This is not zero-knowledge** (no zk-SNARK); say "hash commitment" | Correct wording for judges |

## A4. Hedera, explained

| Concept | Explanation |
|---|---|
| **Hedera** | A public distributed ledger run by a council of organisations. Uses **hashgraph** consensus: fast (finality in 3–5 s), fair ordering, low fixed fees |
| **HCS (Hedera Consensus Service)** | Lets us post messages to a **topic**. The network gives each one an order (sequence number) and a consensus timestamp that can never change |
| **Topic** | A named message stream (ID like 0.0.xxxxx). We create one for batches; messages are `{v, type:"batch"\|"config"\|"settlement", batch_id, root, period, n}` |
| **Testnet / mainnet** | Testnet = free test network (our demo). Mainnet = real network, paid in HBAR |
| **Mirror node** | Public read API that returns topic messages. The verifier and dashboard use it |
| **HashScan** | Public web explorer: a judge can click a link and see our root and its timestamp |
| **Cost** | USD 0.0008 per message since Jan 2026. Anchoring every 5 min: 105,120 msgs/yr ≈ **USD 84/yr**; every 15 min ≈ **USD 28/yr**. *(The handover's "~USD 10/yr" used the old fee)* |
| **Key registry** | At commissioning, each device's public key + kid + machine is published on HCS. This answers "who guarantees the public key?" |
| **Offline queue** | If Hedera is unreachable, roots wait in the outbox and are anchored later; the record keeps its original period |

## A5. Networks, explained

| Concept | Explanation | Our use |
|---|---|---|
| **Publish/subscribe** | Senders publish to a subject; receivers subscribe. Nobody needs to know who's on the other side | Whole system |
| **NATS** | Lightweight, fast messaging server. **JetStream** adds persistence (stored, replayable streams). Several NATS servers can **mesh** across sites | Runs on the laptop |
| **MQTT** | Simple pub/sub protocol for small devices. NATS has an MQTT listener built in | ESP32s speak MQTT, laptop programs speak NATS |
| **TLS** | Encrypts the connection and authenticates the server with a certificate. Stops eavesdropping and tampering in transit | ESP32 ↔ NATS |
| **CA / certificate** | A certificate authority signs server certificates. We run our own small CA for the laptop | Dev certs; ESP32 pins our CA |
| **Per-device users + least privilege** | Each ESP32 has its own NATS user, allowed to publish **only** to its own subjects and subscribe only to its own setpoint. The dashboard only reads | Limits damage if one device is compromised |
| **Store-and-forward** | Keep messages locally when the link is down, send in order when it returns | ESP32 flash buffer; gateway outbox |
| **NTP / PTP** | Network time protocols. NTP = millisecond-level, enough for us; PTP = microsecond-level. Multi-site settlement needs a shared time base | Laptop + ESP32 |
| **IEC 62443** | Industrial cybersecurity standard: **zones** (groups of assets with the same security level) and **conduits** (controlled links between zones) | Field zone (STM32), edge zone (ESP32), site zone (laptop), cloud zone |
| **NIST SP 800-82r3** | US guide to operational technology (OT) security | Reference for our threat model |
| **OT / IT separation** | Plant control network kept separate from office/cloud | Setpoints never come straight from the cloud |

## A6. Cloud and storage

| Data | Where | Kept |
|---|---|---|
| Raw 5 s packets (signed) | Laptop SQLite | Rolling window (e.g. 30–90 days) |
| Outbox (records/roots not uploaded yet) | Laptop SQLite | Until confirmed |
| 15-min machine records | Neo4j cloud + laptop | Long term (accounting grade) |
| Merkle batches + Hedera receipts | Neo4j + Hedera | Long term |
| State checkpoints s_t (every 15 min) | ESP32 flash + Neo4j | Latest + history for θ drift |
| Settlements (real and `settlement_sim`) | Neo4j + Hedera | Long term |

**Neo4j** is a graph database. Our model links `Site → Machine → Record → Batch → HederaReceipt`, plus `Machine -[:PIPE]-> Machine`. Config changes made in the cloud (add or remove a node or edge) are **pulled and validated by the laptop** before being applied.

**Rules:**

- Raw data is never written to Hedera.
- Raw 5 s data never goes to Neo4j.
- Simulated data never enters real records.

## A7. Standards layer: AAS + OPC UA (after the trust layer)

| Concept | Explanation |
|---|---|
| **AAS (Asset Administration Shell, IEC 63278)** | The Industry 4.0 standard "digital ID card" of an asset, made of **submodels**. A **Type** (template, e.g. "absorption chiller") and an **Instance** (the chiller in factory Y) linked by `derivedFrom`. This is "baseline + configure" in a standard |
| **Semantic ID** | Each property points to a dictionary entry (ECLASS, IEC 61360), so "supply temperature" means the same across vendors |
| **Submodels we use** | Nameplate, TechnicalData, Asset Interfaces Description (driver bindings), TimeSeries, CarbonFootprint (ISO 14067), plus custom **EnergyModel** (θ, model version), **Topology** (pipes), **Provenance** (Hedera topic, latest root, calibration certificate) |
| **OPC UA (IEC 62541)** | The industrial runtime protocol: typed address space, subscriptions, built-in security (X.509 certificates, **Basic256Sha256** sign + encrypt) |
| **I4AAS** | "OPC UA for AAS" spec: generates the OPC UA address space from the AAS, giving one source of truth |
| **BaSyx** | Eclipse open-source AAS server (Docker) with a REST API. `basyx-python-sdk` authors AAS JSON |
| **asyncua** | Python OPC UA library for our gateway server |
| **Link type check** | Plant P = (A, L, τ). A link (p_i, p_j) is valid only if the carriers match and T_out(p_i) ≥ T_in,min(p_j). Example: tank at 55 °C → chiller needing 75 °C is **rejected** before deployment (Demo 5) |
| **Guardrails** | No OPC UA on the MCU; keep the model flat per asset; claim "any energy asset in a heat/cold/power system" (~8 types), not "any machine" |

## A8. Settlement between sites

- Node 1 and node 2 each sign their own pipe meter reading for the period.
- The gateway compares E_sent and E_received. If the gap is within the tolerance (pipe loss), it creates a `settlement`. If not, it raises a **mismatch flag**.
- The settlement hash (sent, received, λ price when ADMM runs, period) is anchored on Hedera as `type:"settlement"`.
- Node 3 settlements go to **`settlement_sim`** and are never mixed with real ones.

## A9. Software supply chain (after the Makeathon)

- **Signed releases:** gateway images signed with **cosign**; the laptop runs only images whose signature verifies.
- **Firmware:** signed images, **A/B OTA** with automatic rollback.
- **Model weights:** versioned, signed; the AAS EnergyModel records which version runs.

## A10. Threat model (what we protect against, and what we don't)

| Threat | Defence |
|---|---|
| Fake device sends data | Signature fails / unknown kid → rejected |
| Real device impersonates another machine | Per-kid machine binding + NATS subject permissions |
| Replay of old packets | Sequence numbers |
| Eavesdropping / tampering on WiFi | TLS |
| Editing the database afterwards | Merkle root on Hedera → verifier says TAMPERED |
| Deleting packets | Sequence gaps visible |
| Over-billing across the pipe | Two-sided metering + mismatch flag |
| Malicious cloud config | Laptop validates (type check) before applying |
| Key theft from flash | Flash Encryption / Secure Boot / ATECC608A (post-Makeathon) |
| **Not covered:** a wrong sensor, or a reading faked *before* signing | Calibration, seals, redundancy, energy-balance checks by the twin, accredited verifier. "Fraud becomes detectable and costly, not impossible" |
| **Not covered:** changes inside the current, not-yet-anchored period | Short periods; raw packets are individually signed anyway |

**What the proof guarantees:** the data hasn't changed since anchoring. It does **not** guarantee the data was correct at measurement time. The system does **not** replace an accredited verifier; it makes their work faster and cheaper.

## A11. Security rules for everyone

- Secrets (Hedera operator key, Neo4j password) live **only** in `infra/.env`, which is gitignored. Check with `git check-ignore infra/.env`.
- Device private keys are gitignored and never pasted in chat, prompts or commits.
- Work on branches; never push or merge to `main` without review.
- Dev mode (`ARGONAUTS_DEV=1`) uses 1-min periods and local certs. Never use dev keys in a real deployment.

## A12. Trust layer next steps (Mayssam)

1. Finish `mayssam/trust-layer` and open the PR: `contract/`, NATS + TLS + per-device permissions, key generation for 3 ESP32s, gateway (verify, replay check, SQLite + outbox), Merkle, Hedera topic, Neo4j writer, verifier CLI.
2. Give Haffouz `sign_packet()` in C for the ESP32 and test vectors (the same body must give the same signature in Python and C).
3. Give Youssef Atig the exact `proof.status` and `record` JSON + a read-only NATS user.
4. Two-node settlement + mismatch flag; `settlement_sim` path for node 3.
5. Key registry published on HCS (kid, public key, machine, date).
6. Demo 3 script: verify → edit 1 byte → verify → TAMPERED.
7. Then `mayssam/full-architecture`: AAS + OPC UA adapter (BaSyx, asyncua), config validation, ADMM messaging + settlement anchoring, signed releases, Neo4j graph for the GNN.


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
