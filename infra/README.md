# infra/ — NATS (+MQTT, JetStream), Neo4j, TLS, users

```
ESP32 --MQTT/TLS :8883--> NATS server (MQTT on, JetStream on) <--NATS/TLS :4222-- gateway, keeper (controller),
                                                                                   planner, dashboard
                                                             <--WebSocket/TLS :8443-- browser dashboard
gateway --bolt--> Neo4j (127.0.0.1:7687)      gateway --gRPC/TLS--> Hedera testnet
```

## First-time setup (laptop)

```sh
python -m venv .venv && . .venv/Scripts/activate        # Linux/macOS: .venv/bin/activate
pip install -e security[tools] -e gateway bcrypt
sh infra/gen-certs.sh             # dev CA + server cert -> infra/nats/certs/ (gitignored)
python infra/gen_auth.py          # infra/.env (random passwords) + infra/nats/auth.conf (bcrypt)
# edit infra/.env: HEDERA_OPERATOR_ID / HEDERA_OPERATOR_KEY (ECDSA), then:
python gateway/scripts/create_topic.py   # prints the topic id -> HEDERA_TOPIC_ID in .env
cd infra && docker compose up -d
```

Before the ESP32s can connect, set `NATS_HOSTS` in `.env` to include the laptop's LAN IP,
re-run `gen-certs.sh` (the CA is kept), and give the firmware `infra/nats/certs/ca.pem`
(public) and its MQTT password `NATS_PASS_ESP32_0x`.

Re-run `gen_auth.py` whenever `site.json` changes which machines a device owns. It
refuses to generate permissions from an invalid site file.

## Users and permissions (generated from `site.json`)

| User | Connection | Publish | Subscribe |
|---|---|---|---|
| `esp32-01` | MQTT only | `argonauts.site1.{heater_1,tank_hot_1,pump_1,meter_out_1}.{telemetry,heartbeat}` | `argonauts.site1.{…same machines…}.setpoint` |
| `esp32-02` | MQTT only | `argonauts.site2.{chiller_1,tank_cold_1,pump_2,meter_in_2}.{telemetry,heartbeat}` | `argonauts.site2.{…}.setpoint` |
| `esp32-03` (twin) | MQTT only | `argonauts.site3.{twin_*,meter_in_3}.{telemetry,heartbeat}` | `argonauts.site3.{…}.setpoint` |
| `gateway` | NATS | per site: `*.verified` (only the gateway), `*.record`, `*.status`, `proof.status`, `security.reject`, `alert`, `settlement` (site1/2) / `settlement_sim` (site3) | per site: `*.telemetry`, `*.heartbeat` |
| `controller` (setpoint keeper) | NATS | per site: `*.setpoint` (+ replies) | per site: `*.setpoint_request` |
| `aas` (Ons's AAS / OPC UA adapter) | NATS | **nothing** | per site: `*.verified`, `*.record`, `proof.status`, settlements |
| `planner` (Haffouz's MPC) | NATS | only `setpoint_request` of the 4 real actuators | per site: verified, heartbeat, record, status, setpoint, proof, settlements, alert; `_INBOX.>` |
| `dashboard` | NATS, WebSocket | **deny `>`** | `argonauts.>`, **deny** `argonauts.*.*.telemetry` (raw packets: it reads `*.verified`) |
| `devwatch` (watch_devices.py, demo checks) | NATS | **deny `>`** | per site: raw `*.telemetry`, `*.heartbeat`, `*.verified`, `*.status`, `security.reject` |

Raw `*.telemetry` is read only by the gateway and `devwatch`; everyone else reads
`*.verified`, which only the gateway can publish.

Every device list is explicit (no wildcards): a device can only publish its own
machines of its own site, so the twin board cannot publish as a real node.

Passwords live only in `infra/.env`; `auth.conf` holds bcrypt hashes only.
Both files and every `*.key` are gitignored (`infra/.gitignore`).

## Files

| File | Committed | What |
|---|---|---|
| `nats/nats.conf` | yes | listeners (TLS everywhere), JetStream, MQTT, WebSocket |
| `nats/auth.conf` | **no** | generated users/permissions |
| `nats/certs/` | **no** | dev CA + server key/cert |
| `gen-certs.sh` | yes | dev PKI (ECDSA P-256; `NATS_HOSTS` → SAN) |
| `gen_auth.py` | yes | users/permissions from `site.json`, passwords into `.env` |
| `.env.example` | yes | every setting, no values |
| `.env` | **no** | secrets |
| `docker-compose.yml` | yes | nats 2.14.3, neo4j 5.26, gateway (profile `gateway`) |

## Tests

* `pytest infra/tests/test_gen_auth.py`: permissions are least-privilege, no plaintext
  password ends up in `auth.conf` or on stdout.
* `ARGO_NATS_SERVER=/path/to/nats-server pytest infra/tests/test_nats_integration.py`
  starts the real server with this config and checks: MQTT→NATS mapping over TLS, a
  device can't publish for another device's machine, devices can't use the NATS port,
  wrong password refused, dashboard can't publish, controller setpoint reaches the
  device, the planner cannot publish a setpoint and its request goes through the
  keeper to the board. (Run against nats-server v2.14.3: 7 passed, 16 Nov.)

Requires nats-server ≥ 2.14.3 (or 2.12.12): earlier versions have an MQTT subscribe
ACL bypass (CVE-2026-58214).
