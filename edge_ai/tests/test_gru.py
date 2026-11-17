"""Stage 3 forecaster. Training data come from the stack's rig model
(security/tools/rig_model.py) under a thermostat schedule (edge_ai.train_gru.rig_series).
The GRU tests need torch and are skipped without it; the CUDA test also needs a GPU."""

import numpy as np
import pytest

from edge_ai.gru import PersistenceForecaster, rmse_vs_persistence
from edge_ai.train_gru import STEP_S as STEP
from edge_ai.train_gru import rig_series as _series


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
    g2 = GRUForecaster.load(str(path), device="cpu")  # a GPU-trained checkpoint loads on the CPU
    # same weights; cuDNN's GRU and the CPU kernel differ by ~3e-4 K in float32
    assert np.allclose(g2.predict(Xte[:16], tte[15]), out, atol=1e-3)


def test_gru_trains_on_cuda():
    torch = pytest.importorskip("torch")
    if not torch.cuda.is_available():
        pytest.skip("no CUDA device")
    from edge_ai.gru import GRUForecaster

    X, t = _series(days=4, seed=1)
    g = GRUForecaster(n_state=X.shape[1], step_s=STEP, horizon=4, lookback=8, hidden=16, device="cuda")
    hist = g.fit([(X, t)], epochs=3)
    assert hist["device"].startswith("cuda") and next(g.net.parameters()).is_cuda
    assert g.predict(X[:8], t[7]).shape == (4, X.shape[1])


def test_cuda_request_never_falls_back(monkeypatch):
    torch = pytest.importorskip("torch")
    from edge_ai.gru import resolve_device

    monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
    assert resolve_device("auto").type == "cpu"
    with pytest.raises(RuntimeError):
        resolve_device("cuda")
