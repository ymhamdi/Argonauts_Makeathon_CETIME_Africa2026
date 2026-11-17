# Smart & Provable Trigeneration — ARGONAUTS

Smart & Provable Trigeneration is the ARGONAUTS team's project (INSAT · IEEE IAS INSAT SBC) for **MAKEATHON AFRICA 2026** and the **IEEE TSYP14 IAS Challenge**. It turns waste heat into stored cold on a three-node rig, plans the rig with an MPC, and makes every reported energy figure **tamper-evident** (signed telemetry, Merkle batches anchored on Hedera, an independent auditor).

**Start here: [`docs/handoff.md`](docs/handoff.md)** (what each person does next, how to run the demo).

## Where the code is

| Branch | Owner | Contains | State |
|---|---|---|---|
| `main` | Mayssam Hergli | The stack: `contract/`, `security/`, `gateway/`, `infra/`, `scripts/`, `firmware/esp32/`, `docs/` | Merged (PR #2, `mayssam/multi-node`); contract v4: PR #3 |
| `mayssam/integration` | Mayssam Hergli | The stack on contract v4 + `edge_ai/` (Mhamdi) + `aas/` (Ons), wired into `scripts/demo.py` | PR to `main` |
| `mhamdi/edge-ai` | Youssef El Mhamdi | `edge_ai/`: the MPC planner and its estimator, on the stack's rig model; `docs/edge-ai/` | PR pending |
| `nouvelle-version` | Ons Sassi | `argonauts_aas_v3/`: contract v3 → AAS → read-only OPC UA server, plus a dashboard | Integrated as `aas/` (v4) on `mayssam/integration` |
| `haffouz/edge-ai` | Mohamed Amin Haffouz | First edge-AI prototype on its own synthetic rig (superseded by `edge_ai/` on `mhamdi/edge-ai`) | Kept for reference |
| `ons`, `mayssam/trust-layer`, `mhamdiyjarebfdash` | — | Earlier versions (an earlier AAS, the trust layer before multi-node, dashboard design groundwork) | Superseded or paused |

`contract/site.example.json` (v4) is the single source of truth for machines, variables, units and parameters. Its rules are in `contract/README.md`. Open a PR and ping the team before changing anything in `contract/`.

---

## What is built

### The stack (`main`)
- **Three nodes:**
  - `site1` (heater, stratified hot tank, pump_1, outlet pipe meter);
  - `site2` (Peltier chiller emulating an absorption chiller, cold tank, pump_2, inlet pipe meter);
  - `site3`, a digital twin of both on an ESP32-S3.
  
  One ESP32 signs each site; `pipe_12` carries heat from site1 to site2.
- **Signed telemetry:** `{v, kid, body, sig}`, Ed25519 over the exact bytes of `body`. The ESP32 component `argonauts_sign` (`firmware/esp32/sign_packet/`) keeps its sequence counter in NVS.
- **Gateway (`argogw`).** It verifies each packet:
  - subject, signature, kid↔device and device↔machine binding;
  - clock skew, open period, replay window;
  - **value checks against the contract**: unknown names, ranges, booleans, shared sensors.
  
  Only verified data is republished, on `argonauts.<site>.<machine>.verified`. Rejects go to `security.reject`.
- **Records and proofs:**
  - one canonical record per machine per period, in Merkle batches chained by `prev`;
  - the batch root and the contract hash anchored on the Hedera Consensus Service;
  - a Neo4j proof graph;
  - an outbox, so a Neo4j, Hedera or internet outage never stops ingestion.
- **Settlement** of the heat sent down `pipe_12` (outlet vs inlet meter), and twin-vs-reality alerts for `site3`.
- **Setpoint keeper.** It validates each planner `setpoint_request`, re-sends the setpoint every 10 s with a 60 s TTL, and stops after the request's TTL (at most 15 min). The STM32 falls back to its local schedule 60 s after the last setpoint.
- **Simulator** (`security/tools/sim_nodes.py`, `security/tools/rig_model.py`):
  - an energy-balanced model of the rig, with the STM32 modes and interlocks;
  - signs and publishes like the real boards.
- **Tooling:**
  - `security/verify.py` (independent audit: UNTOUCHED / TAMPERED);
  - `security/keytool.py` (device keys);
  - `infra/gen_auth.py` (least-privilege NATS users and ACLs from the contract);
  - `scripts/demo.py` (start, stop and status of the whole stack);
  - `scripts/watch_devices.py`, `scripts/venue_wifi.py`, `scripts/resilience.py`.

### Edge-AI planner (`edge_ai/`, branch `mhamdi/edge-ai`)
- **Plant model:** `security/tools/rig_model.py` itself, linearised around the operating point (no second set of equations or constants). Machine names, layer count and parameters come from the contract.
- **Stage 1:** a Kalman filter on the hot-tank layers and the cold tank.
- **Stage 2:** RLS with forgetting on the tank and pipe heat-loss coefficients, the drive exchanger and the Peltier efficiency.
- **Stage 3:** forecaster interface (persistence; GRU once trained).
- **MPC:** a MILP (HiGHS) in duties for heater_1, pump_1, chiller_1 and pump_2, solved every 300 s over a 3 h horizon.
- **Constraints:**
  - hard hot-tank ceiling `T_max_mpc` 55 °C;
  - soft bands on both tanks;
  - chiller allowed only above the drive-temperature threshold;
  - heater off when the cutoff is tripped or unknown.
- **Service:** a NATS service (`python -m edge_ai.planner`) that sends `setpoint_request`s to the keeper.
- **Validation:** an in-process harness on Mayssam's simulator, fixed plan vs MPC. See `edge_ai/README.md`.

### AAS / OPC UA (`aas/`, by Ons Sassi; from branch `nouvelle-version`)
- **Contract:** contract v4, checked with the gateway's own config check (`argosec.siteconfig`).
- **AAS:** builds Asset Administration Shells (IEC 63278), one Type per machine type and one Instance per machine. Pushing them to BaSyx is implemented but untested.
- **OPC UA:** serves the verified feed read-only on `opc.tcp://<laptop>:4840/argonauts`.
- `python -m aas validate | demo5 | build | serve | status`; on the demo laptop `scripts/demo.py start` runs the server. Details in `aas/README.md`.

### Not built yet
- **Firmware:**
  - STM32 firmware (the simulator's `Stm32` class stands in for it);
  - the full ESP32 application (only the signing component is in the repo).
- **Models:**
  - a trained GRU forecaster;
  - policy distillation for the microcontrollers;
  - predictive maintenance.
- **Tariff:** the official STEG tariff. The planner's costs use a labelled placeholder.

---

## Architecture

```
 ESP32s / sim_nodes ──MQTT/TLS 8883──► NATS ──TLS 4222──► gateway ──► SQLite ─ outbox ─► Neo4j
        ▲                               │  ▲                 │                     └──► Hedera HCS (roots, contract hash)
        │ setpoint (every 10 s)         │  │ *.verified      └─► *.verified, *.record, *.status, proof.status,
        └──────── keeper ◄─setpoint_request── planner (edge_ai.planner)     settlement, alert, security.reject
                                        │
 dashboard ◄──WebSocket/TLS 8443────────┤
 AAS / OPC UA server ◄──NATS (user aas)─┘
```

Every reader except the gateway and the bring-up tool gets `*.verified`, never the raw `*.telemetry`. NATS users and their permissions are generated from the contract (`infra/gen_auth.py`).

## Project structure

```
.
├── contract/          # site.example.json (v4), legacy/site.v3.json, schemas, invalid examples for the config-check demos, README (formats, subjects)
├── security/          # argosec (envelope, merkle, records, siteconfig, settlement…), keytool, verify.py, devices.json (public keys)
│   └── tools/         # sim_nodes.py (simulated nodes), rig_model.py (rig + STM32 model), fake_device.py, demo_overclaim.py
├── gateway/           # argogw: ingest, aggregator, liveness, keeper, settle, twin, outbox, anchor, graph, config_check
├── infra/             # docker-compose (NATS 2.14.3, Neo4j 5.26), nats.conf, gen-certs.sh, gen_auth.py, .env.example
├── scripts/           # demo.py, demo_planner.py (stand-in planner), watch_devices.py, venue_wifi.py, resilience.py
├── firmware/esp32/    # sign_packet: argonauts_sign ESP-IDF component, host test, test vectors
├── aas/               # [Ons] contract → AAS → read-only OPC UA server (python -m aas)
├── edge_ai/           # [Mhamdi] planner: rig.py, estimator.py, rig_mpc.py, planner.py, harness.py, gru.py, rls.py
├── docs/              # run.md, demo-checklist.md, dashboard-api.md, models.md, uart.md, variables.md, aas-feed.md, hedera.md,
│   ├── handover/      #   team handover notes
│   └── edge-ai/       #   [mhamdi/edge-ai] planner notes: handover, branch survey, mismatch plan, contract alignment
└── LICENSE
```

## Running

The stack runs on the demo laptop (Windows, Docker in WSL). Every step is in **`docs/run.md`**, with one command per step in `docs/demo-checklist.md`:

```powershell
python scripts\demo.py start      # NATS + Neo4j, gateway (dev mode), keeper, stand-in planner
python scripts\demo.py sim        # the 3 simulated nodes
python scripts\demo.py status --links
python scripts\demo.py stop
```

The edge-AI planner replaces the stand-in planner (`demo.py start --no-planner`, then `python -m edge_ai.planner`). Setup and the validation harness are in `edge_ai/README.md`.

Secrets live only in `infra/.env` (gitignored). Device private keys live only in `security/keys/` (gitignored).

## Tests

```sh
pytest security/tests gateway/tests infra/tests/test_gen_auth.py scripts/tests   # Hedera and Neo4j mocked
cd edge_ai && pytest -q                                                            # planner (needs security/ installed)
```

Live tests need a `nats-server` ≥ 2.14.3 binary, the dev device keys, or Hedera credentials. They skip themselves when these are missing. To check the ESP32 signing component on a PC, run `sh firmware/esp32/sign_packet/host_test/build.sh`, then `security/tests/test_esp32_host.py`.

## Documentation

| Doc | What |
|---|---|
| `contract/README.md` | Nodes, machine types, subjects, envelope, record, proof, settlement and alert formats |
| `docs/dashboard-api.md` | The exact JSON the dashboard receives |
| `docs/models.md` | Planner → keeper interface, rig model, STM32 model, twin |
| `docs/variables.md` | Every variable per machine: unit, measured or estimated, producer, users |
| `docs/uart.md` | STM32 ↔ ESP32 UART frames |
| `docs/aas-feed.md` | The verified feed for the AAS / OPC UA layer |
| `docs/hedera.md` | Proof topic and anchoring |
| `edge_ai/README.md`, `docs/edge-ai/` | The planner and its notes |

## License

MIT (`LICENSE`).
