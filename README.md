# Smart & Provable Trigeneration — ARGONAUTS

Smart & Provable Trigeneration is the ARGONAUTS team's project (INSAT · IEEE IAS INSAT SBC) for **MAKEATHON AFRICA 2026** and the **IEEE TSYP14 IAS Challenge**. It turns industrial waste heat into stored cold and makes every reported energy saving **tamper-evident**. This repository contains two things:

- **The trust layer:** signed ESP32 telemetry, a verifying gateway, Merkle batches anchored on Hedera, and an independent auditor.
- **A machine-integration toolkit:** it validates new equipment against a plant description and adds it through a small Flask UI.

> **Where the code is.** `main` holds only this README and the license. Each module lives on its owner's branch until it is reviewed and merged:
>
> | Branch | Owner | Contains |
> |---|---|---|
> | `main` | — | `README.md`, `LICENSE` |
> | `mayssam/trust-layer` | Mayssam Hergli | `contract/`, `security/`, `gateway/`, `infra/`, `docs/` |
> | `ons` | Ons Sassi | `integration_machines_etapes_1_a_7/` |
>
> Message formats, subjects and the site file are defined in `contract/README.md` (on `mayssam/trust-layer`). That file is the source of truth: open a PR and ping the team before you change anything in `contract/`.

---

## Features

### Trust layer: `contract/`, `security/`, `gateway/`, `infra/` (branch `mayssam/trust-layer`)
- **Signed telemetry envelope:** `{v, kid, body, sig}`, with an Ed25519 signature over the exact UTF-8 bytes of `body` (the body is never re-serialised).
- **ESP32 signing component** (`argonauts_sign`, C/ESP-IDF, libsodium):
  - `sign_packet()` produces the envelope.
  - The sequence counter is kept in NVS, so it survives reboots.
- **Gateway verification pipeline** (`argogw`). It checks the subject, signature, kid↔device binding, device↔machine ownership (from `site.json`), clock skew (±5 min), whether the period is still open, and replays (64-wide window).
  - Rejected envelopes are dropped and reported on `argonauts.site1.security.reject`.
  - Reject reasons: `malformed`, `unknown_kid`, `bad_sig`, `kid_mismatch`, `machine_not_allowed`, `subject_mismatch`, `replay`, `clock_skew`, `late`.
- **Per-period records.** There is one canonical record per machine per period: 15 min by default, 1 min in dev mode. It holds min/avg/max, kWh (trapezoid rule over `W` variables) and a `raw_digest` of the exact signed raw bodies.
- **Merkle batches:**
  - Domain-separated leaves and nodes (`0x00` / `0x01` prefixes); an odd node is promoted, never duplicated.
  - Each batch's root is chained to the previous root (`prev`).
- **Hedera Consensus Service anchoring.** Only fingerprints go on-chain: the batch root and the `site.json` hash. The topic's submit key is the operator key.
- **Neo4j proof graph:** `Site`, `Machine` (`FEEDS`), `Record`, `Batch` (`PREV` chain), `HederaTx` and `Config` nodes.
- **Outbox with retry.** If Hedera or Neo4j is down, ingestion continues and the pending work is retried with exponential backoff (5 s up to 5 min).
- **Liveness.** A machine is marked offline after 15 s without a verified heartbeat. Its status is republished on every change and every 30 s.
- **Semantic site-config check** (`argogw.config_check`). It rejects physically inconsistent rigs, for example a chiller that needs ≥ 75 °C fed from a 55 °C tank. The gateway refuses to start with an invalid `SITE_JSON`.
- **Independent auditor** (`security/verify.py`). It rebuilds records and Merkle roots from the signed raw bodies and compares them with the Hedera mirror node.
  - Verdict: **UNTOUCHED** or **TAMPERED**. It also checks per-machine inclusion proofs and the `prev` chain.
  - `--tamper-demo` runs the same check on a modified copy of the database.
- **Key management** (`security/keytool.py`): generate, rotate, list and revoke device keys, and export an NVS provisioning CSV for the ESP32.
- **Fake ESP32** (`security/tools/fake_device.py`) publishes real signed envelopes over MQTT+TLS. It has attack modes: `badsig`, `replay`, `wrongkey`, `foreign`.
- **Least-privilege broker.**
  - NATS users and ACLs are generated from `site.json`. Each ESP32 may only publish its own machines' telemetry and heartbeats, and the dashboard user is read-only.
  - TLS is on every listener, with a local dev CA (ECDSA P-256).

