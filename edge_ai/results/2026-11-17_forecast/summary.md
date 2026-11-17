# Stage 3 forecast benchmark

`python -m edge_ai.bench_forecast --out edge_ai\results\2026-11-17_forecast`, branch head `94415ce`, 62 s. Time-based split (never shuffled), errors on the test part only.

## 1. The planner's input: room temperatures (PlantSim, as signed)

PlantSim's room temperature is a 2 h sinusoid of +-0.6 K plus DS18B20-class noise: a seasonal method with that period should reach the noise floor, persistence cannot. On the real rig the period is one day (planner.json `forecaster_period_s` 86400).

### Horizon 3 h (the deployed MPC horizon)

2016 steps of 300 s; train = first 1411 steps, test = 95 forecast origins after them; horizon 36 steps (3 h); period 2 h; phi (seasonal_damped, fitted on train) 0.

| Method | RMSE (K) | MAE (K) | RMSE per channel | RMSE 1 step / mid / last | Skill vs persistence |
|---|---|---|---|---|---|
| persistence | 0.607 | 0.493 | 0.609 / 0.605 | 0.110 / 0.515 / 0.847 | +0.0% |
| seasonal_naive (best) | 0.002 | 0.002 | 0.003 / 0.002 | 0.003 / 0.003 / 0.003 | +99.6% |
| seasonal_damped | 0.002 | 0.002 | 0.003 / 0.002 | 0.003 / 0.003 / 0.003 | +99.6% |

### Horizon 24 h (N = 288)

2016 steps of 300 s; train = first 1411 steps, test = 53 forecast origins after them; horizon 288 steps (24 h); period 2 h; phi (seasonal_damped, fitted on train) 0.

| Method | RMSE (K) | MAE (K) | RMSE per channel | RMSE 1 step / mid / last | Skill vs persistence |
|---|---|---|---|---|---|
| persistence | 0.598 | 0.488 | 0.601 / 0.596 | 0.111 / 0.110 / 0.003 | +0.0% |
| seasonal_naive (best) | 0.002 | 0.002 | 0.003 / 0.002 | 0.003 / 0.003 / 0.003 | +99.6% |
| seasonal_damped | 0.002 | 0.002 | 0.003 / 0.002 | 0.003 / 0.003 / 0.003 | +99.6% |

## 2. SYNTHETIC heat / cold demand (no demand signal exists on the rig)

Daily windows with day-to-day jitter of start (+-45 min), amplitude (+-20 %) and duration (+-1 h), a weekly swing and noise (edge_ai.forecast.synthetic_demand, the concept of Haffouz's docs/demand_pattern.md). Seasonal naive is the bar a learned demand model must clear.

### Horizon 24 h, 28 days (train 19.6 d, test 8.4 d)

8064 steps of 300 s; train = first 5644 steps, test = 178 forecast origins after them; horizon 288 steps (24 h); period 24 h; phi (seasonal_damped, fitted on train) 0.9.

| Method | RMSE (W) | MAE (W) | RMSE per channel | RMSE 1 step / mid / last | Skill vs persistence |
|---|---|---|---|---|---|
| persistence | 18.300 | 9.294 | 13.696 / 21.960 | 1.324 / 19.954 / 7.697 | +0.0% |
| seasonal_naive | 7.904 | 2.463 | 6.417 / 9.153 | 8.611 / 8.003 / 7.697 | +56.8% |
| seasonal_damped (best) | 7.806 | 2.443 | 6.384 / 9.006 | 1.869 / 8.003 / 7.697 | +57.4% |
