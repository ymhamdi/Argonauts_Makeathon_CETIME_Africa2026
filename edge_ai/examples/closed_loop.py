"""Closed-loop demo on the synthetic rig: MPC (three-stage state) vs thermostat baseline.

    python examples/closed_loop.py [--hours 48] [--gru]

Same rig, same seed, same TOU price. Prints energy cost, heater energy in peak hours,
and cold-tank comfort (time above the usable bound). --gru trains a GRU forecaster on
20 synthetic days first (otherwise the persistence baseline is used).
"""

from __future__ import annotations

import argparse
import time

import numpy as np

from edge_ai.config import DEFAULT_SITE as SITE
from edge_ai.gru import PersistenceForecaster
from edge_ai.mpc import HeatMPC, MPCConfig
from edge_ai.sim import Command, SyntheticRig, ThermostatPolicy, generate_dataset
from edge_ai.state import ThreeStageState

DT, H, STEP = 5.0, 24, 900.0
PEAK = (10.0, 16.0)


def price_at(hours):
    hours = np.asarray(hours) % 24
    return np.where((hours >= PEAK[0]) & (hours < PEAK[1]), 0.5, 0.1)


def train_gru():
    from edge_ai.gru import GRUForecaster

    t, T, d = generate_dataset(SITE, days=20, dt=60.0, seed=11)
    k = int(STEP / 60)
    n = len(t) // k
    X = np.c_[T, d][: n * k].reshape(n, k, -1).mean(1)
    g = GRUForecaster(n_state=X.shape[1], step_s=STEP, horizon=H, lookback=16)
    g.fit([(X, t[k - 1 :: k][:n])], epochs=30)
    return g


def run(policy: str, hours: float, forecaster=None, mpc_cfg=None):
    rig = SyntheticRig(SITE, T0=[45.0, 45.0, 45.0, 12.0], seed=5)
    st = ThreeStageState(SITE, forecaster=forecaster)
    mpc, thermo = HeatMPC(SITE, mpc_cfg or MPCConfig()), ThermostatPolicy()
    cmd = Command()
    cost = e_peak = above = kh = worst = 0.0
    solve_t = []
    every = int(STEP / DT)
    for k in range(int(hours * 3600 / DT)):
        tel = rig.step(cmd, DT)
        st.update(tel, rig.t)
        h = rig.hour()
        if policy == "thermostat":
            cmd = thermo(SITE, st.kf.temps)
        elif k % every == 0:
            r = mpc.solve(st.mpc_inputs(price=price_at(h + 0.25 * np.arange(H)),
                                        prev_P_heater=cmd.P_heater, prev_Q_cold=cmd.Q_cold))
            solve_t.append(r.solve_time_s)
            cmd = Command(r.P_heater[0], r.Q_cold[0], r.flow_1_lpm[0]) if r.ok else Command()
        a = rig.applied
        el = a.P_heater + SITE.pump_1.P_nominal * a.flow_1_lpm / SITE.pump_1.flow_max_lpm
        cost += float(price_at(h)) * el * DT / 3.6e6
        if PEAK[0] <= h < PEAK[1]:
            e_peak += a.P_heater * DT / 3.6e6
        if rig.t > 3 * 3600 and rig.T[-1] > SITE.tank_cold.use.hi:
            above += DT / 3600
            kh += (rig.T[-1] - SITE.tank_cold.use.hi) * DT / 3600
            worst = max(worst, rig.T[-1] - SITE.tank_cold.use.hi)
    return dict(cost=cost, heater_kwh_peak=e_peak, cold_hours_above_bound=above, cold_Kh=kh, cold_worst_K=worst,
                theta=st.theta, solve_ms=1e3 * np.mean(solve_t) if solve_t else 0.0)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=float, default=48)
    ap.add_argument("--gru", action="store_true")
    a = ap.parse_args()
    fc = train_gru() if a.gru else None
    for pol in ("thermostat", "mpc"):
        t0 = time.time()
        r = run(pol, a.hours, fc if pol == "mpc" else None)
        print(f"{pol:10s} cost={r['cost']:.4f}  heater_kWh_in_peak={r['heater_kwh_peak']:.3f}  "
              f"cold_h_above_{SITE.tank_cold.use.hi:g}C={r['cold_hours_above_bound']:.2f} "
              f"({r['cold_Kh']:.2f} K*h, worst +{r['cold_worst_K']:.2f} K)  "
              f"mean_solve={r['solve_ms']:.0f} ms  theta={r['theta']}  ({time.time() - t0:.0f}s)")