### Machine-integration toolkit: `integration_machines_etapes_1_a_7/` (branch `ons`, French)
- **Step 1, families:** a catalogue of 8 machine families: `boiler`, `cogeneration_unit`, `absorption_chiller`, `electric_chiller`, `heat_exchanger`, `pump`, `thermal_storage_tank`, `cooling_tower`.
- **Step 2, attributes:** generic and family-specific attributes. Unknown values stay `null`.
- **Step 3, templates:** one fill-in JSON template per family, listing its required technical fields.
- **Step 4, validation:** JSON Schema (Draft 2020-12, with format checks) for a single machine.
- **Step 5, physical compatibility:**
  - Values must be positive; efficiencies must be in ]0, 100] %; COP must be > 0; minimum temperature must be below maximum.
  - Configurable per-family min/max limits.
  - Connection checks: both machines exist, energy carrier matches, source temperature ≥ required temperature, available capacity ≥ required capacity.
- **Step 6, controlled integration:** adds a machine to a plant after all checks pass, and writes a **new** output file. The source file is never overwritten.
- **Step 7, Flask web UI:** load a family template, edit or import JSON, validate, then integrate into `data/installation.json` (saved atomically).

### Not in the repository yet
The handover docs (`docs/handover/`) describe these as planned. None of them has code on any branch yet: STM32 firmware, the full ESP32 application firmware (only the signing component exists), the demand forecaster (LightGBM/GRU), MPC, policy distillation (TFLite Micro / X-CUBE-AI), the digital twin (EKF/RLS), predictive maintenance (CUSUM/FFT), the web dashboard, the controller, the AAS/OPC UA adapter, and the energy simulator.

---

## Tech Stack & Architecture

| Layer | Technology |
|---|---|
| Languages | Python ≥ 3.10 (the gateway image uses `python:3.12.10-slim`); C (gnu17) for the ESP-IDF component |
| Messaging | NATS `2.14.3` with MQTT 3.1.1, JetStream and WebSocket, all over TLS |
| Storage | SQLite (gateway, local); Neo4j `5.26.0-community`; Hedera Consensus Service (testnet) plus its mirror-node REST API |
| Python libraries | `PyNaCl`, `jsonschema`, `nats-py`, `neo4j`, `hiero-sdk-python`, `httpx`, `paho-mqtt` (tools), `bcrypt` (`gen_auth.py`), `Flask` 3.x |
| Web UI | Flask + Jinja template + vanilla JS (`fetch`) + CSS |
| Firmware | ESP-IDF ≥ 5.0 component, `espressif/libsodium` |
| Tooling | Docker Compose, OpenSSL (dev PKI), pytest, unittest |

### Data flow: trust layer

```
 ESP32 (argonauts_sign)          ── MQTT/TLS :8883 ──►  ┌────────────────────────────────────────┐
 or security/tools/fake_device.py   argonauts/site1/…   │ NATS (MQTT + JetStream + WebSocket)    │
                                                        │ ACLs generated from contract/site.json │
                                                        └───────┬────────────────────▲───────────┘
                                         NATS/TLS :4222         │                    │ WebSocket/TLS :8443
                                                                ▼                    │ (read-only "dashboard" user)
                                   ┌────────────────────────────────────┐
                                   │ gateway (argogw)                   │──► SQLite: raw signed bodies, seq state,
                                   │ verify → store → aggregate per     │    records, batches, configs, outbox
                                   │ period → Merkle root → outbox      │──► Neo4j (bolt :7687): proof graph
                                   └────────────────────────────────────┘──► Hedera HCS: batch root + prev, config hash
                                     publishes: <machine>.record · <machine>.status · proof.status · security.reject

 Auditor: security/verify.py ── signed raw bodies (SQLite) + devices.json + site.json ──► recomputed roots ──► Hedera mirror node
```

NATS maps MQTT topics to subjects by replacing `/` with `.`, so `argonauts/site1/heater_1/telemetry` becomes `argonauts.site1.heater_1.telemetry`.

### Data flow: machine-integration toolkit

