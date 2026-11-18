# Overview: what is built, where, and what is not built yet

The detail behind the root [`README.md`](../README.md). It holds everything the README used to
list before 18 Nov 2026, brought up to date. Numbers: [`readme-facts.md`](readme-facts.md).

## Where the code is (18 Nov 2026)

| Branch | Owner | Contains | State |
|---|---|---|---|
| `main` | team | The stack (`contract/`, `security/`, `gateway/`, `infra/`, `scripts/`), `edge_ai/`, `aas/`, `dashboard/`, `firmware/`, `docs/` | PRs #1, #2 and #4–#9 merged; #3 closed (contract v4 came in with #4) |
| `mhamdi/twin3d` | Youssef El Mhamdi | `twin3d/`: the 3D digital twin, running the stack's own code | PR #10, draft |
| `mhamdi/edge-ai` | Youssef El Mhamdi | `edge_ai/` is on `main`; 2 newer commits (descaling alert, Stage 3 forecasters, a 24 h horizon option) | not merged, no PR yet |
| `youssef/firmware` | Youssef El Mhamdi | merged in #6 and #8; 3 newer commits (`sign_check` on a real ESP32) | not merged, no PR yet |
| `ons2` | Ons Sassi | 8 commits of 18 Nov: contract v4 "rig as built" (leak sensor, `T_safe_trip`, mode safe), firmware, gateway, simulator and dashboard changes | not merged, no PR yet |
| `nouvelle-version` | Ons Sassi | `argonauts_aas_v3/`: contract v3 → AAS → read-only OPC UA server, plus a dashboard | integrated as `aas/` (v4) in #4 |
| `haffouz/edge-ai` | Mohamed Amin Haffouz | First edge-AI prototype on its own synthetic rig | superseded by `edge_ai/`, kept for reference |
| `ons`, `mayssam/trust-layer`, `mhamdiyjarebfdash` | – | Earlier versions (an earlier AAS, the trust layer before multi-node, dashboard design groundwork) | superseded or paused |

`contract/site.example.json` (v4) is the single source of truth for machines, variables, units
and parameters. Its rules are in [`contract/README.md`](../contract/README.md). Open a PR and
ping the team before changing anything in `contract/`.

## What is built

### The stack
- **Three nodes:**
  - `site1`: heater, stratified hot tank (4 layers), pump_1, outlet pipe meter, ambient probe, TEG (logged only);
  - `site2`: Peltier chiller emulating an absorption chiller, cold tank, pump_2, inlet pipe meter, ambient probe;
  - `site3`: a digital twin of both, on an ESP32-S3 with a screen.

  One ESP32 signs each site; `pipe_12` carries heat from site1 to site2.
- **Signed telemetry:** `{v, kid, body, sig}`, Ed25519 over the exact bytes of `body`. The ESP32 component `argonauts_sign` (`firmware/esp32/sign_packet/`) keeps its sequence counter in NVS.
- **Gateway (`argogw`).** It verifies each packet:
  - subject, signature, kid↔device and device↔machine binding;
  - clock skew, open period, replay window;
  - **value checks against the contract**: unknown names, ranges, booleans, shared sensors.

  Only verified data is republished, on `argonauts.<site>.<machine>.verified`. Rejects go to `security.reject`.
- **Records and proofs:**
  - one canonical record per machine per period (1 min in dev mode, 15 min in production), in Merkle batches chained by `prev`;
  - the batch root and the contract hash anchored on the Hedera Consensus Service;
  - a Neo4j proof graph;
  - an outbox, so a Neo4j, Hedera or internet outage never stops ingestion.
- **Settlement** of the heat sent down `pipe_12` (outlet vs inlet meter): `ok`, `mismatch`, `unmetered`, `warming_up`. Twin-vs-reality alerts for `site3`: `twin_divergence` (threshold) and `twin_drift` (CUSUM).
- **Setpoint keeper.** It validates each planner `setpoint_request`, re-sends the setpoint every 10 s with a 60 s TTL, and stops after the request's TTL (at most 15 min). The STM32 switches to `local_fallback` 60 s after the last valid setpoint: a **thermostat** in the firmware (heater 1.0 at T_top ≤ 50 °C, 0 from 53 °C; pumps 0.6; Peltier 0.5 from T_cold ≥ 12 °C, 0 at 10 °C; [`uart.md`](uart.md) §5.2). It replaced the fixed placeholder schedule in PR #9.
- **Simulator** (`security/tools/sim_nodes.py`, `security/tools/rig_model.py`):
  - an energy-balanced model of the rig, with the STM32 modes and interlocks;
  - signs and publishes like the real boards.
- **Tooling:**
  - `security/verify.py` (independent audit: UNTOUCHED / TAMPERED);
  - `security/keytool.py` (device keys);
  - `infra/gen_auth.py` (least-privilege NATS users and ACLs from the contract);
  - `scripts/demo.py` (start, stop, status and every demo step of the whole stack);
  - `scripts/watch_devices.py`, `scripts/venue_wifi.py`, `scripts/resilience.py`, `scripts/fallback_study.py`.

