"""Closed-loop demo on the simulation twin: MPC (three-stage state) vs rule-based baseline.

    python examples/closed_loop.py [--hours 48] [--gru]

Same twin, same seed, same TOU price. Prints energy cost, heater energy in peak hours,
and cold-tank comfort (time above the usable bound). The MPC decides every
``decision_period_s`` (300 s) and sends duties (0..1) per actuator, like
``setpoint_request``. --gru trains a GRU forecaster on 20 synthetic days first
(otherwise the persistence baseline is used).
"""

from __future__ import annotations

import argparse
import time

import numpy as np

from edge_ai.config import DEFAULT_SITE as SITE
from edge_ai.mpc import HeatMPC
from edge_ai.sim import Duties, RuleController, Twin, TwinConfig, generate_dataset
from edge_ai.state import ThreeStageState

DT = 5.0  # s, one ESP32 window
STEP = SITE.decision_period_s
PEAK = (10.0, 16.0)


def price_at(hours):
    hours = np.asarray(hours) % 24
    return np.where((hours >= PEAK[0]) & (hours < PEAK[1]), 0.5, 0.1)


def train_gru(H: int):
    from edge_ai.gru import GRUForecaster

    t, T, d = generate_dataset(SITE, days=20, dt=60.0, cfg=TwinConfig(seed=11))
    k = int(STEP / 60)
    n = len(t) // k
    X = np.c_[T, d][: n * k].reshape(n, k, -1).mean(1)
    g = GRUForecaster(n_state=X.shape[1], step_s=STEP, horizon=H, lookback=16)
    g.fit([(X, t[k - 1 :: k][:n])], epochs=30)
    return g


def electric_w(tw: Twin) -> float:
    s, d = SITE, tw.duties
    peltier = s.chiller.P_nominal * d.chiller if tw.chiller_on else 0.0
    return tw.P_heater + s.pump_1.P_nominal * d.pump_1 + peltier


def run(policy: str, hours: float, forecaster=None):
    tw = Twin(SITE, TwinConfig(seed=5), T0=[45.0, 45.0, 45.0, 12.0])
    st = ThreeStageState(SITE, forecaster=forecaster)
    mpc, rule = HeatMPC(SITE), RuleController(seed=5)
    H = mpc.cfg.horizon
    duties, prev_P, prev_Q = Duties(), 0.0, 0.0
    cost = e_peak = above = kh = worst = 0.0
    solve_t = []
    every = int(STEP / DT)
    for k in range(int(hours * 3600 / DT)):
        h = tw.hour()
        if policy == "rule":  # reacts every 5 s window, like a local thermostat
            duties = rule(SITE, st.kf.temps if st.kf.initialized else tw.T, tw.t)
        elif k % every == 0:
            r = mpc.solve(st.mpc_inputs(price=price_at(h + STEP / 3600 * np.arange(H)),
                                        prev_P_heater=prev_P, prev_Q_drive=prev_Q))
            solve_t.append(r.solve_time_s)
            d = r.duties
            duties = Duties(heater=d[SITE.heater.machine_id], pump_1=d[SITE.pump_1.machine_id],
                            chiller=d[SITE.chiller.machine_id])
            prev_P, prev_Q = float(r.P_heater[0]), float(r.Q_drive[0])
        tel = tw.step(duties, DT)
        st.update(tel, tw.t)
        cost += float(price_at(h)) * electric_w(tw) * DT / 3.6e6
        if PEAK[0] <= h < PEAK[1]:
            e_peak += tw.P_heater * DT / 3.6e6
        Tc, hi = tw.T[-1], SITE.tank_cold.use.hi
        if tw.t > 3 * 3600 and Tc > hi:
            above += DT / 3600
            kh += (Tc - hi) * DT / 3600
            worst = max(worst, Tc - hi)
    return dict(cost=cost, heater_kwh_peak=e_peak, cold_hours_above_bound=above, cold_Kh=kh, cold_worst_K=worst,
                theta=st.theta, solve_ms=1e3 * np.mean(solve_t) if solve_t else 0.0)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=float, default=48)
    ap.add_argument("--gru", action="store_true")
    a = ap.parse_args()
    fc = train_gru(HeatMPC(SITE).cfg.horizon) if a.gru else None
    for pol in ("rule", "mpc"):
        t0 = time.time()
        r = run(pol, a.hours, fc if pol == "mpc" else None)
        print(f"{pol:5s} cost={r['cost']:.4f}  heater_kWh_in_peak={r['heater_kwh_peak']:.3f}  "
              f"cold_h_above_{SITE.tank_cold.use.hi:g}C={r['cold_hours_above_bound']:.2f} "
              f"({r['cold_Kh']:.2f} K*h, worst +{r['cold_worst_K']:.2f} K)  "
              f"mean_solve={r['solve_ms']:.0f} ms  theta={r['theta']}  ({time.time() - t0:.0f}s)")