```
 étape 1 families ─► étape 2 attributes ─► étape 3 templates
                                                │
 machine JSON ─► étape 4 schema ─► étape 5 physical + connection rules ─► étape 6 integrate ─► new installation JSON
                 └─────────────── wrapped by the étape 7 Flask UI (data/installation.json) ───────────────┘
```

> **The two halves are independent today.** The gateway's config check uses `contract/site.json`, where machine types look like `electric_heater` and `peltier_chiller` and carriers are `heat` / `cold` / `elec`. The integration toolkit uses its own asset schema, where `asset_type` is for example `absorption_chiller` and carriers are `hot_water`, `chilled_water`, and so on. [TODO: Verify how and when the integration toolkit's asset model will be mapped to `contract/site.json` (the planned AAS / OPC UA layer).]

---

## Project Structure

The full project across all branches. Paths are relative to the repository root of each branch.

```
.
├── README.md                             # [main] this file
├── LICENSE                               # [all branches] MIT
│
├── contract/                             # [mayssam/trust-layer] Shared interfaces: firmware ↔ gateway ↔ control ↔ dashboard
│   ├── README.md                         # Transport, subjects, envelope, record, proof formats (source of truth)
│   ├── envelope.schema.json              # Signed envelope + body schema
│   ├── site.schema.json                  # Site file schema (structure only)
│   ├── site.example.json                 # Demo rig: 5 machines, 2 ESP32s; passes the config check
│   └── site.invalid.example.json         # Same rig; chiller needs 75 °C from a 55 °C tank, so it fails
├── security/                             # [mayssam/trust-layer] Package "argonauts-security" + tools
│   ├── argosec/                          # envelope, merkle, records, canonical, siteconfig, keys, envfile
│   ├── keytool.py                        # Device Ed25519 keys: gen [--rotate] | list | nvs | revoke
│   ├── devices.json                      # PUBLIC key registry (private keys live in security/keys/, gitignored)
│   ├── verify.py                         # Independent audit → UNTOUCHED / TAMPERED
│   ├── tools/fake_device.py              # Simulated ESP32 over MQTT+TLS (+ attack modes)
│   ├── esp32/                            # ESP-IDF component "argonauts_sign" + host test harness
│   └── tests/
├── gateway/                              # [mayssam/trust-layer] Package "argonauts-gateway"
│   ├── argogw/                           # main, service, ingest, aggregator, liveness, store, outbox, anchor, graph, config, config_check
│   ├── scripts/create_topic.py           # One-time Hedera topic creation
│   ├── Dockerfile                        # Build from repo root: docker build -f gateway/Dockerfile .
│   └── tests/
├── infra/                                # [mayssam/trust-layer] Local stack
│   ├── docker-compose.yml                # nats, neo4j, gateway (profile "gateway")
│   ├── nats/nats.conf                    # TLS listeners, JetStream, MQTT, WebSocket
│   ├── gen-certs.sh                      # Dev CA + server cert → infra/nats/certs/ (gitignored)
│   ├── gen_auth.py                       # NATS users/ACLs from site.json → nats/auth.conf; passwords → .env
│   ├── .env.example                      # Every setting, no values
│   └── tests/
├── docs/                                 # [mayssam/trust-layer]
│   ├── hedera.md                         # Testnet proof topic + first live anchored batch
│   └── handover/                         # 01 trigeneration · 02 AI · 03 dashboard · 04 hardware · 05 security
│
├── .venv/                                # [ons] committed virtual environment (machine-specific; create your own)
└── integration_machines_etapes_1_a_7/    # [ons] Machine-integration toolkit (steps 1–7, French)
    ├── README.md                         # Detailed French guide (Windows setup, steps, limits)
    ├── etape1_modelisation/              # Machine family catalogue
    ├── etape2_attributs/                 # Generic + family-specific attributes
    ├── etape3_templates/                 # JSON template per family
    ├── etape4_validation/                # Machine schema + validate_asset.py + example pump
    ├── etape5_compatibilite/             # Physical/connection rules + validate_plant.py + example plant
    ├── etape6_integration/               # integrate_asset.py (+ legacy integrate_asset_original.py) + examples
    ├── etape7_interface/                 # Flask app: app.py, templates/, static/, data/installation.json
    └── tests/test_smoke.py
```

> `etape7_interface/` keeps its own copies of the step 3, 4 and 5 JSON files. They are identical to the originals today, so keep them in sync when you edit either one.

---

## Prerequisites

