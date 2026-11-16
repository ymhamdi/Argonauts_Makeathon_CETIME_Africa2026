import math

import numpy as np
import pytest

from conftest import run_open_loop
from edge_ai.config import RLSConfig, ThetaPrior
from edge_ai.kalman import TankKalmanFilter
from edge_ai.rls import RLS, ThermalParamEstimator
from edge_ai.sim import TruthParams
from edge_ai.thermal import Theta


def _run(site, hours, truth=TruthParams(), lam=0.999, prior=ThetaPrior(1.0, 0.5, 0.7), mutate=None):
    est = ThermalParamEstimator(site, prior, RLSConfig(lam=lam))
    kf = TankKalmanFilter(site, est.theta)
    log = []

    def step(rig, m, dt):
        if mutate:
            mutate(m)
        kf.step(m, dt)
        ups = est.update(rig.t, kf.temps, m.P_heater, m.Q_cold, m.T_amb_hot, m.T_amb_cold, m.P_pump_2, m.cutoff_tripped)
        kf.set_theta(est.theta)
        log.extend(ups)
        if ups:
            log.append(("truth", rig.t, rig.UA_hot_true()))

    rig = run_open_loop(site, step, hours, truth=truth)
    return est, rig, log


def test_converges_from_wrong_priors(site):
    est, rig, log = _run(site, hours=24)
    th, p = est.theta, rig.p
    assert th.UA_hot == pytest.approx(p.UA_hot, rel=0.05)
    assert th.UA_cold == pytest.approx(p.UA_cold, rel=0.05)
    assert th.COP == pytest.approx(p.COP, rel=0.05)
    ups = [u for u in log if not isinstance(u, tuple)]
    assert {u.name for u in ups} == {"hot", "cold"}
    assert all(math.isfinite(u.e_prior) and u.s_prior > 0 for u in ups)  # residual exposed


def test_forgetting_tracks_ua_drift(site):
    truth = TruthParams(UA_hot=1.0, UA_hot_drift_per_day=1.0)  # UA doubles over a day
    est, rig, _ = _run(site, hours=30, truth=truth, lam=0.99, prior=ThetaPrior(1.0, 0.35, 0.6))
    assert est.theta.UA_hot == pytest.approx(rig.UA_hot_true(), rel=0.08)


def test_cold_ua_not_updated_without_pump2_power(site):
    def drop_pump2(m):
        m.P_pump_2 = math.nan  # pump_2 state unknown -> its load can't be excluded

    est, _, log = _run(site, hours=6, mutate=drop_pump2)
    assert not any(getattr(u, "name", None) == "cold" for u in log)
    assert est.theta.UA_cold == 0.5  # prior untouched


def test_lambda_range_enforced():
    with pytest.raises(ValueError):
        RLSConfig(lam=0.95)
    with pytest.raises(ValueError):
        RLSConfig(lam=1.0)


def test_rls_core_recovers_linear_model():
    rng = np.random.default_rng(0)
    r = RLS([0.0, 0.0], np.eye(2) * 100, lam=0.999)
    for _ in range(2000):
        phi = rng.normal(size=2)
        r.update(phi, phi @ [2.0, -3.0] + rng.normal(0, 0.01))
    assert np.allclose(r.theta, [2.0, -3.0], atol=1e-2)
