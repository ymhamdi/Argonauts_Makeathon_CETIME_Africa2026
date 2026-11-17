# 24 h horizon (N = 288) vs the deployed 3 h: same plan, 10× the compute

**Decision: the planner keeps a 3 h horizon (36 steps).** The sheet's 24 h horizon remains a
configuration choice (`planner.json` `horizon_s` 86400, or `harness --horizon-h 24`).

## Run

```
python -m edge_ai.harness --hours 24 --policies mpc --horizon-h 24 --out edge_ai/results/2026-11-17_H24
```

It used the same inputs as the 3 h reference run `2026-11-16_v4` (`series_mpc.csv` there):
- same PlantSim files (no change under `security/tools` or `contract` since `8c1ee92`);
- seed 7, t0 2026-11-16 00:00 UTC;
- placeholder tariff: 0.5 from 10:00 to 16:00, 0.1 otherwise.

## Result

| | 3 h (36 steps) | 24 h (288 steps) |
|---|---|---|
| Electricity, total | 4462.81 Wh | 4463.24 Wh |
| of which heater | 3999.3007 Wh | 3999.3007 Wh (same to 1e-11) |
| of which Peltier | 290.71 Wh | 291.14 Wh |
| Cost, placeholder tariff | 0.88345 | 0.88342 |
| Time in band, hot / cold | 100 % / 100 % | 100 % / 100 % |
| Max T_top | 54.33 °C | 54.33 °C |
| Solve time per decision (median / p95 / max) | 0.55 / 0.80 / 0.87 s | **6.19 / 6.97 / 7.78 s** |
| Decisions, failures | 288, 0 | 288, 0 |

The duty series differ in 1240 of 1440 rows, but only in the timing of the Peltier. The heater
plan is the same, and so is the heat delivered to node 2 (3558.48 Wh).

## Why

The rig has almost no storage to shift:
- **Storage:** the 2 L hot tank (C_hot = 8372 J/K) has a usable band from the Peltier's
  T_drive floor (46.8 °C) to the plan ceiling (54.5 °C). That holds **≈ 18 Wh, about 7 minutes**
  of the mean 148 W drawn by node 2.
- **What 24 h would need:** avoiding the expensive 10:00–16:00 window would mean storing about
  6 h of load.

Nothing beyond 3 h changes the first action, so the longer horizon only costs compute. On a
plant with hours of thermal storage, the 24 h horizon becomes useful.

## Provenance notes

- The run was made with the `--horizon-h` option before it was committed (in `94415ce`), on
  branch head `4a05b0d`; the planner code is otherwise identical.
- `summary.md` says "files identical to the stack: False". The harness compares against the
  *current* `origin/mayssam/integration` (`28183cc`), which moved after this branch's
  simulator snapshot. The simulator used is the one of the 16 Nov run, as stated above.