| Tool | Version | Needed for |
|---|---|---|
| Git | — | Cloning and switching between module branches |
| Python | ≥ 3.10 | Everything in Python |
| Docker + Docker Compose v2 | — | NATS and Neo4j (and optionally the gateway container) |
| OpenSSL + a POSIX `sh` | — | `infra/gen-certs.sh` (on Windows, use Git Bash) |
| Hedera testnet account | ECDSA (secp256k1) key | Anchoring. Optional: without it, the gateway keeps ingesting and queues the work in the outbox |
| `nats-server` binary | ≥ 2.14.3 (or 2.12.12) | Live integration tests only. Earlier versions have an MQTT ACL bypass (CVE-2026-58214) |
| ESP-IDF | ≥ 5.0 | Building the ESP32 firmware component |
| C compiler + libsodium | — | Building the ESP32 component on a PC (host test) |

---

## Installation & Setup

### 1. Clone and check out the module branches

Until the branches are merged, use one working folder per branch. `git worktree` lets one clone hold both:

```sh
git clone https://github.com/ymhamdi/smart-provable-trigeneration_IASCHALLENGE_TSYP14.git trigeneration
cd trigeneration

git worktree add ../trigeneration-trust-layer mayssam/trust-layer   # trust layer
git worktree add ../trigeneration-ons ons                          # machine-integration toolkit
```

Unless stated otherwise, each command below runs from the root of the worktree for that module's branch.

### 2. Install dependencies

Trust layer (in `trigeneration-trust-layer/`):

```sh
python -m venv .venv
. .venv/Scripts/activate            # Git Bash on Windows
# .\.venv\Scripts\Activate.ps1      # PowerShell
# . .venv/bin/activate              # Linux / macOS

pip install -e "security[tools]" -e gateway bcrypt   # editable installs; paths are resolved from the repo root
pip install pytest                                   # [TODO: Verify — pytest is not declared in any pyproject.toml]
```

Machine-integration toolkit (in `trigeneration-ons/integration_machines_etapes_1_a_7/`):

```sh
cd etape7_interface
python -m venv .venv                # don't use the committed root .venv: it points to another machine's Python
. .venv/Scripts/activate            # or .\.venv\Scripts\Activate.ps1 / . .venv/bin/activate
pip install -r requirements.txt     # Flask>=3.0,<4.0 · jsonschema>=4.20,<5.0
```

### 3. Certificates, users and secrets (one time, trust layer)

```sh
sh infra/gen-certs.sh        # dev CA + server cert → infra/nats/certs/ (CA is reused on later runs)
python infra/gen_auth.py     # creates infra/.env from .env.example if missing, fills every empty
                             # NATS_PASS_* and NEO4J_PASSWORD, writes infra/nats/auth.conf (bcrypt hashes only)
```

- Re-run `gen_auth.py` whenever `site.json` changes which machines a device owns. It refuses to run on an invalid site file.
- For real ESP32s, add the laptop's LAN IP to `NATS_HOSTS` in `infra/.env` and re-run `gen-certs.sh`. Then give the firmware `infra/nats/certs/ca.pem` (public) and its `NATS_PASS_ESP32_0x` password.

### 4. Hedera topic (one time, trust layer)

Set `HEDERA_OPERATOR_ID` and `HEDERA_OPERATOR_KEY` in `infra/.env`, then run:

```sh
python gateway/scripts/create_topic.py   # prints the topic id → set HEDERA_TOPIC_ID in infra/.env
```

The team's existing testnet topic is `0.0.11444106` (see `docs/hedera.md`). Only its operator key can submit to it. [TODO: Verify whether each developer should create their own topic or share the team operator account.]

### 5. Device keys (trust layer)

```sh
python security/keytool.py list   # shows each kid and whether its private key is present locally
```

`security/devices.json` already holds the public keys for `esp32-01` and `esp32-02`. Their private keys (`security/keys/<kid>.key`) are gitignored and are not in the repo. The fake device and the live tests need them. [TODO: Verify how developers obtain the dev keys. `keytool.py gen <kid> --rotate` creates a new key but also rewrites the committed `devices.json`.]

### 6. Environment variables

All trust-layer settings are read from `infra/.env`; copy it from `infra/.env.example` or let `gen_auth.py` create it. **Real environment variables override the file.** Never commit `infra/.env`.

