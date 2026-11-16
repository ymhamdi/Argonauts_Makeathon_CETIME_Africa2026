"""Stage 3 forecaster. Training data come from the stack's rig model
(security/tools/rig_model.py) under a thermostat schedule; the GRU test needs torch and
is skipped without it."""

import numpy as np
import pytest

from edge_ai.gru import PersistenceForecaster, rmse_vs_persistence
from edge_ai.rig import RigSpec, rig_module

STEP = 900.0


def _series(days: float, seed: int, dt: float = 10.0, every: float = 60.0):
    """rig_model.Rig under on/off thermostats (heater on T_top, Peltier on T_cold): states
    [hot layers top -> bottom, T_cold] every ``every`` s, averaged to STEP."""
    RM, spec = rig_module(), RigSpec.from_contract()
    rng = np.random.default_rng(seed)
    rig = RM.Rig(spec.rig_params)
    t0 = float(rng.uniform(0, 86400))
    heat, cool = True, False
    rows, ts = [], []
    n, rec = int(days * 86400 / dt), int(every / dt)
    for k in range(n):
        t = t0 + k * dt
        top, cold = rig.T[-1], rig.T_cold
        heat = top < 45.0 or (heat and top < 54.0)
        cool = cold > 12.0 or (cool and cold > 9.0)
        rig.step(t, dt, {"heater": 0.9 if heat else 0.0, "pump_1": 0.6, "chiller": 1.0 if cool else 0.0,
                         "pump_2": 0.6})
        if k % rec == rec - 1:
            rows.append([*reversed(rig.T), rig.T_cold])
            ts.append(t + dt)
    X, t = np.asarray(rows), np.asarray(ts)
    m = int(STEP / every)
    nn = len(t) // m
    return X[: nn * m].reshape(nn, m, -1).mean(1), t[m - 1 :: m][:nn]


def test_persistence_interface():
    f = PersistenceForecaster(STEP, horizon=8)
    out = f.predict(np.arange(10.0).reshape(5, 2), t_last=0.0)
    assert out.shape == (8, 2) and np.all(out == [8.0, 9.0])


def test_rig_series_shape():
    X, t = _series(days=0.5, seed=0)
    assert X.shape == (48, 5) and np.allclose(np.diff(t), STEP) and np.isfinite(X).all()   # v4: 4 layers + cold


def test_gru_beats_persistence_and_roundtrips(tmp_path):
    pytest.importorskip("torch")
    from edge_ai.gru import GRUForecaster

    X, t = _series(days=24, seed=0)
    Xte, tte = _series(days=3, seed=7)
    g = GRUForecaster(n_state=X.shape[1], step_s=STEP, horizon=8, lookback=16, hidden=32)
    hist = g.fit([(X, t)], epochs=40)
    assert hist["val"][-1] < hist["val"][0]
    m, p = rmse_vs_persistence(g, Xte, tte, stride=2)
    assert m.mean() < p.mean(), (m, p)
    out = g.predict(Xte[:16], tte[15])
    assert out.shape == (8, X.shape[1]) and g.last_hidden.shape == (32,)
    path = tmp_path / "gru.pt"
    g.save(str(path))
    g2 = GRUForecaster.load(str(path))
    assert np.allclose(g2.predict(Xte[:16], tte[15]), out, atol=1e-6)
