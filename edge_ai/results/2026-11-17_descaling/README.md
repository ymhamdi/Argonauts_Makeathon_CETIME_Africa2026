# Descaling alert (edge_ai.health) on PlantSim

Code at `94415ce`. Simulator setup: PlantSim in-process, seed 7, t0 2026-11-16 00:00 UTC, placeholder tariff.

| Run | Command |
|---|---|
| `fouling_30pct/` | `python -m edge_ai.harness --hours 36 --policies fixed,mpc --fouling 30,8,24 --out ...` |
| `no_fault/` | `python -m edge_ai.harness --hours 24 --policies mpc --out ...` |

The fouling is an **injected** fault: the plant's true drive-exchanger UA falls linearly by
30 % from h 8 to h 32. PlantSim's code is not modified; its frozen `RigParams` is replaced
between windows.

## Result

| | Fixed plan, fouled | MPC, fouled | MPC, no fault |
|---|---|---|---|
| Descaling alert | raised at h 22.5 | raised at h 22.5 | none in 24 h |
| Estimated drop when raised / true drop | 15.7 % / 18.1 % | 15.7 % / 18.1 % | – |
| Trend when raised (slope per day, 95 % CI) | decreasing, [−1.833, −1.819] W/K | decreasing, [−1.836, −1.816] W/K | – |
| Time in band hot / cold | **34.2 %** / 100 % | **100 %** / 100 % | 100 % / 100 % |
| Max T_top, time above 55 °C | **59.0 °C, 85 225 s** (heater clamp hit in 974 windows) | 54.56 °C, 0 s | 54.33 °C, 0 s |
| Electricity | 8176 Wh | 6055 Wh | 4463 Wh |

## Reading

- **The alert:** it fires about 2.5 h after the true drop passes 15 %. That delay comes from a
  median over 6 bins of 30 min plus a persistence of 2 bins.
- **Why it is not too early:** a single bad hour does not raise it (`tests/test_health.py`).
- **Time scales:** on a real plant, scale builds over weeks; `planner.json` → `descaling` holds
  demo time scales.
- **What the fouled exchanger does to each plan:** it takes less heat from the hot tank.
  - The fixed plan keeps heating at 0.72, so the tank climbs to the STM32's 59 °C clamp.
  - The MPC follows the drop through Stage 2 (RLS on UA_drive) and keeps the tank under its hard 54.5 °C plan ceiling.
- **Same alert time in both plans:** the alert depends on the exchanger, not on the plan.
- **No fault, MPC driving:** no alert, and the same KPIs as the 16 Nov run (4463 Wh). The
  monitor does not change the planner's decisions.
- **Where the alert goes:** the planner logs it. Publishing it on `argonauts.site2.alert`
  (`--publish-alerts`) needs a NATS permission that the planner user does not have yet.