| Variable | Example | Description |
|---|---|---|
| `NATS_URL` | `tls://localhost:4222` | NATS endpoint for the gateway (compose overrides it to `tls://nats:4222`) |
| `NATS_CA` | `infra/nats/certs/ca.pem` | Dev CA used to verify the NATS/MQTT server certificate |
| `NATS_HOSTS` | `localhost,nats,127.0.0.1` | Hostnames/IPs written into the server cert SAN by `gen-certs.sh`. Add the laptop LAN IP for ESP32s |
| `NATS_MQTT_HOST` | `localhost` | MQTT host used by `fake_device.py` |
| `NATS_MQTT_PORT` | `8883` | MQTT/TLS port used by `fake_device.py` |
| `NATS_PASS_GATEWAY` | *(generated)* | Password of the `gateway` NATS user |
| `NATS_PASS_CONTROLLER` | *(generated)* | Password of the `controller` NATS user |
| `NATS_PASS_DASHBOARD` | *(generated)* | Password of the read-only `dashboard` user |
| `NATS_PASS_ESP32_01`, `NATS_PASS_ESP32_02` | *(generated)* | MQTT password per device (`NATS_PASS_<KID>`, dashes become underscores) |
| `HEDERA_NETWORK` | `testnet` | Hedera network |
| `HEDERA_OPERATOR_ID` | `0.0.1234567` | Account that pays for anchoring |
| `HEDERA_OPERATOR_KEY` | `<hex, with or without 0x>` | **ECDSA secp256k1** private key. It is always parsed as ECDSA, never as Ed25519 |
| `HEDERA_TOPIC_ID` | `0.0.11444106` | Proof topic. `verify.py` also trusts this value |
| `HEDERA_MIRROR_URL` | `https://testnet.mirrornode.hedera.com` | Mirror node used by `verify.py` |
| `NEO4J_URI` | `bolt://localhost:7687` | Neo4j endpoint (compose overrides it to `bolt://neo4j:7687`) |
| `NEO4J_USER` | `neo4j` | Neo4j user |
| `NEO4J_PASSWORD` | *(generated)* | Neo4j password. Compose refuses to start Neo4j without it |
| `ARGONAUTS_DEV` | `0` | `1` = 1-minute periods instead of 15 |
| `SITE_JSON` | `contract/site.example.json` | Site file the gateway validates, anchors and enforces |
| `GATEWAY_DB` | `gateway/data/argonauts.db` | Gateway SQLite file |

Optional overrides that the code reads but that are not in `.env.example`:

| Variable | Default | Description |
|---|---|---|
| `DEVICES_JSON` | `security/devices.json` | Public key registry. Set it in `infra/.env`: it is not picked up from the shell environment |
| `NATS_USER_GATEWAY` | `gateway` | NATS username of the gateway |
| `GATEWAY_HEARTBEAT_TIMEOUT_S` | `15` | Seconds without a heartbeat before a machine is marked offline |
| `GATEWAY_MAX_SKEW_S` | `300` | Maximum allowed \|ts − now\| |
| `GATEWAY_CLOSE_GRACE_S` | `10` | Wait after a period ends before it is closed |
| `GATEWAY_PERIOD_S` | — | Forces the period length in seconds (used by tests) |
| `ARGONAUTS_ENV_FILE` | `infra/.env` | Path of the env file (the Docker image sets `/nonexistent` so that only container env is used) |
| `CERT_DAYS` | `397` | Server certificate validity for `gen-certs.sh` |

Test-only switches: `ARGO_NATS_SERVER` (path to a `nats-server` binary), `ARGO_HEDERA_LIVE=1`, `ARGO_HOST_SIGN` (path to the built host signer).

The Flask UI takes **no** environment variables. It is hard-coded to `127.0.0.1:5000`, with debug off and a 2 MB request limit.

### 7. Databases

No migrations or seed steps. The gateway creates its SQLite tables (WAL mode) and its Neo4j constraints on first run. The integration UI uses the JSON file `integration_machines_etapes_1_a_7/etape7_interface/data/installation.json` as its store.

---

## Running the Project

### Development: trust layer (`mayssam/trust-layer`)

