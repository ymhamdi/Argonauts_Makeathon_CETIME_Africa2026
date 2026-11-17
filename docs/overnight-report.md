# Overnight report (17 Nov, branch `mayssam/dashboard`)

**Open the dashboard in the morning:** `python scripts\demo.py start --native-nats --planner edge_ai`
(it starts the dashboard and prints `open http://localhost:8080`), then `python scripts\demo.py sim`,
open <http://localhost:8080>, F11. Dashboard alone: `python scripts\demo.py dashboard`. Details:
`dashboard/README.md`, `docs/run.md` §2. **Run demo commands from PowerShell** (see "broken" below).

## Done
- **Part 1, dashboard (complete).** `dashboard/` adapted from CASSANDRA (look and components kept,
  MQTT/AURORA code removed, credit in `dashboard/README.md`). Backend: standard-library Python, read-only
  NATS user `dashboard` (password stays server-side, tested), WebSocket to the browser, SQLite fallback,
  live `security/verify.py` check of every anchored batch against Hedera. 8 French screens: Vue d'ensemble,
  Preuve, Tuyau & règlement, Alertes, IA, Jumeau vs réel, Machines (AAS), Détail par site. `demo.py
  dashboard [start|stop]`; `demo.py start` starts it and prints the URL. 23 backend/JS tests.
- **Part 2, CUSUM (complete).** `twin_drift` (raise + clear) in `gateway/argogw/twin.py`; margin and threshold
  per unit in the contract (`site3.drift_cusum`), justified with live residuals in `docs/models.md` §4;
  `docs/dashboard-api.md` §8 updated; the curve and threshold on screen f; new `demo.py drift`
  (also in `demo.py all`).
- **Tests:** full suite after Part 1: 346 passed, 10 skipped. Part 2 targeted tests (twin, dashboard, doc, aas,
  siteconfig, scripts): all pass. The full suite has **not** been re-run after Part 2 (usage limit).

## Verified live (17 Nov, 02:38–03:08, simulated rig, edge_ai planner, Hedera testnet)
Each demo made the dashboard react, checked on screenshots:
- **sim:** tiles online, `remote`.
- **tamper:** 3 rejects; the DB copy shows TAMPERED, with the edited period highlighted.
- **overclaim:** pipe_12 shows ÉCART at 27.3 %, flagged.
- **netcut:** site2 shows HORS LIGNE, then `local_fallback`, then back.
- **divergence:** raised, then cleared.
- **badconfig:** "Configuration refusée" with its reason.
- **drift:** raised after 77 s (residual 1.77 °C, no divergence), cleared at 152 s.

## Not done (usage limit)
- **Part 3.1 proof run not done:** no `demo.py all` with saved output, and no `docs/runs/<date>/` folder (no
  terminal log, planner.log or screenshots committed). A watcher script for the screenshots was written but
  not run. To do it: start, sim, `demo.py all --native-nats --planner edge_ai`, then
  `python dashboard\tools\screenshots.py --out docs\runs\2026-11-17`.
- **PR:** https://github.com/ymhamdi/smart-provable-trigeneration_IASCHALLENGE_TSYP14/pull/5 (not merged).

## Decisions I took alone
- **WebSocket server in the standard library:** no new dependency.
- **Dark theme by default:** `?theme=light` for a washed-out projector.
- **SOC bar labelled "indicatif":** its formula comes from contract bounds.
- **Tamper and badconfig results:** they never go over NATS, so `demo.py` writes them to
  `gateway/data/demo/events.jsonl` and `verify.py --json` provides the tamper result.
- **CUSUM residual clipped at the divergence threshold.** Live data showed plan-change transients of
  115 W / 0.38 duty, which would otherwise raise false drifts.
- **Contract hash changed** (adding `drift_cusum`): new hash 1a2f4f4c…, anchored as Hedera #1683, noted in
  `docs/hedera.md`. Doc and AAS fixture examples updated to the new hash.

## Broken / to know
- **Processes die when started from the Claude Code Bash tool:** everything started by `demo.py` was killed
  silently when that shell call ended. Starting from PowerShell works.
- **Netcut also makes pipe_12 show ÉCART** for the cut period (received ≈ 0). This is existing gateway
  behaviour; maybe it should be `unmetered`.
- **The divergence demo lasts about 7 s,** so only the alert list keeps a trace of it on screen.
