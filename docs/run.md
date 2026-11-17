# Running the stack on the demo laptop (Windows)

Everything runs locally: NATS (TLS) and Neo4j in Docker, the gateway, the setpoint
keeper, the stand-in planner and the simulated nodes as Windows processes, Hedera
testnet over the internet. One command per step: [`docs/demo-checklist.md`](demo-checklist.md).

```
 ESP32s / sim_nodes ──MQTT/TLS 8883──► NATS ──TLS 4222──► gateway ──► SQLite (gateway/data/argonauts.db)
        ▲                                │                   ├──outbox──► Neo4j (local, or AuraDB)
        │ setpoint (every 10 s)          │                   └──outbox──► Hedera testnet topic 0.0.11444106
        └──────────── keeper ◄─setpoint_request── planner (demo_planner.py / Haffouz's MPC)
 dashboard :8080 ◄──dashboard user─────┘
```

## 1. Once per laptop

| What | How |
|---|---|
| Python venv | `py -3.12 -m venv .venv` then `.venv\Scripts\pip install -e security -e gateway` (+ `pytest`) |
| Docker | Docker Engine inside **WSL Ubuntu** (installed here: `wsl -e docker version`). Docker Desktop works too: same compose file, call `docker compose` instead of `wsl docker compose` |
| NATS users | `python infra/gen_auth.py`: users from `site.json` (+ `controller` = keeper, `planner`), passwords into `infra/.env`, bcrypt hashes into `infra/nats/auth.conf`. After a change: restart NATS (`wsl --cd <repo>/infra -e docker compose restart nats`, or `demo.py stop --stack` + `start`) |
| TLS | `sh infra/gen-certs.sh`: dev CA + server cert for `NATS_HOSTS` (at the venue: `python scripts/venue_wifi.py`, §5) |
| Secrets | `infra/.env` only (gitignored): Hedera operator + topic, Neo4j password, NATS passwords. Never printed by any script |
| Native NATS (for real ESP32s, §4) | `nats-server.exe` 2.14.3 in `%LOCALAPPDATA%\argonauts\nats\` |

## 2. Start / stop

```powershell
python scripts\demo.py start                # NATS + Neo4j containers (healthy), gateway in dev mode (1-min periods),
                                            #   setpoint keeper + stand-in planner (demo plan every 5 min)
python scripts\demo.py start --native-nats  # same, NATS as a Windows process (real ESP32s on the WiFi, §4)
python scripts\demo.py start --no-planner   # Haffouz's planner sends the setpoint requests instead
python scripts\demo.py start --planner edge_ai  # Mhamdi's MPC (branch mhamdi/edge-ai) instead of the stand-in:
                                            #   found here once merged, in a git worktree, or at EDGE_AI_DIR
python scripts\demo.py sim                  # 3 simulated nodes, one process, one rig (or --nodes site3: only the twin)
python scripts\demo.py status --links       # processes, containers, STM32 modes, keeper setpoints, batches, outbox, Neo4j
python scripts\demo.py stop                 # sim + planner + keeper + gateway + dashboard;  stop --stack: also the containers
```

**Dashboard** (one command; `start` already runs it and prints the URL):

```powershell
python scripts\demo.py dashboard            # start (or check) the web dashboard -> http://localhost:8080 (F11: full screen)
                                             # light theme by default; header switch or ?theme=dark
