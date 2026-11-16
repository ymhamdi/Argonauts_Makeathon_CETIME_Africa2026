import math

import numpy as np

from conftest import TRUE_THETA, run_open_loop
from edge_ai.config import KalmanConfig, Measurement
from edge_ai.kalman import TankKalmanFilter


def test_filter_beats_raw_sensors(site):
    kf = TankKalmanFilter(site, TRUE_THETA)
    err_kf, err_raw = [], []

    def step(tw, m, dt):
        kf.step(m, dt)
        if tw.t > 1800:
            err_kf.append(kf.temps - tw.T)
            err_raw.append(np.r_[m.T_hot, m.T_cold] - tw.T)

    run_open_loop(site, step, hours=6)
    rmse_kf = np.sqrt(np.nanmean(np.square(err_kf), 0))
    rmse_raw = np.sqrt(np.nanmean(np.square(err_raw), 0))
    assert np.all(rmse_kf < rmse_raw), (rmse_kf, rmse_raw)


def test_estimates_unmeasured_pump2_load(site):
    """pump_2 draws the scripted cold demand; the KF recovers it as d_cold."""
    kf = TankKalmanFilter(site, TRUE_THETA)
    on, off = [], []

    def step(tw, m, dt):
        kf.step(m, dt)
        if tw.t < 7200:
            return
        if tw.d_cold > 25.0:  # well inside the afternoon load
            on.append(kf.cold_load - tw.d_cold)
        elif tw.d_cold == 0.0 and 2 <= tw.hour() < 10:
            off.append(kf.cold_load)

    run_open_loop(site, step, hours=20)
    assert abs(np.mean(on)) < 4.0, np.mean(on)  # bias while loaded
    assert abs(np.mean(off)) < 4.0, np.mean(off)


def test_missing_sensors_do_not_break_the_filter(site):
    kf = TankKalmanFilter(site, TRUE_THETA)
    trace = []

    def step(tw, m, dt):
        if 3600 <= tw.t < 5400:  # hot-tank sensors and the pipe supply reading gone for 30 min
            m.T_hot = [math.nan] * site.n_hot
            m.T_supply_1 = math.nan
        ks = kf.step(m, dt)
        trace.append((tw.t, ks, np.trace(kf.P[: site.n_hot, : site.n_hot]), kf.temps - tw.T))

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
    kf = TankKalmanFilter(site, TRUE_THETA)
    T_hot = [50.0] + [math.nan] * (site.n_hot - 2) + [48.0]
    ks = kf.step(Measurement(T_hot=T_hot, T_cold=[10.0]), 0.0)
    assert kf.initialized and np.all(np.isfinite(kf.x))
    assert ks.n_used == 3
    assert "Q_drive" in ks.inputs_held  # missing inputs are reported, not hidden


def test_q_cold_from_esp32_is_ignored(site):
    """chiller_1.Q_cold = COP_used * Q_drive is logged only; the filter uses its own COP."""
    a, b = TankKalmanFilter(site, TRUE_THETA), TankKalmanFilter(site, TRUE_THETA)
    base = dict(T_hot=[50.0] * site.n_hot, T_cold=[10.0], Q_drive_signed=50.0, T_amb_hot=25, T_amb_cold=25)
    for kf, qc in ((a, 35.0), (b, 999.0)):
        kf.step(Measurement(**base, Q_cold_signed=qc), 0.0)
        kf.step(Measurement(**base, Q_cold_signed=qc), 5.0)
    assert np.allclose(a.x, b.x)


def test_noise_is_configurable(site):
    a = TankKalmanFilter(site, TRUE_THETA, KalmanConfig(r_temp=1e-4))
    b = TankKalmanFilter(site, TRUE_THETA, KalmanConfig(r_temp=10.0))
    for kf in (a, b):
        kf.step(Measurement(T_hot=[50.0] * site.n_hot, T_cold=[10.0]), 0.0)
        kf.step(Measurement(T_hot=[52.0] * site.n_hot, T_cold=[10.0], T_amb_hot=25, T_amb_cold=25), 5.0)
    assert abs(a.temps[0] - 52.0) < abs(b.temps[0] - 52.0)  # small R -> follows the sensor
