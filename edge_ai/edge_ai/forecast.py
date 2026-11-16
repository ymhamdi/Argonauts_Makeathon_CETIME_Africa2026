"""Stage 3 forecasters for the planners, the two baselines, and the honest benchmark.

Baselines, both at the decision step (300 s):

* persistence:     x[t+k] = x[t]
* seasonal naive:  x[t+k] = x[t+k-P], P = one day (same time yesterday). On daily-periodic
  data this, not persistence, is the bar a learned model has to clear.

Planner side (``edge_ai.planner_core``, the stack planner on rig_model.py's plant): the MPC
needs only the two ambients (T_amb site1/site2) over its horizon, the one exogenous input of
the stack simulator. ``AmbientForecaster`` records them at each decision and forecasts with
one of ``persistence`` / ``seasonal_naive`` / ``gru`` (models/gru_v0).

Twin side (``edge_ai.state.ThreeStageState``): ``DemandGRU`` wraps models/gru_demand_v0 so
the d_cold column of the forecast is the GRU's cold-demand forecast.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Optional, Sequence

import numpy as np

from .gru import GRUForecaster, time_features

EDGE_ROOT = Path(__file__).resolve().parents[1]
MODELS_DIR = EDGE_ROOT / "models"
DAY_S = 86400.0


# ---------------------------------------------------------------- baselines + benchmark
def persistence(X: np.ndarray, i: int, H: int) -> np.ndarray:
    """Forecast rows i..i+H-1 from data up to row i-1."""
    return np.repeat(X[i - 1 : i], H, axis=0)


def seasonal_naive(X: np.ndarray, i: int, H: int, period: int) -> np.ndarray:
    if i - period < 0:
        raise ValueError("need one period of history")
    return X[i - period : i - period + H]


def benchmark(model: Optional[GRUForecaster], X: np.ndarray, t: np.ndarray, start: int, end: int, H: int,
              period: int, lookback: int, stride: int = 1, target: Optional[np.ndarray] = None) -> dict:
    """RMSE per channel and per horizon step of GRU / persistence / seasonal naive.

    Forecast origins i in [start, end - H) (rows of X); every method sees only rows < i.
    ``target`` (default X): what the forecast is scored against (e.g. the true demand when
    X is the Kalman estimate the planner would have).
    """
    Y = X if target is None else target
    first = max(start, period, lookback)
    errs = {"gru": [], "persistence": [], "seasonal_naive": []}
    for i in range(first, end - H + 1, stride):
        y = Y[i : i + H]
        if model is not None:
            errs["gru"].append(model.predict(X[i - lookback : i], t[i - 1]) - y)
        errs["persistence"].append(persistence(X, i, H) - y)
        errs["seasonal_naive"].append(seasonal_naive(X, i, H, period) - y)
    out = {"n_origins": len(errs["persistence"]), "horizon_steps": H}
    for k, e in errs.items():
        if not e:
            continue
        e = np.asarray(e)  # (n, H, C)
        out[k] = {"rmse_per_channel": np.sqrt(np.mean(e ** 2, axis=(0, 1))).round(4).tolist(),
                  "rmse_per_step": np.sqrt(np.mean(e ** 2, axis=(0, 2))).round(4).tolist(),
                  "rmse": float(np.sqrt(np.mean(e ** 2)).round(4))}
    return out


# ---------------------------------------------------------------- model files
def param_count(model: GRUForecaster) -> int:
    return int(sum(p.numel() for p in model.net.parameters()))


def save_model(model: GRUForecaster, path: str | Path, train_cfg: dict, metrics: Optional[dict] = None) -> None:
    """models/<name>/: weights.pt (state_dict), norm.json, config.json, metrics.json."""
    import torch

    d = Path(path)
    d.mkdir(parents=True, exist_ok=True)
    torch.save(model.net.state_dict(), d / "weights.pt")
    (d / "norm.json").write_text(json.dumps({"mu": np.asarray(model.mu).tolist(), "sd": np.asarray(model.sd).tolist()},
                                            indent=1))
    arch = dict(n_state=model.n_state, step_s=model.step_s, horizon=model.horizon, lookback=model.lookback,
                hidden=model.net.hidden, layers=model.net.layers, exog="time_of_day_sin_cos",
                params=param_count(model))
    (d / "config.json").write_text(json.dumps({"arch": arch, "train": train_cfg}, indent=1))
    if metrics is not None:
        (d / "metrics.json").write_text(json.dumps(metrics, indent=1))


def load_model(path: str | Path) -> GRUForecaster:
    import torch

    d = Path(path)
    if not (d / "weights.pt").exists():
        raise FileNotFoundError(f"no trained GRU in {d} (train with tools/train_gru.py)")
    cfg = json.loads((d / "config.json").read_text())["arch"]
    norm = json.loads((d / "norm.json").read_text())
    m = GRUForecaster(n_state=cfg["n_state"], step_s=cfg["step_s"], horizon=cfg["horizon"], lookback=cfg["lookback"],
                      hidden=cfg["hidden"], layers=cfg["layers"], exog_fn=time_features)
    m.net.load_state_dict(torch.load(d / "weights.pt", weights_only=True))
    m.mu, m.sd = np.asarray(norm["mu"]), np.asarray(norm["sd"])
    return m


# ---------------------------------------------------------------- stack planner side
class AmbientForecaster:
    """Ambient forecasts for ``edge_ai.planner_core.Planner`` (interface ``ambients(est, H, t)``).

    Records (Ta1, Ta2) as Stage 1 sees them at each decision (every 300 s) and forecasts the
    next H decision steps. Falls back to persistence (and says so in ``self.fallback``) until
    it has the history its method needs: one day for seasonal naive, ``lookback`` for the GRU.
    """

    def __init__(self, kind: str = "persistence", step_s: float = 300.0, model_dir: Optional[Path] = None):
        if kind not in ("persistence", "seasonal_naive", "gru"):
            raise ValueError(kind)
        self.kind, self.name, self.step_s = kind, kind, step_s
        self.model = load_model(model_dir or MODELS_DIR / "gru_v0") if kind == "gru" else None
        if self.model is not None and abs(self.model.step_s - step_s) > 1e-9:
            raise ValueError("GRU step_s differs from the decision period")
        self.period = int(round(DAY_S / step_s))
        self.hist: list[tuple[float, float, float]] = []
        self.fallback = False

    def _record(self, est, t: Optional[float]) -> None:
        Ta1, Ta2 = est.last.get("Ta1", math.nan), est.last.get("Ta2", math.nan)
        if t is None:
            t = (self.hist[-1][0] + self.step_s) if self.hist else 0.0
        if not (math.isfinite(Ta1) and math.isfinite(Ta2)):
            if not self.hist:
                return
            Ta1, Ta2 = self.hist[-1][1], self.hist[-1][2]  # hold the last valid sample
        if self.hist and t - self.hist[-1][0] < 0.5 * self.step_s:
            self.hist[-1] = (t, Ta1, Ta2)
        else:
            self.hist.append((t, Ta1, Ta2))
        if len(self.hist) > self.period + 400:
            del self.hist[: len(self.hist) - self.period - 400]

    def ambients(self, est, H: int, t: Optional[float] = None) -> tuple[np.ndarray, np.ndarray]:
        self._record(est, t)
        if not self.hist:
            return np.full(H, 25.0), np.full(H, 25.0)
        A = np.array([h[1:] for h in self.hist])
        self.fallback = False
        if self.kind == "seasonal_naive" and len(A) > self.period:
            i = len(A)
            f = np.vstack([A[i - self.period : min(i - self.period + H, i)]])
            if len(f) < H:
                f = np.vstack([f, np.repeat(f[-1:], H - len(f), 0)])
        elif self.kind == "gru" and len(A) >= self.model.lookback:
            f = self.model.predict(A[-self.model.lookback :], self.hist[-1][0])
            if len(f) < H:
                f = np.vstack([f, np.repeat(f[-1:], H - len(f), 0)])
        else:
            self.fallback = self.kind != "persistence"
            f = np.repeat(A[-1:], H, 0)
        return f[:H, 0].copy(), f[:H, 1].copy()


# ---------------------------------------------------------------- twin side
class DemandGRU:
    """``Forecaster`` for ThreeStageState: GRU on the d_cold column, persistence on the rest."""

    def __init__(self, model_dir: Optional[Path] = None):
        self.model = load_model(model_dir or MODELS_DIR / "gru_demand_v0")
        self.step_s, self.horizon, self.lookback = self.model.step_s, self.model.horizon, self.model.lookback
        self.last_hidden = None

    def predict(self, history: np.ndarray, t_last: float) -> np.ndarray:
        history = np.asarray(history, float)
        f = np.repeat(history[-1:], self.horizon, 0)
        f[:, -1] = np.maximum(self.model.predict(history[:, -1:], t_last)[:, 0], 0.0)
        self.last_hidden = self.model.last_hidden
        return f
