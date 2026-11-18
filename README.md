<div align="center">

# Smart & Provable Trigeneration

### Waste heat in. Cold out. Proof attached.

A three-node rig turns waste heat into stored cold. An MPC decides when to heat and when to chill. Every energy figure is signed at the board, settled between two meters and anchored on a public ledger.

**ARGONAUTS · INSAT · IEEE IAS INSAT SBC — MAKEATHON AFRICA 2026 · IEEE TSYP14 IAS Challenge**

[Quick start](#quick-start) · [Try it in 5 minutes](#try-it-in-5-minutes) · [Labelled honestly](#labelled-honestly) · [Documentation](#documentation) · [Credits and AI use](#credits-and-ai-use)

</div>

![The live dashboard, "Vue d'ensemble": site1 (heat) sends 154 W down the pipe, site2 (cold) receives 146 W, the twin site3 follows within 0.55 °C, and every period is anchored on Hedera](assets/readme/hero.jpg)

<div align="center">

**3** nodes (2 measured + 1 twin) · **17** machines · a signed packet every **5 s** · **1,913** Merkle roots on Hedera · **−21 %** electricity vs a fixed plan¹ · **403** tests passing

<sub>¹ 24 h simulated, placeholder tariff (not STEG). Every number on this page has a source in <a href="docs/readme-facts.md">docs/readme-facts.md</a>. Screenshots: the simulated rig, 17–18 Nov 2026 (<a href="#labelled-honestly">what that means</a>).</sub>

</div>

---

## Two factories. One pipe. Who pays for the heat?

<img src="assets/readme/pipe-overclaim.jpg" align="right" width="44%" alt="Tuyau et règlement after the overclaim demo: the pipe_12 settlement is ÉCART, 15.6 % loss against a 10 % tolerance, and the period is flagged">

Factory A throws heat away. Factory B pays for cold. Run a pipe between them, and an absorption chiller turns A's waste heat into B's cold.

### Now imagine the bill.

On our rig, A's meter says **154 W sent**. B's meter says **146 W received**. Who is right?

- **Each meter belongs to one side.** A gains if it over-reports.
- **A spreadsheet can be edited** after the fact.
- **A cloud controller stops** when the network drops, and the tank keeps heating.

**ARGONAUTS signs every reading at the board, settles the pipe every period, anchors the proof on a public ledger, and stays safe without the network.**

<br clear="right">

<sub>Right: site1 over-claims its heat on purpose (`demo.py overclaim`). The settlement catches it: "perte 15,6 % hors tolérance (max 10,0 %)".</sub>

---

## 01 · One source. Heat, cold and power.

The rig is three nodes. `contract/site.example.json` (v4) is the single source of truth for every machine, variable, unit and limit.

| Node | Role | Machines | Board |
|---|---|---|---|
| `site1` · heat | the waste-heat source | heater, 4-layer hot tank, pump, outlet meter, ambient probe, thermoelectric generator | STM32 + ESP32 |
| `site2` · cold | the consumer | Peltier chiller, cold tank, pump, inlet meter, ambient probe | STM32 + ESP32 |
| `site3` · twin | a digital twin of both | the same machines, **simulated** | ESP32-S3 + screen |

- **Heat:** the heater stands in for a factory's waste heat. `pipe_12` carries hot water from site1 to site2.
- **Cold:** the Peltier module **emulates an absorption chiller**. Its cold output is computed as `Q_cold = COP_used × Q_drive` and labelled "émulé (loi COP)".
- **Power:** a thermoelectric generator on the hot tank. Its voltage is logged only, outside every energy balance.

---

## 02 · Prévoir. Planifier. Agir.

<img src="assets/readme/ai-plan.jpg" align="right" width="44%" alt="The IA screen: the edge_ai MPC plan (heater 16 %, pumps 60 %, Peltier 17 %), all four setpoints accepted, solved in 0.61 s, both STM32s in remote, the hot tank under the 55 °C line">

The planner (`edge_ai/`) runs next to the stack. It does not copy the plant model: it imports the stack's own `rig_model.py`.

1. **Prévoir (estimate):** a Kalman filter on the tank layers, and an RLS that learns the heat-loss and Peltier coefficients.
2. **Planifier (plan):** a MILP (HiGHS) in duties, every 300 s over a 3 h horizon. Hard ceiling: hot tank `T_top` ≤ **55 °C** on every predicted step.
3. **Agir (act):** it sends a `setpoint_request`. The keeper checks it and re-sends it to the boards every 10 s.

**Result: 4463 Wh instead of 5645 Wh, −21 %**, with both tanks in band 100 % of the time. Median solve: 0.55 s.

<br clear="right">

<details>
<summary><b>Conditions of that −21 %</b></summary>

- **Simulated:** 24 h of the stack's own simulator (`PlantSim`, imported unmodified), seed 7. The keeper is emulated.
- **Tariff:** a labelled placeholder, not a STEG tariff. A flat tariff gives the same −21 %.
- **Live:** on the running stack (16 Nov) the MPC solved in 3.8 s and the keeper accepted all 4 setpoints. No energy result comes from the live stack yet.
- **Source:** [`edge_ai/results/2026-11-16_v4/summary.md`](edge_ai/results/2026-11-16_v4/summary.md).

</details>

---

## 03 · Every number signed. Every period anchored.

<p align="center"><img src="assets/readme/diagram-proof-chain.svg" width="100%" alt="Proof chain: the board signs, the gateway checks, one record per period, a Merkle batch, anchored on Hedera, anyone verifies: UNTOUCHED or TAMPERED"></p>

- **Signed at the source.** Each ESP32 signs `{v, kid, body, sig}` with Ed25519 over the exact bytes of `body`.
- **Checked before use.** The gateway checks the signature, the kid ↔ device ↔ machine binding, clock skew, the open period, the replay window, and every value against the contract. Everyone else reads only `*.verified`.
- **Anchored.** Each period's records become a Merkle batch, chained to the previous one. Its root goes to Hedera testnet topic [`0.0.11444106`](https://hashscan.io/testnet/topic/0.0.11444106): **3,699 messages** so far, of which **1,913** batch roots (mirror node, 18 Nov).
- **Never blocked.** If Neo4j, Hedera or the internet is down, ingestion continues. The outbox sends later, with the original period.

<img src="assets/readme/proof-tamper.jpg" width="100%" alt="Preuve after the tamper demo: every period UNTOUCHED against its Hedera root, the edited copy of the database TAMPERED, and 3 rejected packets from esp32-01 (one replay, two invalid signatures)">

<sub>`demo.py tamper`: three forged packets are rejected (one replay, two bad signatures). One value edited in a copy of the database, and `verify.py` answers **TAMPERED**.</sub>

---

## 04 · One pipe. Two meters. A fair bill.

Every period the gateway compares the heat sent (`meter_out_1`, site1) with the heat received (`meter_in_2`, site2).

| Status | When |
|---|---|
| `ok` · "conforme" | loss within tolerance: expected 5 % + 5 % margin = **10 %** (received may exceed sent by up to 5 %) |
| `mismatch` · "écart" | outside that band: flagged and raised as a critical alert (`settlement_mismatch`) |
| `unmetered` | a meter read below the YF-S201's 1.0 L/min range: the energy can't be trusted, so it is neither compared nor anchored |
| `warming_up` | a board was in `boot_safe` during the period: start-up, not a metering result, never anchored |

Settlements are anchored on Hedera too (891 `pipe_12` settlements on the topic). On the 17 Nov run, the "Vue d'ensemble" showed the overclaim **51 s** after the demo started: "perte 21,9 % > 10 %". A virtual pipe, `pipe_13`, settles the twin separately and never counts in the real totals.

---

## 05 · A twin that notices.

`site3` predicts what site1 and site2 should read. The gateway compares each twin value with the real one, window by window.

<table>
<tr>
<td width="50%" align="center"><img src="assets/readme/twin-divergence.jpg" alt="Jumeau vs réel during the divergence demo: the dashed twin curves of the hot tank jump at the right edge"><br><b>A jump: divergence</b><br><sub>a gap above 2 °C (25 W, 0.3 L/min) → <code>twin_divergence</code>. The +4 °C demo shows on the overview in 5 s.</sub></td>
<td width="50%" align="center"><img src="assets/readme/twin-drift.jpg" alt="Jumeau vs réel with twin_drift raised: the CUSUM of the hot tank top and upper layers crosses 12 with a gap of 1.79 °C, under the divergence threshold"><br><b>A slow drift: CUSUM</b><br><sub>1.79 °C is under the threshold, but it persists. The CUSUM crosses 12 → <code>twin_drift</code>.</sub></td>
</tr>
</table>

---

## 06 · Safe without the network.

<p align="center"><img src="assets/readme/diagram-fallback.svg" width="100%" alt="Timeline: remote with a keep-alive every 10 s, the last setpoint holds 60 s, then local_fallback (a thermostat in the firmware), then remote again on the next keep-alive; the 59 °C firmware clamp and the 60 °C KSD301 stay on in every mode"></p>

A setpoint is a request, not a command. Three limits sit in a row on the hot side: the MPC plans under **55 °C**, the firmware clamps the heater at **59 °C**, and the **KSD301** opens at **60 °C** in hardware.

<img src="assets/readme/fallback-vboards.jpg" width="100%" alt="Vue d'ensemble on 18 Nov with the keeper stopped: site1 and site2 in amber, mode local, secours local; the pipe still flows and settles conforme">

<sub>18 Nov: site1 and site2 run **the firmware's own C code** on virtual boards. Keeper stopped → both switch to `local_fallback` 60 s after the last keep-alive. The heater cuts at 53 °C; the tank never went above 53 °C. 0 packets rejected. The "Jumeau ≠ réel" alerts in this capture were a side effect, fixed since: in `local_fallback` the twin now takes the board's applied duty.</sub>

---

## 07 · The plant in 3D.

`twin3d` renders this rig in 3D from the stack's own plant model, planner and proof chain. The engine adds no physics: 540 / 540 values match the planner's harness exactly.

**In review:** it is not on `main` yet. See [pull request #10](https://github.com/ymhamdi/smart-provable-trigeneration_IASCHALLENGE_TSYP14/pull/10) (draft).

---

## 08 · One dashboard. Four audiences.

Eight screens, read-only, offline: no build step and no CDN (uPlot and Barlow are vendored). It shows only values the gateway verified. With no data it says "en attente de données", never a made-up number.

<table>
<tr>
<td width="25%" align="center"><img src="assets/readme/hero.jpg" alt="Vue d'ensemble"><br><b>Operator</b><br><sub>"Vue d'ensemble", "Alertes"</sub></td>
<td width="25%" align="center"><img src="assets/readme/proof-tamper.jpg" alt="Preuve"><br><b>Auditor</b><br><sub>"Preuve": UNTOUCHED / TAMPERED, HashScan links</sub></td>
<td width="25%" align="center"><img src="assets/readme/pipe-overclaim.jpg" alt="Tuyau et règlement"><br><b>Buyer and seller</b><br><sub>"Tuyau & règlement"</sub></td>
<td width="25%" align="center"><img src="assets/readme/ai-plan.jpg" alt="IA"><br><b>Engineer</b><br><sub>"IA", "Jumeau vs réel", "Machines (AAS)", "Détail par site"</sub></td>
</tr>
</table>

<table>
<tr>
<td width="50%" align="center"><img src="assets/readme/hero.jpg" alt="Vue d'ensemble, light theme"><br><sub>light (default)</sub></td>
<td width="50%" align="center"><img src="assets/readme/vue-dark.jpg" alt="Vue d'ensemble, dark theme"><br><sub>dark (<code>?theme=dark</code>)</sub></td>
</tr>
</table>

The same verified feed reaches industry tools: `aas/` builds Asset Administration Shells (7 Types, 17 Instances) and serves them read-only over OPC UA at `opc.tcp://<laptop>:4840/argonauts`.

<details>
<summary><b>Architecture</b></summary>

```mermaid
flowchart LR
  S1["site1 · heat<br/>STM32 + ESP32"] -->|signed packets, MQTT/TLS| N(("NATS<br/>TLS"))
  S2["site2 · cold<br/>STM32 + ESP32"] -->|signed packets| N
  S3["site3 · twin<br/>simulated"] -->|signed packets| N
  N -->|raw telemetry| G["gateway<br/>verify · record · settle"]
  G -->|"*.verified"| N
  G --> Q[("SQLite")]
  Q -->|outbox| H["Hedera testnet<br/>Merkle roots"]
  Q -->|outbox| J[("Neo4j<br/>proof graph")]
  N -->|verified| P["planner<br/>edge_ai MPC"]
  P -->|setpoint_request| K["keeper"]
  K -->|"setpoint, every 10 s"| N
  N -->|read-only| D["dashboard :8080"]
  N -->|read-only| A["AAS · OPC UA :4840"]
```

Only the gateway (and the bring-up tool) reads the raw `*.telemetry`. NATS users and their permissions are generated from the contract (`infra/gen_auth.py`). More: [`docs/overview.md`](docs/overview.md).

</details>

---

## Quick start

Windows 11, PowerShell, Python 3.12. Every line below ran on 18 Nov 2026 on a fresh clone of `main`.

```powershell
git clone https://github.com/ymhamdi/smart-provable-trigeneration_IASCHALLENGE_TSYP14.git argonauts
cd argonauts
uv venv .venv --python 3.12
$env:UV_LINK_MODE = "copy"                  # needed on our laptop: uv could not hard-link
uv pip install --python .venv\Scripts\python.exe -e "security[tools]" -e gateway -e edge_ai bcrypt pytest -r aas\requirements.txt
```

**Tests.** No server, keys or credentials needed: the live tests skip themselves.

```powershell
foreach ($p in "security","gateway","dashboard","firmware","infra","aas","scripts","edge_ai") { .venv\Scripts\python -m pytest -q "$p\tests" }
```

Result: **403 passed, 28 skipped, 0 failed**. The skipped tests need a `nats-server` binary, device keys, Hedera credentials, the C host builds, torch or Playwright.

**Local secrets for the stack.** All of them are gitignored, and none is printed.

```powershell
.venv\Scripts\python infra\gen_auth.py      # NATS users: passwords -> infra\.env, bcrypt hashes -> infra\nats\auth.conf
$env:ARGONAUTS_DEV = "1"; foreach ($k in "esp32-01","esp32-02","esp32-03") { .venv\Scripts\python security\keytool.py gen $k --rotate }
```

Then, **from Git Bash** (it brings OpenSSL): `sh infra/gen-certs.sh` writes a dev CA and the server certificate to `infra/nats/certs/`.

`keytool.py gen` writes the private keys to `security\keys\` (gitignored) and **your** public keys into `security\devices.json`. Don't commit that change.

### Try it in 5 minutes

You need `nats-server.exe` 2.14.3 in `%LOCALAPPDATA%\argonauts\nats\` (or Docker in WSL, see [`docs/run.md`](docs/run.md)). Without Hedera credentials in `infra\.env`, no root is anchored and the anchoring checks print FAIL.

```powershell
.venv\Scripts\python scripts\demo.py start --native-nats --planner edge_ai   # gateway, keeper, MPC, OPC UA, dashboard
.venv\Scripts\python scripts\demo.py sim          # the 3 simulated nodes -> open http://localhost:8080
.venv\Scripts\python scripts\demo.py tamper       # forged packets rejected, edited DB copy TAMPERED
.venv\Scripts\python scripts\demo.py overclaim    # site1 over-claims -> settlement écart
.venv\Scripts\python scripts\demo.py netcut       # site2 off the network 75 s -> local_fallback -> back to remote
.venv\Scripts\python scripts\demo.py divergence   # the twin jumps +4 °C -> twin_divergence
.venv\Scripts\python scripts\demo.py stop --stack
```

Each step prints PASS / FAIL lines. **Not re-run for this README.** The last full run is the team's, on 17 Nov, with Hedera ([`docs/runs/2026-11-17/`](docs/runs/2026-11-17/README.md): every step PASS). The step-by-step demo script is [`docs/demo-checklist.md`](docs/demo-checklist.md).

---

## Labelled honestly

| What you see | What it really is |
|---|---|
| site1 and site2 values in these screenshots | 17 Nov: the stack's simulator (`sim_nodes.py`), signing with dev keys as the boards will. 18 Nov (§06): the firmware's C code on virtual boards. The contract calls these sites *measured*, so the dashboard does too. |
| Real boards | The ESP32 node app **builds** (ESP-IDF v5.5.6) but has not run on a board yet. The STM32 board code waits for the hardware answers. The signing test vectors on a real ESP32 are on a branch, not merged yet. |
| `site3` | The digital twin's predictions: "SIMULÉ" everywhere, never in the real totals. |
| Cold, `Q_cold` | A Peltier module emulating an absorption chiller: `COP_used × Q_drive`, "émulé (loi COP)". |
| "estimé" | Computed from signed measurements (for example the pump power), not measured directly. |
| −21 % electricity | 24 h in the stack's simulator, keeper emulated, placeholder tariff (§02). |
| Hedera | Real: a public testnet topic, verifiable by anyone on [HashScan](https://hashscan.io/testnet/topic/0.0.11444106). |
| Industry figures | None. This page uses no Tunisian-industry statistic until we have a citable source. |
| 3D twin | In review (§07). |

---

## Team

ARGONAUTS, INSAT · IEEE IAS INSAT SBC. Roles as written in [`docs/handover/01_trigeneration.md`](docs/handover/01_trigeneration.md) §B3 ("latest split, confirm at the next sync"):

| Area | Owner |
|---|---|
| Trigeneration and energy | Ons Sassi (with Youssef El Mhamdi on hydraulic design) |
| AI and edge AI | Mohamed Amin Haffouz |
| Dashboard | Youssef Atig |
| Hardware | Mohamed Amin Haffouz + Youssef El Mhamdi |
| Security, networks, cloud, blockchain | Mayssam Hergli |

The same handover notes that the Makeathon roster lists four members: Youssef El Mhamdi, Mayssam Hergli, Mohamed Amin Haffouz and Ons Sassi. The 138 commits on `main` are by Mayssam Hergli, Youssef El Mhamdi and Mohamed Amin Haffouz. `aas/` is Ons Sassi's code, integrated by Mayssam ([`aas/README.md`](aas/README.md)).

---

## Credits and AI use

- **Dashboard look:** the CASSANDRA dashboard (palette, layout rules, components), by the CASSANDRA team ([`dashboard/README.md`](dashboard/README.md)).
- **Vendored:** [uPlot](https://github.com/leeoniya/uPlot) 1.6.32 (MIT) and the [Barlow](https://fonts.google.com/specimen/Barlow) font (SIL OFL 1.1). Checksums in [`dashboard/web/vendor/README.md`](dashboard/web/vendor/README.md).
- **Python:** PyNaCl, jsonschema, nats-py, neo4j, hiero-sdk-python, httpx, NumPy, SciPy, CVXPY (with HiGHS and OSQP), bcrypt, asyncua, basyx-python-sdk, cryptography, requests, pytest.
- **Firmware:** ESP-IDF v5.5.6, libsodium.
- **Servers and ledger:** NATS Server 2.14.3, Neo4j 5.26, and Hedera testnet with its mirror node and HashScan.
- **AI use:** the team wrote code and docs with **Claude Code** (Anthropic): 94 of the 138 commits on `main` carry a `Co-authored-by: Claude` trailer. This README was drafted with it too. Every number on this page was checked against a file or a run, listed in [`docs/readme-facts.md`](docs/readme-facts.md). Every image is a capture of this project's own dashboard, or a diagram drawn for this page.

---

## Documentation

**Start here: [`docs/handoff.md`](docs/handoff.md)**: what each person does next, and how to run the demo.

| Doc | What |
|---|---|
| [`docs/overview.md`](docs/overview.md) | What is built, branch by branch, what is not built yet, the full architecture |
| [`docs/run.md`](docs/run.md) · [`docs/demo-checklist.md`](docs/demo-checklist.md) | Running the stack on the demo laptop · one command per demo step |
| [`contract/README.md`](contract/README.md) | Nodes, machine types, subjects, envelope, record, proof, settlement and alert formats |
| [`docs/dashboard-api.md`](docs/dashboard-api.md) · [`dashboard/README.md`](dashboard/README.md) | The exact JSON the dashboard receives · its screens and rules |
| [`docs/models.md`](docs/models.md) | Planner → keeper interface, rig model, STM32 model, twin |
| [`docs/variables.md`](docs/variables.md) | Every variable per machine: unit, measured or estimated, producer, users |
| [`docs/uart.md`](docs/uart.md) · [`firmware/README.md`](firmware/README.md) | STM32 ↔ ESP32 frames, modes, interlocks · firmware status |
| [`docs/aas-feed.md`](docs/aas-feed.md) · [`aas/README.md`](aas/README.md) | The verified feed for AAS / OPC UA · the adapter |
| [`docs/hedera.md`](docs/hedera.md) | Proof topic and anchoring |
| [`edge_ai/README.md`](edge_ai/README.md), [`docs/edge-ai/`](docs/edge-ai/) | The planner and its notes |
| [`docs/runs/`](docs/runs/) | Dated runs: commands, logs, screenshots |
| [`docs/readme-facts.md`](docs/readme-facts.md) | The source of every number on this page |

---

## Layout

```
.
├── contract/      # site.example.json (v4): the single source of truth, schemas, invalid examples, README
├── security/      # argosec (envelope, merkle, records, siteconfig, settlement), keytool.py, verify.py, devices.json
│   └── tools/     # sim_nodes.py (simulated nodes), rig_model.py (rig + STM32 model), fake_device.py, demo_overclaim.py
├── gateway/       # argogw: ingest, aggregator, liveness, keeper, settle, twin, outbox, anchor, graph, config_check
├── edge_ai/       # the planner: estimator, RLS, MILP MPC, NATS service, harness, results/
├── dashboard/     # the web dashboard: serve.py, argodash/ (backend), web/ (static, vendored), tools/
├── aas/           # contract → Asset Administration Shell → read-only OPC UA server (python -m aas)
├── firmware/      # common/ (frames), stm32/node, esp32/ (node, signing), config/, tests/ (host, SIL), tools/
├── infra/         # NATS 2.14.3 + Neo4j 5.26 (docker-compose), nats.conf, gen-certs.sh, gen_auth.py, .env.example
├── scripts/       # demo.py, demo_planner.py (stand-in planner), watch_devices.py, venue_wifi.py, resilience.py
├── docs/          # overview.md, run.md, demo-checklist.md, models.md, uart.md, hedera.md, handover/, runs/ …
├── assets/readme/ # the images on this page
└── LICENSE        # MIT
```

Secrets live only in `infra/.env`, device private keys only in `security/keys/`. Both are gitignored.

License: [MIT](LICENSE).
