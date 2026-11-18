# dashboard/: ARGONAUTS supervision (web, read-only)

What judges, operators and auditors see: the 3 sites, the pipe and its settlement, the proof
chain up to Hedera, the AI's decisions, the twin, the machines (AAS) and every alert. UI in
French, light theme by default (projector) with a dark-theme switch, sized for the laptop (1600×900)
and a projector (1920×1080).

**Credit.** Look, layout rules and components come from the **CASSANDRA dashboard** ("dark
cockpit": palette, Barlow font, quiet labels, colour only for what is abnormal, uPlot charts)
built by the CASSANDRA team (AURORA ground segment: Youssef Mhamdi, data layer; Mayssam
Hergli, presentation). Its MQTT transport, satellite screens and detail page were removed;
data and screens are ARGONAUTS'.

## Run

```powershell
python scripts\demo.py start --native-nats --planner edge_ai   # also starts the dashboard and prints its URL
python scripts\demo.py dashboard          # start it alone (or again); dashboard stop: stop it
python dashboard\serve.py                 # same thing by hand: http://localhost:8080  (--port, --host 0.0.0.0 for the LAN)
```

Open <http://localhost:8080> (F11: full screen). Light theme by default; the header switch (remembered
in the browser) or `?theme=dark` for the dark one.
Log: `gateway\data\demo\dashboard.log`. No build step, no internet: uPlot 1.6.32 and the
Barlow font are vendored in `web/` (licences and SHA-256 in `web/vendor/README.md`), the
backend is standard-library Python on the stack's venv (`argosec` for the contract,
`nats-py` for NATS).

## Data path and rules

```
NATS (user dashboard, subscribe only) ──► argodash backend ──WebSocket /ws──► browser
gateway SQLite (read-only) ─┘   ▲ planner.log, keeper.log, events.jsonl, aas.json (local files)
security/verify.py + Hedera mirror node ─┘
```

* **Read-only.** The NATS user `dashboard` is denied every publish; the browser only receives.
  The password `NATS_PASS_DASHBOARD` is read from `infra/.env` by the backend and never sent to
  the browser (`/api/state` and the WebSocket carry no secret: tested).
* **Verified values only.** Live values come from `argonauts.*.*.verified`; a rejected packet
  is shown as a rejection with its reason, never as a value.
* **No fake data.** A value nobody sent shows "en attente de données". The SOC bar is labelled
  *indicatif* with its formula (hot: mean of the 4 layers between `T_in_min` 40 °C and
  `T_max_mpc` 55 °C; cold: `T_cold` between `T_in_max` 18 °C and `T_min` 5 °C, all from the contract).
* **Fallback.** At start the backend loads the last 15 min of verified readings, records,
  batches and settlements from the gateway SQLite (`readings` holds only packets that passed
  every check). If NATS is silent for 15 s the header says so and the last stored values are
  shown with their age.
* **Twin apart.** site3 is always badged SIMULÉ (violet, dashed); `settlement_sim` (pipe_13) is
  shown separately and never added to real totals.
* **Labels.** `Q_cold` = "émulé (loi COP)", next to the Peltier's `P_peltier` (estimé);
  `P_pump`, `Q_drive`, `COP_used` "estimé"; `pump_1.flow_rate` "de meter_out_1"; `pump_2`
  flow "n/a (pas de débitmètre)".

