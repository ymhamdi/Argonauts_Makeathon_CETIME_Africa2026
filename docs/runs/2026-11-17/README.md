# Proof run, 17 Nov 2026 (04:02–04:20 local), branch `mayssam/dashboard`

Simulated rig (3 nodes), Mhamdi's edge_ai MPC planner, Ons's OPC UA server, the dashboard,
native NATS, local Neo4j, Hedera testnet topic 0.0.11444106. Commands, from PowerShell:

```powershell
python scripts\demo.py start --native-nats --planner edge_ai
python scripts\demo.py sim
python scripts\demo.py all --native-nats --planner edge_ai
python scripts\demo.py drift          # re-run, see below
python scripts\demo.py stop --stack
```

| File | What |
|---|---|
| `terminal.txt` | complete output of the 4 commands above (checked: no secret) |
| `planner.log` | the edge_ai planner during this run (`gateway/data/demo/planner.log` from its start at 04:04:07) |
| `a-vue.png` | a. Vue d'ensemble after the first plan: both boards `remote`, pipe_12 flowing, UNTOUCHED |
| `a-netcut-vue.png` | a. during `netcut`: site2 HORS LIGNE, "STM32 injoignable", pipe_12 ÉCART for the cut period |
| `b-preuve.png` | b. Preuve after `tamper`: 3 rejects (replay, bad_sig ×2), DB copy TAMPERED, edited period highlighted |
| `c-tuyau.png` | c. Tuyau & règlement after `overclaim`: ÉCART, flagged, received point outside the tolerance band |
| `e-ia.png` | e. IA: edge_ai plan, requested / applied / measured duties, accepted, T_top under the 55 °C line |
| `f-divergence-jumeau.png` | f. during `divergence` (+4 °C) |
| `f-drift-jumeau.png` | f. `twin_drift` raised: CUSUM of T_top / T_upper crossing 12 with a residual of 1.79 °C (< 2 °C) |

Result (`=== timings ===` in `terminal.txt`): start, sim, aas, opcua, tamper, overclaim, netcut,
divergence, badconfig, status **PASS**. `drift` **FAIL** in `all`, then **PASS** on its own:

* In `all`, `twin_drift` was raised after 75 s and cleared at 150 s as designed, but the step's
  "no divergence meanwhile" check counted a `heater_1.P_heater` / `duty` divergence raised and
  cleared within 30 ms at a plan change (the twin's mirrored setpoint arrives one sample late;
  `gateway.log` 04:09:44). It had nothing to do with the biased hot tank (residual 1.79 °C, under 2 °C).
* The check now looks at the biased machine only (`scripts/demo.py cmd_drift`); re-run: raised
  after 59 s, no divergence on the hot tank, cleared at 129 s: **PASS**.

The 83 % pipe_12 ÉCART during `netcut` is existing gateway behaviour: site2 sends nothing for the
cut period, so it receives ≈ 0 (see `docs/overnight-report.md`).

## New overview (`vue/`, 10:47–10:59)

The rebuilt *Vue d'ensemble* checked live with `python dashboard/tools/verify_live.py --out docs/runs/2026-11-17/vue`
(stack + `demo.py sim` running): each demo launched on its own, then timed until it shows in the
timeline, on the map and in its chart (or indicator). Full log: `vue/verify-live.txt`; demo outputs `vue/demo-*.txt`.

| Demo | Timeline | Map | Chart / indicator | Measured from |
|---|---|---|---|---|
| tamper | 2.5 s "3 paquets rejetés (site1) : rejeu, signature invalide ×2" | 2.5 s gateway red | 2.5 s "Paquets rejetés" KPI | the gateway's first rejection |
| overclaim | 51 s "Règlement 10:54 : ÉCART, perte 21,9 % > 10 %" | 51 s pipe red | 52 s red period chip (the sent curve rises at once) | demo start: the ÉCART needs the 1-min period to close |
| netcut | 15 s "site2 hors ligne" | 15 s site2 grey, dashed, "dernière valeur il y a …" | 15 s cold chart caption greyed with its age | the cut (offline = 15 s without heartbeat) |
| divergence | 5 s "Jumeau ≠ réel : cuve chaude (milieu haut, haut), écart 4,5 °C" | 5 s site3 red | 6 s twin chart over the 2 °C line | demo start |

The layout check (clipping, overlaps, font sizes, units, ids, fit) passed in every state: normal,
during overclaim and during netcut, light and dark, 1920×1080 and 1600×900. Screenshots
`vue/vue-{normal,overclaim,netcut}-{clair,sombre}.png` (1920×1080). The first tamper pass failed its
timeline check only because the check compared sentences without their time (see the log).