python scripts\demo.py dashboard stop       # stop it;  start --no-dashboard: start the stack without it
python dashboard\serve.py --host 0.0.0.0    # by hand, reachable from another device on the LAN (firewall: TCP 8080)
```

It reads NATS as the read-only `dashboard` user (password from `infra/.env`, never sent to the
browser), falls back to the gateway SQLite when NATS is silent, and checks every anchored batch
against Hedera with `security/verify.py`. Screens and rules: [`dashboard/README.md`](../dashboard/README.md).

`demo.py` re-runs itself with `.venv\Scripts\python.exe`, starts background processes
detached (logs and pids in `gateway\data\demo\`), and prints one PASS/FAIL line per check.

By hand, the same stack:

```powershell
wsl --cd /mnt/c/Users/USER/smart-provable-trigeneration_IASCHALLENGE_TSYP14/infra -e docker compose up -d --wait
wsl -e docker compose -f /mnt/c/.../infra/docker-compose.yml ps
.venv\Scripts\python -m argogw.main --dev
```

| Container | Ports (on Windows) | Healthcheck |
|---|---|---|
| `nats` 2.14.3 | 4222 NATS/TLS, 8883 MQTT/TLS, 8443 WebSocket/TLS, 127.0.0.1:8222 monitoring | `/healthz?js-enabled-only=true` |
| `neo4j` 5.26 community | 127.0.0.1:7474 browser, 127.0.0.1:7687 bolt | `cypher-shell 'RETURN 1'` over bolt |
| `gateway` (profile `gateway`, optional) | – | starts only when both are healthy |

**WSL keep-alive:** WSL stops the Ubuntu distro (and dockerd, and the containers) a few
seconds after the last `wsl.exe` exits. `demo.py start` keeps one hidden
`wsl -e sleep infinity` running (`gateway\data\demo\wsl-keepalive.pid`). If you start
compose by hand, keep a WSL terminal open.

Never run `docker compose config` without `--quiet`: it prints the secrets from `infra/.env`.

### Plug in a real planner / real boards

* **Planner:** `demo.py start --planner standin|edge_ai|none`; `edge_ai` = Mhamdi's MPC (`edge_ai/`, Stage 3 forecaster from `edge_ai/settings/planner.json` `"forecaster"`, or `--forecaster persistence|gru`); `none` = your own process publishes `setpoint_request` as NATS user `planner` (`docs/models.md` §1).
* **Real boards:** `demo.py start --native-nats --real site1,site2` (saved for `sim`), then `demo.py sim`: only site3 (the twin) is simulated. `sim` refuses to simulate a site whose kid already sends (two signers with one kid = replays).
* **Mixed:** `--real site1` simulates site2 and site3 next to the real node 1; the sim's rig then has no real counterpart for site1 (pipe energies will not balance across real/sim ends).
* **Check:** `demo.py status` (machines online, STM32 modes, keeper setpoints, the planner's last plan), `demo.py opcua` (what Ons's OPC UA server shows).
* **Back to simulation:** `demo.py start --real ""` (clears the saved list), then `demo.py sim`.

## 3. Neo4j: local or AuraDB

```powershell
python gateway\scripts\neo4j_check.py      # constraints + indexes, then PASS/FAIL per relationship + one full chain
```

Graph: `Deployment → Site → Machine (FEEDS, PIPE, TWIN_OF)`, `Device -SIGNS_FOR→ Machine`,
`Machine -HAS_RECORD→ Record ←CONTAINS- Batch -ANCHORED_IN→ HederaReceipt`, `Batch -PREV→ Batch`,
`meter -SENT→ Settlement -RECEIVED_BY→ meter`, `Settlement/Config -ANCHORED_IN→ HederaReceipt`.
Browser: <http://localhost:7474> (user `neo4j`, password `NEO4J_PASSWORD` from `infra/.env`), e.g.
`MATCH p=(:Site)-[:HAS_MACHINE]->(:Machine)-[:HAS_RECORD]->(:Record)<-[:CONTAINS]-(:Batch)-[:ANCHORED_IN]->(:HederaReceipt) RETURN p LIMIT 25`.

**AuraDB:** change only `infra/.env`, no code:
```
NEO4J_URI=neo4j+s://<instance-id>.databases.neo4j.io
NEO4J_USER=neo4j            # or the user Aura gave you
NEO4J_PASSWORD=<from the Aura credentials file>
```
then `python gateway\scripts\neo4j_check.py` and restart the gateway. The driver takes TLS and
routing from the `neo4j+s` scheme. Aura needs internet: when it is down, writes wait in the
outbox exactly like for a stopped local Neo4j (§6).

## 4. Real ESP32s on the WiFi

The boards connect to `mqtts://<laptop LAN IP>:8883`. Three things must be true:

1. **NATS reachable from the LAN.** Docker in WSL uses NAT: its ports reach Windows
   `localhost` only, **not** the WiFi. Either run NATS natively
   (`python scripts\demo.py start --native-nats`: Neo4j stays in Docker) or switch WSL to
   mirrored networking (`%UserProfile%\.wslconfig`: `[wsl2]` / `networkingMode=mirrored`,
   then `wsl --shutdown`, which also stops every other container) and allow the port in
   the Hyper-V firewall.
2. **Windows firewall.** At a venue the WiFi is usually a *Public* network: inbound 8883 is
   blocked. Admin PowerShell, once:
   `New-NetFirewallRule -DisplayName "ARGONAUTS MQTT 8883" -Direction Inbound -Protocol TCP -LocalPort 8883 -Action Allow -Profile Any`
3. **The server certificate contains the IP** (the ESP32 checks it): `python scripts\venue_wifi.py` (§5).

Bring-up: `python scripts\watch_devices.py` shows per board the last message, signature
OK/FAIL, seq, gaps, replays and clock skew (SNTP). It reads the raw packets as the
read-only `devwatch` user (with the gateway, the only reader of raw `*.telemetry`;
everyone else gets `*.verified`). Don't run `demo.py sim` for site1/site2
while their real boards are on (same keys and seq counters): use `sim --nodes site3` for
the twin only.

