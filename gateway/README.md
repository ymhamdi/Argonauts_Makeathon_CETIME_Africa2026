# gateway/ — trust gateway (Python)

Subscribes to every device's telemetry and heartbeats on NATS. For each message it
verifies, stores, aggregates and anchors:

```
 envelope ─► subject ok (known site, machine of that site)? ─► Ed25519 sig ok? ─► kid == body.device?
          ─► kid owns machine (site.json)? ─► body.source == site source? ─► |ts−now| ≤ 5 min?
          ─► period still open? ─► seq not replayed (64-wide window)? ─► SQLite
                                   ─► telemetry: argonauts.<site>.<machine>.verified (docs/aas-feed.md)
                                   any "no" ─► dropped + argonauts.<site>.security.reject
 every period (15 min, 1 min with --dev), per MEASURED site ─► one record per machine ─► Merkle tree
          ─► root ─► outbox ─► Hedera topic (fingerprint only) + Neo4j (records + proof chain)
          ─► argonauts.<site>.<machine>.record, argonauts.<site>.proof.status
 15 s without a verified heartbeat ─► argonauts.<site>.<machine>.status {"online": false}
```

Twin (site3, `source: simulated`) readings are verified and stored but never enter a
record or batch.

## Run

```sh
pip install -e security -e gateway              # from the repo root, in the venv
python -m argogw.main --dev                     # 1-minute periods; or ARGONAUTS_DEV=1
python security/tools/fake_device.py --kid esp32-01 --interval 1   # in another terminal
```

### Dev mode without hardware: the 3 simulated nodes

```sh
python -m argogw.main --dev --sim               # gateway + site1, site2, site3 (twin) every 5 s, built-in plan
ARGONAUTS_DEV=1 python security/tools/sim_nodes.py --twin-offset 4    # twin drifts -> twin_divergence alert
ARGONAUTS_DEV=1 python security/tools/sim_nodes.py --setpoints nats   # setpoints from the keeper (below)
ARGONAUTS_DEV=1 python security/tools/demo_overclaim.py --overclaim 30 # honest settlement, then site1
                                                # over-claims pipe_12 -> MISMATCH flag + alert
```

The simulator refuses to run unless `ARGONAUTS_DEV=1`: dev keys stand in for the
boards and sign `measured` for site1/site2. Its physics (energy-balanced rig, STM32
modes) is described in `docs/models.md`.

### Setpoint keeper

```sh
python -m argogw.keeper                         # NATS user controller: setpoint_request -> setpoint every 10 s
python scripts/demo_planner.py                  # stand-in planner (NATS user planner) until the MPC runs
```

The planner only asks (`argonauts.<site>.<machine>.setpoint_request`); the keeper
validates against `site.json`, republishes every 10 s, mirrors to the twin and stops
15 min after the last request (the board then goes to `local_fallback` on purpose).
Formats: `docs/dashboard-api.md` §10.

All settings come from `infra/.env` (see `infra/.env.example`). If Hedera or Neo4j isn't
configured or is down, the gateway keeps ingesting and the work waits in the outbox,
retried with exponential backoff (5 s up to 5 min).

### One-time Hedera topic

```sh
python gateway/scripts/create_topic.py   # needs HEDERA_OPERATOR_ID + HEDERA_OPERATOR_KEY (ECDSA)
```

The key is parsed with the SDK's **ECDSA** parser (`PrivateKey.from_string_ecdsa`, or
DER that must turn out to be ECDSA). The generic `PrivateKey.from_string` silently
reads a raw 32-byte ECDSA key as Ed25519, so it's never used
(`tests/test_anchor.py` proves it). The topic's submit key is the operator key, so
nobody else can post roots to it.

### Config check (live demo)

```sh
python -m argogw.config_check contract/site.example.json          # VALID -> hash anchored, Config node
python -m argogw.config_check contract/site.invalid.example.json  # INVALID: chiller_1 needs >= 75 degC ...
```

The gateway also validates, hashes and anchors its own `SITE_JSON` at startup, and
refuses to start if it's invalid.

## Storage

| Where | What |
|---|---|
| SQLite `gateway/data/argonauts.db` | raw 5 s readings **with exact signed body + sig**, anti-replay state, records, batches, configs, outbox |
| Neo4j | `Site`, `Machine` (+`FEEDS`), `Record`, `Batch` (+`PREV` chain), `HederaReceipt`, `Config` — all `MERGE` |
| Hedera topic | `{"type":"batch", root, prev, start, end, n}` and `{"type":"config", sha256}` only |

Message formats: `contract/README.md`.

## Tests

```sh
pytest gateway/tests                     # mocked Hedera + Neo4j
ARGO_NATS_SERVER=/path/to/nats-server pytest gateway/tests/test_live_e2e.py   # real NATS/MQTT/TLS
ARGO_NATS_SERVER=... ARGO_HEDERA_LIVE=1 pytest -s gateway/tests/test_live_hedera.py   # + real Hedera testnet + mirror-node verify
```
