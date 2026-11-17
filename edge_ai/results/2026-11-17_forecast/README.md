# Stage 3 forecasters (edge_ai.forecast)

Code at `94415ce`.

| Output | Command |
|---|---|
| `summary.md`, `forecast_benchmark.json` | `python -m edge_ai.bench_forecast --out edge_ai/results/2026-11-17_forecast` |
| `mpc_seasonal_naive/` | `python -m edge_ai.harness --hours 24 --policies mpc --forecaster seasonal_naive --forecaster-period-h 2 --out ...` |

Errors are measured on the test part only: a time-based split, never shuffled.

## Result

| Series | Horizon | Persistence RMSE | Seasonal naive | Seasonal damped |
|---|---|---|---|---|
| Room temperatures, PlantSim (as signed) | 3 h | 0.607 K | 0.002 K | 0.002 K |
| Room temperatures, PlantSim | 24 h | 0.598 K | 0.002 K | 0.002 K |
| **Synthetic** heat / cold demand | 24 h | 18.3 W | 7.9 W (−57 %) | 7.8 W (−57 %) |

## Reading

- **Room temperatures:** PlantSim's room is a perfect 2 h sinusoid, so a seasonal method with that period reaches the sensor noise. This says nothing about a real room, whose cycle is one day and varies with the weather.
- **Closed loop:** the MPC with the seasonal forecaster plans like the persistence run: 4463 Wh, 100 % / 100 % in band, max T_top 54.32 °C. The room term is about 0.6 W in the hot-tank balance.
- **Demand:** the rig has no demand signal, so this series is synthetic. It follows the concept of Haffouz's `docs/demand_pattern.md`, with its own parameters and RNG. Seasonal naive at 7.9 W is the bar a learned demand model (GRU, LightGBM) has to clear before it is worth deploying.
