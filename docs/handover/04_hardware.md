# ARGONAUTS — 4. Hardware & Edge

*Smart & Provable Trigeneration · team handover · 13 Nov 2026*  
**Owners: Mohamed Amin Haffouz + Youssef El Mhamdi**


## How to read this file

This is one of five handover files: **Trigeneration**, **AI**, **Dashboard**, **Hardware**, **Security & Networks**.

- **Part A** covers this topic in depth. Every technical term is explained the first time it appears.
- **Part B** is the same in all five files: the whole project on one page, the final decisions, owners, milestones and next steps for everyone.

It merges four sources: the French *Fiche de synthèse*, Haffouz's notes 01 (AAS + OPC UA), 02 (edge + models) and 04 (1→N + state), and everything decided in our chats up to 13 Nov. Where they disagree, **Part B2 wins**.

# Part A — Hardware & edge

## A1. The principle: separate what must never fail from what may fail

- **Deterministic** tasks, such as reading a sensor or cutting a heater, must happen at a guaranteed time.
- **Non-deterministic** tasks, such as WiFi or cryptography, take a variable time.

If one chip did both, a stuck WiFi stack could delay a safety cut-off. So each physical node has **two microcontrollers linked by UART**:

```
Sensors ─► STM32 (control + safety + inference) ─UART─► ESP32 (signing + WiFi + OTA) ─► laptop
              │
        Pumps / heater / Peltier          + independent thermostat that cuts power at 60 °C
```

| | ESP32 only | **ESP32 + STM32 (chosen)** |
|---|---|---|
| Networking | Native WiFi/BLE | ESP32 does it |
| Real-time determinism | WiFi + FreeRTOS jitter | STM32 dedicated to control |
| Safety argument | Weak: comms and control share a chip | Strong: control keeps running if comms crash |
| ML inference | OK (ESP-DL, TFLite Micro) | Mature (STM32Cube.AI) |
| Cost / complexity | Lower | Slightly higher (UART link) |

**Fallback:** if parts are missing, a single ESP32-S3 can run a node. In that case we say the determinism limitation openly.

## A2. The three nodes

| Node | Boards | Drives / measures | Connection |
|---|---|---|---|
| **Node 1 (site1)** | STM32 + ESP32 | Heater, hot tank (4 temperature layers), pump 1, TEG, pipe outlet flow + temperature | WiFi to laptop; **shared pipe** to node 2 |
| **Node 2 (site2)** | STM32 + ESP32 | Peltier "chiller", cold tank, pump 2, pipe inlet flow + temperature | WiFi to laptop; shared pipe to node 1 |
| **Node 3 (site3)** | ESP32-S3 with OLED screen | Nothing physical: runs the twin display and virtual site | **Wireless only**; optional ESP-NOW fallback |

The pipe is metered **on both sides**: node 1 measures what leaves, node 2 measures what arrives. The comparison catches over-billing or sensor drift.

## A3. Concepts, explained

### Boards and links

| Concept | Explanation |
|---|---|
| **Microcontroller (MCU)** | A small computer on one chip: CPU, memory, input/output pins. Runs one program, no operating system or a tiny one |
| **STM32** | ST's ARM Cortex-M MCU family. Precise timers, many ADCs, good for real-time control. Our role: read, protect, decide |
| **ESP32** | Espressif MCU with built-in WiFi and Bluetooth. Our role: sign, send, buffer, update. The **S3** variant adds AI instructions and supports PSRAM |
| **UART** | Simple serial link: TX/RX wires, both sides agree on a speed (e.g. 115200 baud). Carries the STM32 → ESP32 frame. Add a **CRC** (checksum) so corrupted frames are dropped |
| **FreeRTOS** | A small real-time operating system used on the ESP32; runs several tasks (WiFi, signing, buffer) |
| **Watchdog (IWDG)** | A hardware timer the program must "kick" regularly. If the program hangs, the watchdog resets the chip |
| **OTA** | Over-the-air update: new firmware sent over WiFi. With **A/B partitions**, the new image goes to the unused slot and the chip rolls back automatically if it fails to boot |
| **NVS** | Non-volatile storage on the ESP32 (survives reboot). Holds the sequence counter, reserved in blocks, so a reboot never reuses a sequence number |
| **SPI flash buffer** | When WiFi is down, the ESP32 stores signed packets in order in flash and resends them later. The timestamp stays valid because it is inside the signed body |
| **ESP-NOW** | Espressif's direct radio link between ESP32s, no router needed. Optional fallback for node 3 |

### Sensors and actuators

| Concept | Explanation |
|---|---|
| **ADC** | Analog-to-digital converter: turns a voltage into a number (e.g. 12-bit = 0–4095) |
| **PT100** | Platinum temperature sensor, 100 Ω at 0 °C; precise. Needs a converter like the MAX31865 |
| **NTC thermistor** | Resistance drops as temperature rises; cheap, less linear. Read with a voltage divider + ADC |
| **DS18B20** | Digital temperature sensor on a 1-wire bus; several sensors on one pin. Practical for the 4 tank layers |
| **Turbine flowmeter** | A propeller turns with the flow and gives pulses; pulses/second × calibration factor = L/min |
| **Current / power sensor (e.g. INA219/INA226)** | Measures voltage and current → electrical power of the heater, Peltier, pumps |
| **Accelerometer** | Measures vibration on pumps → FFT for maintenance. Needs **kHz sampling** (Nyquist) on a separate chain, not the 1 Hz loop |
| **PWM** | Pulse-width modulation: switching power on/off fast; the duty cycle (% on) sets pump speed or heater power |
| **MOSFET driver / relay** | A MOSFET switches the 12 V loads from a 3.3 V MCU pin; a relay is a mechanical switch |
| **4–20 mA loop** | Industrial standard: a value encoded as current, 4 mA = minimum, 20 mA = maximum, **0 mA = broken wire** |
| **Modbus RTU** | Industrial master/slave protocol, very common on real PLCs and meters |
| **RS485** | The electrical layer under Modbus RTU: two wires, differential signal, noise-resistant, long distance. A transceiver (e.g. MAX485) adapts levels |
| **PLC** | Programmable logic controller: the industrial computer in real factories. Real deployment reads them through Modbus or OPC UA |