```sh
# Terminal 1: NATS + Neo4j
cd infra && docker compose up -d && cd ..

# Terminal 2: gateway with 1-minute periods (or ARGONAUTS_DEV=1)
python -m argogw.main --dev            # add -v for debug logs

# Terminal 3: simulated ESP32s
python security/tools/fake_device.py --kid esp32-01 --interval 1
python security/tools/fake_device.py --kid esp32-02 --interval 1 --count 30
python security/tools/fake_device.py --kid esp32-01 --attack replay     # gateway must reject
python security/tools/fake_device.py --kid esp32-01 --no-heartbeat      # machines go offline after 15 s
```

Config check (the semantic-rejection demo):

```sh
python -m argogw.config_check contract/site.example.json            # VALID → hash queued/anchored
python -m argogw.config_check contract/site.invalid.example.json    # INVALID → nothing anchored (exit 1)
python -m argogw.config_check --no-anchor contract/site.example.json
```

Audit:

```sh
python security/verify.py                                   # every anchored batch vs. the mirror node
python security/verify.py --machine heater_1 --from 2026-11-13T10:00 --to 2026-11-13T12:00
python security/verify.py --tamper-demo --machine heater_1  # tampers a COPY of the DB → TAMPERED
```

### Development: machine-integration toolkit (`ons`)

Web UI:

```sh
cd integration_machines_etapes_1_a_7/etape7_interface
python app.py                     # → http://127.0.0.1:5000  (Ctrl+C to stop)
```

To reset the demo data, stop Flask and copy `etape6_integration/installation_existante_etape6.json` over `etape7_interface/data/installation.json`. Make a backup first.

CLI (run from `integration_machines_etapes_1_a_7/`; exit code 0 = accepted, 1 = refused, 2 = usage error):

```sh
python etape4_validation/validate_asset.py etape4_validation/exemple_configuration_pompe_etape4.json
python etape5_compatibilite/validate_plant.py etape5_compatibilite/exemple_plant_compatibilite_etape5.json
python etape6_integration/integrate_asset.py etape6_integration/installation_existante_etape6.json \
       etape6_integration/nouvelle_pompe_etape6.json etape6_integration/installation_acceptee.json
```

### Local service endpoints

| Port | Service | Exposure |
|---|---|---|
| 4222 | NATS over TLS | all interfaces |
| 8883 | MQTT over TLS (ESP32s) | all interfaces |
| 8443 | NATS WebSocket over TLS (browser dashboard) | all interfaces |
| 8222 | NATS monitoring | `127.0.0.1` only |
| 7474 / 7687 | Neo4j browser / Bolt | `127.0.0.1` only |
| 5000 | Flask integration UI | `127.0.0.1` only |

### Production

```sh
cd infra
docker compose --profile gateway up -d     # NATS + Neo4j + gateway container (15-minute periods unless ARGONAUTS_DEV=1)
```

The gateway container reads `infra/.env`. It mounts `contract/` and `security/devices.json` read-only, so a site or key change only needs a restart, not a rebuild.

The Flask UI only runs on Flask's built-in server. [TODO: Verify whether the integration UI needs a production deployment (WSGI server, host/port configuration).]

### Testing

Trust layer (`mayssam/trust-layer`):

```sh
# Hedera and Neo4j mocked
pytest security/tests
pytest gateway/tests
pytest infra/tests/test_gen_auth.py

# Live tests (need a nats-server ≥ 2.14.3 binary and the dev device keys)
ARGO_NATS_SERVER=/path/to/nats-server pytest infra/tests/test_nats_integration.py
ARGO_NATS_SERVER=/path/to/nats-server pytest gateway/tests/test_live_e2e.py
ARGO_NATS_SERVER=/path/to/nats-server ARGO_HEDERA_LIVE=1 pytest -s gateway/tests/test_live_hedera.py   # + HEDERA_* in infra/.env

# ESP32 signing component compiled on the host and checked by the Python verifier
sh security/esp32/host_test/build.sh
ARGO_HOST_SIGN=$PWD/security/esp32/host_test/host_sign pytest security/tests/test_esp32_host.py
```

Live tests skip themselves when their environment variables or keys are missing. The ESP32 component has been tested on the host only; it has not been built with `idf.py build` yet (see `security/esp32/README.md`).

Machine-integration toolkit (`ons`):

```sh
cd integration_machines_etapes_1_a_7
python -m unittest discover -s tests -v
```

---

## API Reference / Usage

### Flask integration UI (`etape7_interface/app.py`, branch `ons`)

