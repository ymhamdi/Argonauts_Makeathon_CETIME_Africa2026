import math

import numpy as np
import pytest

from conftest import run_open_loop
from edge_ai.config import RLSConfig, ThetaPrior
from edge_ai.kalman import TankKalmanFilter
from edge_ai.rls import RLS, ThermalParamEstimator
from edge_ai.sim import TwinConfig

WRONG = ThetaPrior(1.0, 0.6, 0.7)  # UAs wrong; COP = the fixed COP_nominal (A1)


def _run(site, hours, cfg=TwinConfig(), lam=0.999, prior=WRONG, mutate=None, estimate_cop=False):
    est = ThermalParamEstimator(site, prior, RLSConfig(lam=lam, estimate_cop=estimate_cop))
    kf = TankKalmanFilter(site, est.theta)
    log = []

    def step(tw, m, dt):
        if mutate:
            mutate(m)
        kf.step(m, dt)
        ups = est.update(tw.t, kf.temps, m)
        kf.set_theta(est.theta)
        log.extend(ups)

    tw = run_open_loop(site, step, hours, cfg=cfg)
    return est, tw, log


def test_converges_from_wrong_priors(site):
    est, tw, log = _run(site, hours=24)
    th, true = est.theta, tw.theta_true()
    assert th.UA_hot == pytest.approx(true.UA_hot, rel=0.1)
    assert th.UA_cold == pytest.approx(true.UA_cold, rel=0.1)
    assert th.COP == WRONG.COP  # fixed, not estimated (A1)
    assert {u.name for u in log} == {"hot", "cold"}
    assert all(len(u.phi) == 1 for u in log)  # UA only
    assert all(math.isfinite(u.e_prior) and u.s_prior > 0 for u in log)  # residual exposed
    src = est.theta_by_asset()
    assert src[site.chiller.machine_id]["COP_nominal"]["theta_source"] == "assumed"
    assert src[site.tank_cold.machine_id]["UA_loss"]["theta_source"] == "rls"


def test_cop_estimation_still_works_on_the_simulator(site):
    est, tw, _ = _run(site, hours=24, prior=ThetaPrior(1.0, 0.6, 0.4), estimate_cop=True)
    assert est.theta.COP == pytest.approx(tw.theta_true().COP, rel=0.1)
    assert est.theta_by_asset()[site.chiller.machine_id]["COP_nominal"]["theta_source"] == "rls"


def test_forgetting_tracks_ua_step(site):
    cfg = TwinConfig(ua_hot_change=(12 * 3600.0, 2.0))  # insulation damage at 12 h: UA doubles
    est, tw, _ = _run(site, hours=30, cfg=cfg, lam=0.99, prior=ThetaPrior(0.5, 0.3, 0.7))
    assert est.theta.UA_hot == pytest.approx(tw.theta_true().UA_hot, rel=0.1)


def test_cold_not_updated_without_pump2_state(site):
    def drop_pump2(m):
        m.pump_2_duty = math.nan  # pump_2 state unknown -> its load can't be excluded

    est, _, log = _run(site, hours=6, mutate=drop_pump2)
    assert not any(u.name == "cold" for u in log)
    assert est.theta.UA_cold == WRONG.UA_cold  # prior untouched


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
