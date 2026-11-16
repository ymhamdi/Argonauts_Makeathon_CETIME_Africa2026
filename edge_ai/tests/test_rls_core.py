"""The RLS core on its own: convergence, forgetting, windup guard."""

import numpy as np

from edge_ai.rls import RLS


def test_converges_on_a_linear_regression():
    rng = np.random.default_rng(0)
    r = RLS([0.0, 0.0], [[100.0, 0.0], [0.0, 100.0]], lam=1.0)
    for _ in range(500):
        phi = rng.normal(size=2)
        r.update(phi, phi @ [2.0, -0.5] + rng.normal(scale=0.01))
    assert np.allclose(r.theta, [2.0, -0.5], atol=0.01)


def test_forgetting_tracks_a_parameter_change():
    rng = np.random.default_rng(1)
    r = RLS([1.0], [[10.0]], lam=0.98)
    for k in range(600):
        phi = [rng.uniform(1.0, 3.0)]
        r.update(phi, phi[0] * (0.5 if k < 300 else 0.8))
    assert abs(r.theta[0] - 0.8) < 1e-3


def test_windup_guard_caps_the_covariance():
    r = RLS([1.0, 1.0], 1.0, lam=0.9, max_trace=50.0)
    for _ in range(200):
        r.update([1.0, 0.0], 1.0)  # only the first parameter is excited
    assert np.trace(r.P) <= 50.0 + 1e-9