## 5. New WiFi at the venue

```powershell
python scripts\venue_wifi.py            # detect IP -> NATS_HOSTS -> new server cert (same CA) -> restart NATS -> TLS check
```
It prints what to change on each ESP32 (WiFi + broker URI; the CA, MQTT password, key and
seq stay) and the venue checks: firewall profile, Docker NAT, SNTP without internet (make
the laptop the NTP server), client isolation (fallback: phone hotspot / travel router).

## 6. When something is down

| Down | What keeps working | What waits | Tested by |
|---|---|---|---|
| Neo4j (local or Aura) | ingest, records, Hedera anchors, settlements, NATS, dashboard | graph writes, in the SQLite outbox; uploaded when it is back (idempotent `MERGE`) | `python scripts\resilience.py neo4j` |
| Hedera only | everything else, incl. Neo4j (batches `state: retrying`) | roots, settlements, config/key entries; anchored later, **with their original period** (start/end are in the message) | `python scripts\resilience.py hedera` |
| Internet entirely | NATS, ESP32s, gateway, records, local Neo4j, dashboard | Hedera (and AuraDB if used) | `python scripts\resilience.py internet` |
| Gateway | ESP32s keep signing; nothing is ingested meanwhile | restart: anti-replay state and outbox are in SQLite | – |
| Setpoint keeper | everything except setpoints: 60 s later every board is in `local_fallback` (its fixed schedule) | `demo.py start` restarts it; the planner's next request (≤ 5 min) restores `remote` | `gateway/tests/test_keeper.py` |
| Planner | the keeper keeps the last plan alive **15 min**, then stops: boards in `local_fallback` 60 s later, on purpose | the next `setpoint_request` | `test_keeper.py` (stale stop) |
| A board's network | its STM32 runs the rig; `local_fallback` 60 s after the last keep-alive | back online: `remote` on the next keep-alive (≤ 10 s), seq continuous | `python scripts\demo.py netcut` |

Last real runs on this laptop (15 Nov, 3 simulated nodes, Hedera testnet, local Neo4j):

| Scenario | Result |
|---|---|
| `neo4j` | container killed for 92 s: 4 batches closed (2 already anchored), 12 graph writes held; drained 9 s after restart; all 18 batches, 90 records, 18 settlements in Neo4j |
| `hedera` | 4 roots `retrying` for ~90 s, records + Neo4j + NATS unaffected; after restart all 4 anchored, mirror node shows each with its original `start` (anchored 24–81 s after the period ended) |
| `internet` | container with no DNS/route outside: 4 roots queued, 20 records + 74 status messages + Neo4j writes meanwhile; connected at runtime: drained without a restart, original periods on the mirror node |

The outbox runs one thread per backend (a hung Hedera call never delays Neo4j), probes a
dead backend once per backoff (5 s doubling, max 30 s in dev mode, 300 s otherwise:
`GATEWAY_RETRY_MAX_S`) and, once it answers, sends everything it owes oldest first.

## 7. Troubleshooting

| Symptom | Check |
|---|---|
| `start`: docker FAIL | `wsl -e docker info`; `wsl --status`; is Ubuntu the default distro? |
| STM32s stay `boot_safe` | no setpoint reaches them: `demo.py status` (keeper / planner up? setpoints listed?), `gateway\data\demo\keeper.log` (REJECT lines) |
| planner: `Authorization Violation` | `NATS_PASS_PLANNER` new in `infra/.env` but NATS still has the old `auth.conf`: restart NATS |
| containers `Up 1 second` again and again | no WSL keep-alive: `demo.py start` (or keep a WSL terminal open) |
| `MQTT over TLS` FAIL | `infra/nats/certs/*` exist? `NATS_HOSTS` contains the host you use? `python scripts\venue_wifi.py` |
| Neo4j FAIL right after start | it needs ~20 s; `start` retries for 60 s; `wsl -e docker logs argonauts-neo4j-1` |
| batches stay `retrying` | `demo.py status` shows the outbox error; internet? `HEDERA_*` in `infra/.env`? |
| one `replay` reject after a NATS restart | MQTT QoS 1 redelivery of an un-acked packet: harmless, the original was stored |
| `clock_skew` rejects from a board | its SNTP: `watch_devices.py` shows the skew |
| logs | `gateway\data\demo\gateway.log`, `keeper.log` (every setpoint change), `planner.log`, `sim.log`, `dashboard.log`, `wsl -e docker logs argonauts-nats-1` |
| dashboard blank / "injoignable" | `demo.py dashboard` (restarts it); `gateway\data\demo\dashboard.log`; header says "NATS non connecté": NATS down or `NATS_PASS_DASHBOARD` missing in `infra/.env` |