### Edge-AI planner (`edge_ai/`)
- **Plant model:** `security/tools/rig_model.py` itself, linearised around the operating point (no second set of equations or constants). Machine names, layer count and parameters come from the contract.
- **Stage 1:** a Kalman filter on the hot-tank layers and the cold tank.
- **Stage 2:** RLS with forgetting on the tank and pipe heat-loss coefficients, the drive exchanger and the Peltier efficiency.
- **Stage 3:** forecaster interface (persistence; the GRU is refused until trained).
- **MPC:** a MILP (HiGHS) in duties for heater_1, pump_1, chiller_1 and pump_2, solved every 300 s over a 3 h horizon.
- **Constraints:**
  - hard hot-tank ceiling `T_max_mpc` 55 °C;
  - soft bands on both tanks;
  - chiller allowed only above the drive-temperature threshold;
  - heater off when the cutoff is tripped or unknown.
- **Service:** a NATS service (`python -m edge_ai.planner`, or `demo.py start --planner edge_ai`) that sends `setpoint_request`s to the keeper.
- **Validation:** an in-process harness on the stack's simulator, fixed plan vs MPC. See [`edge_ai/README.md`](../edge_ai/README.md) and `edge_ai/results/`.

### AAS / OPC UA (`aas/`, by Ons Sassi; from branch `nouvelle-version`)
- **Contract:** contract v4, checked with the gateway's own config check (`argosec.siteconfig`).
- **AAS:** builds Asset Administration Shells (IEC 63278), one Type per machine type and one Instance per machine. Pushing them to BaSyx is implemented but untested.
- **OPC UA:** serves the verified feed read-only on `opc.tcp://<laptop>:4840/argonauts`.
- `python -m aas validate | demo5 | build | serve | status`; on the demo laptop `scripts/demo.py start` runs the server. Details in [`aas/README.md`](../aas/README.md).

### Dashboard (`dashboard/`)
- Eight screens: Vue d'ensemble, Preuve, Tuyau & règlement, Alertes, IA, Jumeau vs réel, Machines (AAS), Détail par site.
- The backend reads NATS as the read-only `dashboard` user and serves `http://localhost:8080`; the password never reaches the browser.
- No build step and no internet: uPlot 1.6.32 and Barlow are vendored. Light theme by default, `?theme=dark`.
- Details and rules: [`dashboard/README.md`](../dashboard/README.md); the JSON it receives: [`dashboard-api.md`](dashboard-api.md).

### Firmware (`firmware/`)
- **Done, host-tested:** the frame codec (both MCUs), the ESP32 5 s window and decisions, the STM32 control (modes, interlocks), application core and sensor arithmetic.
- **Builds:** the ESP32 node application (ESP-IDF v5.5.6, 0 warnings). Not yet run on a board.
- **On the live stack:** 18 Nov, the firmware's C code ran as virtual boards for site1 and site2 ([`runs/2026-11-18/`](runs/2026-11-18/README.md)).
- Status table: [`firmware/README.md`](../firmware/README.md).

## Not built yet
- **Firmware:** the STM32 board code (HAL), which needs the hardware answers (board, pins, ROM IDs, K-factor, shunt); running the ESP32 node app on a board.
- **Models:** a trained GRU forecaster; policy distillation for the microcontrollers; predictive maintenance on `main` (a descaling alert exists on `mhamdi/edge-ai`, not merged).
- **Tariff:** the official STEG tariff. The planner's costs use a labelled placeholder.

## Architecture

```
 ESP32s / sim_nodes ──MQTT/TLS 8883──► NATS ──TLS 4222──► gateway ──► SQLite ─ outbox ─► Neo4j
        ▲                               │  ▲                 │                     └──► Hedera HCS (roots, contract hash)
        │ setpoint (every 10 s)         │  │ *.verified      └─► *.verified, *.record, *.status, proof.status,
        └──────── keeper ◄─setpoint_request── planner (edge_ai.planner)     settlement, alert, security.reject
                                        │
 dashboard :8080 ◄──NATS (user dashboard)┤
 AAS / OPC UA server ◄──NATS (user aas)──┘
```

Every reader except the gateway and the bring-up tool gets `*.verified`, never the raw
`*.telemetry`. NATS users and their permissions are generated from the contract
(`infra/gen_auth.py`). NATS also has a WebSocket/TLS listener on 8443 (`infra/README.md`); the
dashboard does not use it: its backend reads NATS and serves the page on :8080.

## Running

The stack runs on the demo laptop (Windows; NATS native or in Docker, Neo4j in Docker). Every
step is in [`run.md`](run.md), with one command per step in [`demo-checklist.md`](demo-checklist.md):

```powershell
python scripts\demo.py start      # NATS + Neo4j, gateway (dev mode), keeper, stand-in planner, OPC UA, dashboard
python scripts\demo.py sim        # the 3 simulated nodes
python scripts\demo.py status --links
python scripts\demo.py stop
```

`demo.py start --planner edge_ai` runs the MPC instead of the stand-in planner; `--planner none`
lets an external planner send the requests. Setup and the validation harness are in
[`edge_ai/README.md`](../edge_ai/README.md).

Secrets live only in `infra/.env` (gitignored). Device private keys live only in
`security/keys/` (gitignored).

## Tests

```powershell
foreach ($p in "security","gateway","dashboard","firmware","infra","aas","scripts","edge_ai") { .venv\Scripts\python -m pytest -q "$p\tests" }
```

18 Nov, `main` @ `6ea14bc`: 403 passed, 28 skipped, 0 failed. Hedera and Neo4j are mocked.
Live tests need a `nats-server` ≥ 2.14.3 binary (`ARGO_NATS_SERVER`), the dev device keys, or
Hedera credentials, and skip themselves when these are missing. To check the ESP32 signing
component on a PC, run `sh firmware/esp32/sign_packet/host_test/build.sh`, then
`security/tests/test_esp32_host.py`.
