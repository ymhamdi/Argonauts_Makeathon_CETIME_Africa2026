# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

React with Vite, the user's choice. The build output is static files that run offline at the venue: no CDN or remote font at runtime, `nats.ws` bundled from npm, served only on the demo laptop (127.0.0.1). The rest of the repository is Python (gateway, keeper, simulator, scripts).

## Users

- **Makeathon judges** (MAKEATHON AFRICA 2026, CETIME / SAPRI, 17–19 Nov 2026; then the IEEE TSYP14 IAS final, 12 Dec 2026). They watch a live demo, partly standing at the demo laptop next to the rig and partly on an external screen facing them. They need to grasp in seconds whether the plant is alive, what it is doing, and whether the numbers can be trusted.
- **The team running the demo** (operators). They drive `scripts/demo.py` step by step and use the dashboard to show each step's outcome to the judges.
- **Auditors** (the story the product tells): someone checking that a reported saving or a pipe settlement is backed by signed data anchored on Hedera.

## Product Purpose

The dashboard is the window onto ARGONAUTS' "Smart & Provable Trigeneration" rig: waste heat turned into stored heat and cold, with every number signed at the source and fingerprinted on a public ledger. It must answer five questions at a glance (`docs/handover/03_dashboard.md` A1):

1. Is everything alive?
2. What is the plant doing?
3. Is the AI helping?
4. Is something going wrong?
5. Can I trust the numbers?

Success: during each step of `docs/demo-checklist.md`, the judges see the expected change on the dashboard without the operator having to explain where to look.

## Positioning

Every value on screen is provable. Live values come only from packets that passed the gateway's checks (Ed25519 signature, device-machine binding, contract values, clock, replay); period records and pipe settlements are Merkle-batched and anchored on Hedera, with a link a judge can open. Forged or replayed packets never appear as values, only as security events. The digital twin runs beside the real plant and its divergence is shown, not hidden.

## Operating Context

- Three sites: `site1` (heat source: heater, stratified hot tank, pump, pipe outlet meter, ambient), `site2` (cold production: Peltier standing in for an absorption chiller, cold tank, pump, pipe inlet meter, ambient), `site3` (digital twin, simulated). Pipes: `pipe_12` (real water, settled), `pipe_13` (virtual, twin only). Topology and units: `contract/site.example.json`.
- Data arrives on NATS over WebSocket/TLS (`wss://<laptop>:8443`, read-only user `dashboard`, dev CA `infra/nats/certs/ca.pem`). Message formats: `docs/dashboard-api.md` (real messages captured 16 Nov 2026).
- Demo mode runs 1-minute periods (production: 15 min). Telemetry every 5 s per machine; status on change and every 30 s.
- The venue may have bad WiFi or no internet: Hedera anchors then queue (`retrying`) and land later; the local stack keeps running.
- Demo sequence: live plant and anchoring, tamper (rejects + TAMPERED), settlement over-claim, network cut (offline, `local_fallback`, back to `remote`), twin divergence, bad config (terminal only), optional plan change.

## Capabilities and Constraints

- Read-only: the dashboard user cannot publish. No setpoint or config is ever sent from the dashboard.
- Live values from `*.verified` only; raw `*.telemetry` is not readable by the dashboard user.
- Labelling is part of the contract: `Q_drive`, `Q_cold`, `COP_used`, `P_pump` are estimated; `Q_cold` is an emulated absorption chiller (software COP law) shown beside the Peltier's own measured `P_peltier`, never one as the cause of the other; `site3` values are predictions (`source: simulated`); `pump_1` flow comes from `meter_out_1.flow` (shared sensor); `pump_2` has no flowmeter; `cutoff_tripped` is a safety status, not a measurement.
- Twin data (`site3`, `settlement_sim`, mirrored setpoints) is never added to real totals.
- The NATS password is entered by the operator at runtime; it is never in git or in the bundle.
- Interface in English and French with a toggle.
- Undecided / not available yet: the fixed-schedule vs MPC cost comparison (Demo 1 in the older handover) has no data source until Haffouz's MPC is wired to the stack; the SQLite / Neo4j history fallback (handover A2) needs a backend that does not exist; adding a machine by JSON lives in Ons's separate Flask tool.

## Brand Commitments

- Team name ARGONAUTS (team 2), INSAT, Université de Carthage, IEEE IAS INSAT SBC. Project name: Smart & Provable Trigeneration.
- No logo or brand assets exist in the repository.

## Evidence on Hand

- Real captured messages for every subject: `docs/dashboard-api.md`.
- Hedera testnet proof topic `0.0.11444106` with real anchored batches: `docs/hedera.md`.
- Dry-run timings, all steps PASS on 16 Nov: `docs/demo-checklist.md`.
- Absent, never to be fabricated: real rig measurements (hardware not yet sending), MPC-vs-fixed cost numbers, and the handover's impact figures (−59 % boiler fuel, 7.6 t CO2/week, 5,082 TND/week), which are unlabelled assumptions and must not be displayed as measured results.

## Product Principles

1. Only verified data becomes a value; everything rejected becomes an event.
2. Every number carries its provenance: measured, estimated, emulated or simulated.
3. Readable at two distances: at arm's length on the laptop and across the room on the external screen.
4. Degrade honestly: offline, queued, stale and fallback states are shown, never smoothed over.
5. Every demo step produces a visible change on screen.