Subscribed: `*.verified`, `*.heartbeat`, `*.status`, `*.record`, `*.setpoint_request`,
`*.setpoint`, `proof.status`, `settlement`, `settlement_sim`, `alert`, `security.reject`
(docs/dashboard-api.md). Local files: the planner and keeper logs (MPC solve time, keeper
refusals: the keeper's reply to a request is not on the dashboard feed),
`gateway/data/demo/events.jsonl` (written by `demo.py`: which demo runs, the `badconfig`
reasons and the tamper result, both offline), `gateway/data/aas/aas.json` (`python -m aas build`).

## Screens

| # | Screen | Shows | Reacts to |
|---|---|---|---|
| a | Vue d'ensemble | chart-first control room, human labels only (ids in the tooltips). **Le réseau**: SVG map, site1/site2 filled squares (hot tank column on a heat scale + top temperature; cold tank on a blue scale), site3 hollow circle (twin), the gateway, Hedera; pipe 1→2 with particles at the flow's speed and "W envoyés · W reçus · L/min"; pipe 1→3 dashed "virtuel"; outline = status (green online, grey offline + "dernière valeur il y a …", amber local mode, red alert); click a node to put its chart forward. **Ce que fait ARGONAUTS**: the last 6 events in plain French (plan applied, period anchored + HashScan, settlement, twin, rejects, board offline / local / back) and the MPC's options ("en attente des données du planificateur" until the planner logs them). **4 charts**, last 10 min, shared time axis and synced hover tooltip: hot tank (4 layers, 55 °C, twin), cold (water, driving temperature, 45 °C, Peltier band), pipe power sent vs received (gap shaded, one chip per settlement period), twin gap (2 °C) + CUSUM. **KPI strip**: SOC hot / cold (indicative), electric power, MPC decisions, last proof INTACT ✓ + HashScan, rejected packets | `tamper` (timeline, gateway red, rejects), `overclaim` (timeline ÉCART, pipe red, red chip), `netcut` (site2 grey, values greyed with their age, timeline), `divergence` (timeline, site3 red, twin chart over 2 °C) |
| b | Preuve | per period: n records, Merkle root, state, HashScan link, verifier result per batch (UNTOUCHED / TAMPERED: the backend runs `security/verify.py` on the live DB against the mirror node); the tamper demo's result on the DB copy, failing period highlighted; rejected packets with reason and counts | `tamper` |
| c | Tuyau & règlement | last settlement (sent vs received, loss in its tolerance band, status ok / ÉCART / non mesuré / préchauffage, reason), energy per period with the tolerance band, table with proofs; pipe_13 (twin) apart | `overclaim`, `netcut` |
| d | Alertes | every alert in one list (settlement_mismatch, twin_divergence, twin_drift, rejects, cutoff_tripped, config refused), the active ones, the demo journal; the newest active alert also runs as a banner on every screen | all |
| e | IA | planner kind, current plan (requested / applied / measured duty per actuator, accepted / refused), validity, board modes, MPC solve time and active rules (planner.log); hot tank layers with the 55 °C line; measured duties | `sim` (first plan), `netcut` (mode) |
| f | Jumeau vs réel | per variable: measured vs twin prediction, gap and threshold; CUSUM on \|gap\| with its threshold (Part 2) | `divergence` |
| g | Machines (AAS) | types → instances from Ons's AAS (`aas.json`): parameters with unit and source / estimated_by / to_measure, the type's variables | `demo.py aas` (rebuilds it) |
| h | Détail par site | the dense site card (all values with their ids, KSD301, SOC with formula, last proof) and the pipe card, then per machine: live values with their tags and a chart (site1, site2, site3) | all |

## Layout rules

CSS grid / flex with min-height and auto rows; no fixed height on a content panel, no
`overflow: hidden` on a text container, no absolute positioning for layout (only the tooltips).
Every number is joined to its unit by a non-breaking space; energies under 1 kWh in Wh. Colours:
heat orange/red, cold blue, AI turquoise, proof violet, ok green, warning amber, alarm red; the
twin lilac and dashed. One alert = one line in the timeline + a red outline on the element (the
banner row under the header shows the newest one for 20 s). Checked by
`pytest dashboard/tests/test_layout.py` (Playwright, `pip install playwright`; it uses the Edge or
Chrome already installed) with the stack and `demo.py sim` running.

## Files

| File | What it does |
|---|---|
| `serve.py` | entry point (`python dashboard/serve.py`) |
| `argodash/state.py` | message handling, no I/O: every subject → state; alerts deduplicated (site1 + site2 copies), raise/clear kept per key, cutoff alerts from verified values, twin gaps, plan acceptance |
| `argodash/sources.py` | NATS subscriber, SQLite (read-only), log parsers, verifier, AAS reader |
| `argodash/server.py` | HTTP (static files, `/api/state`) + WebSocket (RFC 6455, standard library) |
| `web/` | `index.html`, `style.css`, `theme.js` (theme before first paint: the CSP forbids inline scripts), `store.js` (formatting with non-breaking spaces, Wh for small energies, French wording and human labels, SOC, pipe heat, colour scales, the timeline: no DOM), `app.js` (screens, map, charts) |
| `tools/layoutcheck.py` | Playwright layout check of the running dashboard (1920×1080, 1600×900, light + dark): clipped text, overlapping panels / titles / map labels, text < 14 px, key numbers < 28 px, page scroll on the overview, units without a non-breaking space, code ids on the overview. `tests/test_layout.py` runs it (skipped without live data) |
| `tools/verify_live.py` | launches tamper / overclaim / netcut / divergence and times when each shows in the timeline, on the map and in its chart; screenshots both themes (`docs/runs/2026-11-17/vue/`) |
| `tools/screenshots.py` | PNG of each screen with headless Edge/Chrome: `python dashboard/tools/screenshots.py --out docs/runs/<date>` |
| `tests/` | `pytest dashboard/tests` (backend message handling, WebSocket framing, SQLite fallback, log parsers, AAS view) and `store.test.js` (node, run by the same pytest) |
