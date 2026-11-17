"""Stage 3 -- forecaster h_t: future Stage-1 state over a horizon.

Interface (the planner's Stage 3, ``edge_ai.planner_core.make_forecaster``, takes this shape):

    class Forecaster(Protocol):
        step_s: float           # spacing of history samples and forecast steps
        horizon: int
        lookback: int           # history length predict() needs
        def predict(self, history: (L, n_state), t_last: float) -> (horizon, n_state)

``history`` rows are Stage-1 states (temperatures, plus the cold-load estimate d
when the KF has it) sampled every ``step_s``; the last row is "now". Forecast row k
is the state at ``t_last + (k+1) * step_s``.

``PersistenceForecaster`` is the zero-training baseline (and the fallback until a
GRU is trained). ``GRUForecaster`` needs PyTorch, imported lazily so Stages 1-2 and
the MPC run without it. It trains and predicts on the GPU when one is available
(``device="auto"``); ``device="cuda"`` refuses to fall back to the CPU. Checkpoints are
saved with CPU tensors, so a model trained on the GPU loads on any machine.
"""

from __future__ import annotations

import math
from typing import Optional, Protocol, Sequence, runtime_checkable

import numpy as np


@runtime_checkable
class Forecaster(Protocol):
    step_s: float
    horizon: int
    lookback: int

    def predict(self, history: np.ndarray, t_last: float) -> np.ndarray: ...


def resolve_device(device: str = "auto"):
    """torch.device for "auto" (CUDA if available, else CPU), "cuda", "cuda:N" or "cpu".
    Asking for CUDA without a usable GPU raises instead of silently using the CPU."""
    import torch

    if device == "auto":
        return torch.device("cuda" if torch.cuda.is_available() else "cpu")
    dev = torch.device(device)
    if dev.type == "cuda" and not torch.cuda.is_available():
        raise RuntimeError(f"device {device!r} requested but torch.cuda.is_available() is False "
                           f"(torch {torch.__version__}, built for CUDA {torch.version.cuda})")
    return dev


def time_features(t: np.ndarray) -> np.ndarray:
    """sin/cos of time of day, shape (len(t), 2). Add weekday / tariff here later."""
    ph = 2 * math.pi * (np.asarray(t, float) % 86400.0) / 86400.0
    return np.stack([np.sin(ph), np.cos(ph)], axis=-1)


class PersistenceForecaster:
    def __init__(self, step_s: float, horizon: int, lookback: int = 1):
        self.step_s, self.horizon, self.lookback = step_s, horizon, lookback

    def predict(self, history: np.ndarray, t_last: float) -> np.ndarray:
        history = np.asarray(history, float)
        return np.repeat(history[-1:], self.horizon, axis=0)


