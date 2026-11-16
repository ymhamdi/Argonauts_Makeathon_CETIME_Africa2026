# Rig logger: Makeathon runbook

The bus is **NATS** (contract v3). The boards publish over MQTT; the stack bridges that to
NATS subjects `argonauts.<site>.<machine>.<kind>`.

## Before you start

1. Join the hotspot that the NATS server is on. Its address only works on that network.
2. Get `ca.pem` (the stack's CA, `infra/nats/certs/ca.pem`) and put it somewhere outside git.
3. Install the client: `uv pip install --python .venv/bin/python -e '.[logger,plots]'`
4. Put the passwords in environment variables. Never put them on the command line or in a file in git:

```bash
read -s NATS_PASS_PLANNER && export NATS_PASS_PLANNER        # planner user: verified feed
read -s NATS_PASS_DEVWATCH && export NATS_PASS_DEVWATCH      # optional: raw telemetry
```

## Log

```bash
cd edge_ai
.venv/bin/python tools/rig_logger.py --url tls://172.20.10.5:4222 --ca /path/to/ca.pem \
    --raw-user devwatch --out logs
```

- Every 10 s it prints a status line: message count and counts per stream (`verified`,
  `raw`, `heartbeat`, ...). Within a few seconds you should see `verified` climbing. If not,
  check the network, the password and the CA.
- Ctrl-C stops it cleanly. Data goes to disk every 2 s, so a crash loses at most 2 s.
- Without `--raw-user`, only the verified feed is logged: the `planner` user is not
  allowed to read raw `*.telemetry` (`infra/gen_auth.py`). Only `devwatch` is, so ask
  Mayssam for its password if you want the raw backup (recommended: it is what saves the
  data if the trust layer fails).
- TLS error `hostname mismatch`: the server certificate does not list the IP. Pass
  `--tls-hostname <name the certificate lists>`.
- Disk: about 12 MB per hour with raw + verified (6 h dry run: 70 MB).

Output: `logs/<YYYYmmdd-HHMMSS>/`:

| File | What |
|---|---|
| `messages.csv` | every message exactly as received (lossless), with `verified` 1/0 |
| `values.csv` | one row per variable: canonical `machine` + `variable`, contract `unit`, `verified` 1/0, `in_contract` 0/1 (INA226 / ADXL345 / TEG and other extras are kept with 0) |
| `session.json` | start/end, subjects, counts, unknown machines/variables, errors. No credentials. |

## Replay offline

```bash
.venv/bin/python tools/replay_log.py logs/<session> [--source prefer_verified|verified|raw] [--layers 3]
```

This runs the session through `ThreeStageState` and writes `replay.png` (state vs
measurement, θ convergence, d_cold, flow source) and `replay_summary.json`.
`prefer_verified` uses the gateway-checked rows and falls back to the raw rows where
the verified feed is missing.

## Dry run (no network)

```bash
.venv/bin/python tools/dry_run.py --hours 6 --out results/C3_dry_run
```

This runs a fake publisher, the real logger and the replay end to end. It is also run by
`tests/test_rig_logger.py`. A live smoke test runs when `NATS_TEST_URL` and `NATS_TEST_CA` are set.