| Method | Route | Description |
|---|---|---|
| `GET` | `/` | HTML page: current assets and the family selector |
| `GET` | `/api/assets` | JSON array of assets in `data/installation.json` |
| `GET` | `/api/templates/<family_id>` | `{family_id, required_family_fields, configuration}` with `last_updated` set to now (UTC). Returns `404` for an unknown family |
| `POST` | `/api/validate` | Validates a candidate machine. Returns `{"valid": bool, "errors": [...]}` |
| `POST` | `/api/integrate` | Validates, then appends the machine and its connections to `data/installation.json`. Returns `{"success", "message", "asset_id", "asset_count", "connection_count"}`, or `400` with `errors` |

`<family_id>` is one of `boiler`, `cogeneration_unit`, `absorption_chiller`, `electric_chiller`, `heat_exchanger`, `pump`, `thermal_storage_tank`, `cooling_tower`.

The request body for `/api/validate` and `/api/integrate` is either the asset object itself, or:

```json
{
  "asset": { "asset_id": "…", "asset_type": "pump", "site_id": "SITE-001", "…": "…" },
  "connections": [
    { "connection_id": "…", "from_asset_id": "…", "to_asset_id": "…", "carrier": "hot_water",
      "source_temperature_c": 90, "target_min_temperature_c": 75,
      "available_capacity_kw": 120, "required_capacity_kw": 100 }
  ]
}
```

Checks performed:
- Step 4 schema and step 5 physical rules.
- The `asset_id` must be unique and the `site_id` must match the plant's site.
- All connections (existing and new) are re-validated.

```sh
curl -X POST http://127.0.0.1:5000/api/validate -H "Content-Type: application/json" \
     -d @integration_machines_etapes_1_a_7/etape6_integration/nouvelle_pompe_etape6.json
# → valid: false with the shipped demo data, because PUMP-001 already exists in data/installation.json
```

### Messaging subjects (NATS, site `site1`, branch `mayssam/trust-layer`)

Full formats are in `contract/README.md`.

| Subject | Producer | Payload |
|---|---|---|
| `argonauts.site1.<machine>.telemetry` | ESP32 (MQTT, QoS 1) | Signed envelope, every 5 s |
| `argonauts.site1.<machine>.heartbeat` | ESP32 | Signed envelope with `values: {}`, every 5 s |
| `argonauts.site1.<machine>.setpoint` | controller | Owned by the control team |
| `argonauts.site1.<machine>.record` | gateway | `{record, leaf, batch, index}`, one per machine per closed period |
| `argonauts.site1.<machine>.status` | gateway | `{machine, online, last_seen, ts}` |
| `argonauts.site1.proof.status` | gateway | Batch state `pending` → `anchored` (or `retrying`) + Hedera tx + Neo4j state |
| `argonauts.site1.security.reject` | gateway | `{kid, subject, reason, ts}` |

Machines in `contract/site.example.json`: `heater_1`, `tank_hot_1` and `pump_1` (signed by `esp32-01`); `chiller_1` and `tank_cold_1` (signed by `esp32-02`).

### CLI reference (branch `mayssam/trust-layer`)

| Command | Purpose |
|---|---|
| `python -m argogw.main [--dev] [-v]` | Run the gateway (also installed as `argonauts-gateway`) |
| `python -m argogw.config_check [site] [--no-anchor]` | Validate, hash and anchor a site file |
| `python gateway/scripts/create_topic.py` | Create the Hedera proof topic |
| `python security/keytool.py gen <kid> [--rotate] \| list \| nvs <kid> \| revoke <kid>` | Device key management |
| `python security/tools/fake_device.py --kid <kid> [--machines a,b] [--interval s] [--count n] [--no-heartbeat] [--attack badsig\|replay\|wrongkey\|foreign]` | Simulated ESP32 |
| `python security/verify.py [--machine m] [--from t] [--to t] [--db] [--site] [--devices] [--topic] [--mirror] [--tamper-demo]` | Audit. Exit codes: `0` UNTOUCHED, `2` TAMPERED, `3` nothing anchored yet, `4` Hedera unreachable |
| `python infra/gen_auth.py [--site] [--env] [--out]` | Generate NATS users/ACLs and passwords |
| `sh infra/gen-certs.sh` | Generate the dev CA and server certificate |

ESP32 firmware integration and provisioning are covered in `security/esp32/README.md`.