class GRUForecaster:
    """GRU encoder over [state, time features] -> direct multi-step deltas from the last state."""

    def __init__(self, n_state: int, step_s: float, horizon: int, lookback: int = 16,
                 hidden: int = 32, layers: int = 1, exog_fn=time_features, seed: int = 0,
                 device: str = "auto"):
        import torch

        self.torch = torch
        self.device = resolve_device(device)
        torch.manual_seed(seed)
        self.n_state, self.step_s, self.horizon, self.lookback = n_state, step_s, horizon, lookback
        self.exog_fn = exog_fn
        n_exog = exog_fn(np.zeros(1)).shape[1] if exog_fn else 0
        self.n_in = n_state + n_exog
        self.net = _GRUNet(self.n_in, n_state, horizon, hidden, layers).to(self.device)
        self.mu = np.zeros(n_state)
        self.sd = np.ones(n_state)
        self.last_hidden: Optional[np.ndarray] = None  # h_t of the last predict()

    # ------------------------------------------------------------ data
    def _features(self, X: np.ndarray, t: np.ndarray) -> np.ndarray:
        Z = (X - self.mu) / self.sd
        if self.exog_fn:
            Z = np.concatenate([Z, self.exog_fn(t)], axis=-1)
        return Z

    def windows(self, X: np.ndarray, t: np.ndarray):
        """Sliding (input, target) windows from one evenly sampled series."""
        L, H = self.lookback, self.horizon
        n = len(X) - L - H + 1
        if n <= 0:
            raise ValueError("series shorter than lookback + horizon")
        F = self._features(X, t)
        idx = np.arange(n)[:, None]
        inp = F[idx + np.arange(L)]
        last = X[idx[:, 0] + L - 1]
        tgt = (X[idx + L + np.arange(H)] - last[:, None, :]) / self.sd
        return inp.astype(np.float32), tgt.astype(np.float32)

    # ------------------------------------------------------------ train
    def fit(self, series: Sequence[tuple[np.ndarray, np.ndarray]], epochs: int = 30, lr: float = 3e-3,
            batch: int = 128, val_frac: float = 0.2, verbose: bool = False) -> dict:
        """Train on a list of (X [N, n_state], t [N]) series sampled every ``step_s``.

        The last ``val_frac`` of each series is held out (chronological split).
        Returns {"train": [...], "val": [...]} losses (MSE in normalised units).
        """
        torch = self.torch
        allX = np.concatenate([X for X, _ in series])
        self.mu, self.sd = allX.mean(0), allX.std(0) + 1e-6
        tr, va = [], []
        for X, t in series:
            cut = int(len(X) * (1 - val_frac))
            tr.append(self.windows(X[:cut], t[:cut]))
            va.append(self.windows(X[cut - self.lookback:], t[cut - self.lookback:]))
        dev = self.device  # the whole data set is small: it lives on the device for the run
        Xi, Yi = (torch.from_numpy(np.concatenate(a)).to(dev) for a in zip(*tr))
        Xv, Yv = (torch.from_numpy(np.concatenate(a)).to(dev) for a in zip(*va))
        opt = torch.optim.Adam(self.net.parameters(), lr=lr)
        hist = {"train": [], "val": [], "device": str(dev)}
        for ep in range(epochs):
            self.net.train()
            perm = torch.randperm(len(Xi), device=dev)
            tot = 0.0
            for i in range(0, len(Xi), batch):
                b = perm[i : i + batch]
                loss = torch.nn.functional.mse_loss(self.net(Xi[b])[0], Yi[b])
                opt.zero_grad()
                loss.backward()
                opt.step()
                tot += loss.item() * len(b)
            self.net.eval()
            with torch.no_grad():
                vl = torch.nn.functional.mse_loss(self.net(Xv)[0], Yv).item()
            hist["train"].append(tot / len(Xi))
            hist["val"].append(vl)
            if verbose:
                print(f"epoch {ep:3d} train {hist['train'][-1]:.4f} val {vl:.4f}")
        return hist

    # ------------------------------------------------------------ infer
    def predict(self, history: np.ndarray, t_last: float) -> np.ndarray:
        torch = self.torch
        history = np.asarray(history, float)[-self.lookback :]
        if len(history) < self.lookback:  # pad at the start with the oldest sample
            history = np.vstack([np.repeat(history[:1], self.lookback - len(history), 0), history])
        t = t_last - self.step_s * np.arange(self.lookback)[::-1]
        z = torch.from_numpy(self._features(history, t)[None].astype(np.float32)).to(self.device)
        self.net.eval()
        with torch.no_grad():
            delta, h = self.net(z)
        self.last_hidden = h[-1, 0].cpu().numpy().copy()
        return history[-1] + delta[0].cpu().numpy() * self.sd

    # ------------------------------------------------------------ io
    def save(self, path: str) -> None:
        state = {k: v.detach().cpu() for k, v in self.net.state_dict().items()}  # loads on CPU-only machines
        self.torch.save({"state": state, "mu": self.mu, "sd": self.sd,
                         "cfg": dict(n_state=self.n_state, step_s=self.step_s, horizon=self.horizon,
                                     lookback=self.lookback, hidden=self.net.hidden, layers=self.net.layers)}, path)

    @classmethod
    def load(cls, path: str, exog_fn=time_features, device: str = "auto") -> "GRUForecaster":
        import torch

        d = torch.load(path, weights_only=False, map_location="cpu")
        m = cls(exog_fn=exog_fn, device=device, **d["cfg"])
        m.net.load_state_dict(d["state"])
        m.mu, m.sd = d["mu"], d["sd"]
        return m


def _GRUNet(n_in: int, n_out: int, horizon: int, hidden: int, layers: int):
    import torch

    class Net(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.hidden, self.layers = hidden, layers
            self.gru = torch.nn.GRU(n_in, hidden, num_layers=layers, batch_first=True)
            self.head = torch.nn.Linear(hidden, horizon * n_out)

        def forward(self, x):
            _, h = self.gru(x)
            return self.head(h[-1]).view(-1, horizon, n_out), h

    return Net()


def rmse_vs_persistence(model: Forecaster, X: np.ndarray, t: np.ndarray, stride: int = 1) -> tuple[np.ndarray, np.ndarray]:
    """Per-horizon-step RMSE (averaged over state dims) of ``model`` and of persistence."""
    L, H = model.lookback, model.horizon
    em, ep = [], []
    for i in range(L, len(X) - H, stride):
        f = model.predict(X[i - L : i], t[i - 1])
        y = X[i : i + H]
        em.append((f - y) ** 2)
        ep.append((X[i - 1] - y) ** 2)
    return np.sqrt(np.mean(em, axis=(0, 2))), np.sqrt(np.mean(ep, axis=(0, 2)))
