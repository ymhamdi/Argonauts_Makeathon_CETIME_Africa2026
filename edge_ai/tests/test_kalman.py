import math

import numpy as np

from conftest import run_open_loop
from edge_ai.config import KalmanConfig, Measurement
from edge_ai.kalman import TankKalmanFilter
from edge_ai.sim import TruthParams
from edge_ai.thermal import Theta

TRUE = Theta(1.4, 0.35, 0.6)


def test_filter_beats_raw_sensors(site):
    kf = TankKalmanFilter(site, TRUE)
    err_kf, err_raw = [], []

    def step(rig, m, dt):
        kf.step(m, dt)
        if rig.t > 1800:
            err_kf.append(kf.temps - rig.T)
            err_raw.append(np.r_[m.T_hot, m.T_cold] - rig.T)

    run_open_loop(site, step, hours=6)
    rmse_kf = np.sqrt(np.nanmean(np.square(err_kf), 0))
    rmse_raw = np.sqrt(np.nanmean(np.square(err_raw), 0))
    assert np.all(rmse_kf < rmse_raw), (rmse_kf, rmse_raw)


def test_estimates_unmeasured_pump2_load(site):
    kf = TankKalmanFilter(site, TRUE)
    on, off = [], []

    def step(rig, m, dt):
        kf.step(m, dt)
        h = rig.hour()
        if 14 <= h < 18:  # well inside the pump_2 window, after convergence
            on.append(kf.cold_load)
        elif 2 <= h < 12:
            off.append(kf.cold_load)

    run_open_loop(site, step, hours=20)
    assert abs(np.mean(on) - TruthParams().pump2_load_w) < 3.0
    assert abs(np.mean(off)) < 3.0


def test_missing_sensors_do_not_break_the_filter(site):
    kf = TankKalmanFilter(site, TRUE)
    trace = []

    def step(rig, m, dt):
        if 3600 <= rig.t < 5400:  # hot-tank sensors and T_drive all gone for 30 min
            m.T_hot = [math.nan] * site.n_hot
            m.T_drive = math.nan
        ks = kf.step(m, dt)
        trace.append((rig.t, ks, np.trace(kf.P[: site.n_hot, : site.n_hot]), kf.temps - rig.T))

    run_open_loop(site, step, hours=2)
    during = [tr for t, ks, tr, _ in trace if 3600 <= t < 5400]
    before = [tr for t, ks, tr, _ in trace if 3000 <= t < 3600]
    assert all(np.isfinite(tr) for tr in during)
    assert np.mean(during) > 5 * np.mean(before)  # uncertainty grows honestly
    gap_steps = [ks for t, ks, _, _ in trace if 3600 <= t < 5400]
    assert all(np.all(np.isnan(ks.innovation[: site.n_hot])) for ks in gap_steps)
    after = [e for t, _, _, e in trace if t > 6600]
    assert np.max(np.abs(after)) < 1.0  # re-converges once sensors return


def test_initialises_from_partial_first_sample(site):
    kf = TankKalmanFilter(site, TRUE)
    m = Measurement(T_hot=[50.0, math.nan, 48.0], T_cold=[10.0])
    ks = kf.step(m, 0.0)
    assert kf.initialized and np.all(np.isfinite(kf.x))
    assert ks.n_used == 3
    assert "Q_cold" in ks.inputs_held  # missing inputs are reported, not hidden


def test_noise_is_configurable(site):
    a = TankKalmanFilter(site, TRUE, KalmanConfig(r_temp=1e-4))
    b = TankKalmanFilter(site, TRUE, KalmanConfig(r_temp=10.0))
    for kf in (a, b):
        kf.step(Measurement(T_hot=[50.0] * 3, T_cold=[10.0]), 0.0)
        kf.step(Measurement(T_hot=[52.0] * 3, T_cold=[10.0], T_amb_hot=25, T_amb_cold=25), 5.0)
    assert abs(a.temps[0] - 52.0) < abs(b.temps[0] - 52.0)  # small R -> follows the sensor
