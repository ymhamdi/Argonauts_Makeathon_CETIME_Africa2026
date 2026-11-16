import numpy as np
import pytest

from edge_ai.gru import PersistenceForecaster, rmse_vs_persistence
from edge_ai.sim import TwinConfig, generate_dataset

torch = pytest.importorskip("torch")
from edge_ai.gru import GRUForecaster  # noqa: E402

STEP = 900.0


def _series(site, days, seed):
    t, T, d = generate_dataset(site, days=days, dt=60.0, cfg=TwinConfig(seed=seed))
    k = int(STEP / 60.0)
    n = len(t) // k
    X = np.c_[T, d][: n * k].reshape(n, k, -1).mean(1)  # state incl. d, as the KF provides it
    return X, t[k - 1 :: k][:n]


def test_persistence_interface():
    f = PersistenceForecaster(STEP, horizon=8)
    out = f.predict(np.arange(10.0).reshape(5, 2), t_last=0.0)
    assert out.shape == (8, 2) and np.all(out == [8.0, 9.0])


def test_gru_beats_persistence_and_roundtrips(site, tmp_path):
    X, t = _series(site, days=24, seed=0)
    Xte, tte = _series(site, days=3, seed=7)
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
