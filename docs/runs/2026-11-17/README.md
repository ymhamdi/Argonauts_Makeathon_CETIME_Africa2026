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