### Safety

| Concept | Explanation |
|---|---|
| **Interlock** | A protection that blocks a dangerous state independently of the main control |
| **Thermostatic cut-off (KSD301, 60 °C)** | A bimetal switch in series with the heater's power: it opens at 60 °C **with no software and no network**. The last line of defence |
| **Output clipping** | The STM32 limits the AI policy's outputs to safe ranges before applying them |
| **SIL** | Safety Integrity Level (IEC 61508). Our thermostat is **not SIL-certified**: fine for a demo, not for a factory as-is |
| **Fail-safe default** | On reboot or lost link, heater OFF, pumps to a safe speed |

### Securing the device

| Concept | Explanation |
|---|---|
| **Secure Boot** | The ESP32 only boots firmware signed with our key → nobody can flash malicious code |
| **Flash Encryption** | Flash contents (including the private signing key) are encrypted with a key burned in the chip → reading the flash gives nothing |
| **eFuse** | One-time-programmable bits in the chip that hold those keys; once burned, can't be changed. **Careful: irreversible.** Use dev mode for the Makeathon |
| **ATECC608A** | A secure element chip that stores the private key and signs inside it; the key never leaves. Optional upgrade |
| **NTP / RTC** | NTP gets accurate time over the network; an RTC module (e.g. DS3231) keeps time when offline. Timestamps in signed packets need one or both |

## A4. Data flow inside a node

1. The STM32 reads all sensors at **1 Hz**.
2. It checks interlocks and runs the policy (or a fixed schedule), then sets PWM outputs.
3. Every second it sends a UART frame to the ESP32: `{t, values…, actuators…, crc}`.
4. The ESP32 aggregates **5 s** of data and builds `body` (site, machine, seq, timestamp, values, source).
5. It signs the exact bytes of `body` with Ed25519 and wraps it as `{v, kid, body, sig}`.
6. It publishes over MQTT/TLS to NATS on the laptop. If offline, it stores the packet in the flash buffer.
7. It subscribes to its `setpoint` subject and forwards valid setpoints to the STM32, which still clips them.

## A5. Rig build checklist

| Item | Qty | Node | Note |
|---|---|---|---|
| STM32 board (e.g. Nucleo / Blue Pill) | 2 | 1, 2 | +1 to order |
| ESP32 DevKit | 2 | 1, 2 | |
| ESP32-S3 with OLED | 1 | 3 | to order |
| Insulated tanks | 2 | 1, 2 | hot + cold |
| 12 V heater + KSD301 60 °C thermostat | 1 | 1 | thermostat in series with heater power |
| Peltier module + heatsink + fan | 1 | 2 | |
| TEG module | 1 | 1 | symbolic |
| 12 V pumps + MOSFET drivers | 2 | 1, 2 | PWM |
| Temperature sensors | ≥ 10 | all | 4 per tank + pipe in/out |
| Flowmeters | 2 | pipe ends | one per side |
| Power sensors | 2–3 | 1, 2 | heater, Peltier |
| Accelerometer | 1 | 1 | pump vibration (kHz chain) |
| 12 V power supply + fuses + emergency switch | 1 | all | |
| Silicone tubing, fittings, insulation | — | pipe | |
| Spares | — | — | 1 ESP32, sensors, fuses, cables |

## A6. Honest limits (Q&A)

- **If the ESP32 crashes:** control and safety live on the STM32, and a watchdog restarts the ESP32. Admit a traceability gap during the outage (packets resume with the next sequence number).
- **Peltier ≠ absorption chiller:** it validates the architecture, not real thermal performance.
- **The thermostat is not SIL-certified.**
- **"Factory managers won't rewrite PLCs":** we sit on top of them, reading Modbus / OPC UA (read-only first). Mapping registers takes hours to days.
- **MCU → gateway over plain Modbus is unsigned** in a real plant. We close this gap by signing on the ESP32.

## A7. Hardware next steps (Haffouz, Youssef El Mhamdi)

1. **Today:** order +2 ESP32 (one S3 with OLED), +1 STM32, 2 flowmeters, pipe temperature sensors, spare fuses.
2. Mechanical: tanks, pipe between nodes 1 and 2, sensor placement (4 layers per tank, pipe in/out).
3. Power: 12 V supply, fuses, KSD301 in series with the heater, emergency stop. **Test the cut-off before anything else.**
4. STM32 firmware: 1 Hz read, interlocks, PWM, UART frame with CRC, watchdog, fail-safe defaults.
5. ESP32 firmware: UART read, 5 s packet, `sign_packet()` from the trust layer, MQTT/TLS, flash buffer, sequence numbers in NVS, setpoint subscription.
6. Node 3: ESP32-S3 + OLED showing twin values and divergence alert; `source: simulated`.
7. Time: NTP on boot; RTC if the venue network is unreliable.
8. Separate vibration chain (accelerometer at kHz → FFT on ESP32 or laptop).
9. After the Makeathon: signed releases + A/B OTA; Secure Boot / Flash Encryption on a spare board only.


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
