"""Train the Stage 3 GRU forecaster, on the GPU when there is one.

Data: the stack's rig model (security/tools/rig_model.py) run under on/off thermostats
(heater on T_top, Peltier on T_cold), with rig_model's ambient drift. This is SIMULATOR
data, not rig data: the checkpoint shows the pipeline works and trains on the GPU, it is
not evidence about the physical rig. The planner still runs on persistence
(``make_forecaster("gru")`` refuses) until the GRU is wired into Stage 3 and trained on
recorded telemetry.

    python -m edge_ai.train_gru --days 24 --epochs 40 --device cuda --out edge_ai/data/gru.pt
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

from .rig import EDGE_ROOT, RigSpec, rig_module

STEP_S = 900.0


def rig_series(days: float, seed: int, dt: float = 10.0, every: float = 60.0, step_s: float = STEP_S):
    """rig_model.Rig under thermostats: states [hot layers top -> bottom, T_cold] sampled every
    ``every`` s and averaged to ``step_s``. Returns (X [n, n_layers + 1], t [n])."""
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
                         "pump_2": 0.6}, site_hot=spec.site_hot, site_cold=spec.site_cold)
        if k % rec == rec - 1:
            rows.append([*reversed(rig.T), rig.T_cold])
            ts.append(t + dt)
    X, t = np.asarray(rows), np.asarray(ts)
    m = int(step_s / every)
    nn = len(t) // m
    return X[: nn * m].reshape(nn, m, -1).mean(1), t[m - 1 :: m][:nn]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=float, default=24.0, help="days of simulated training data")
    ap.add_argument("--test-days", type=float, default=3.0, help="held-out days (other seed)")
    ap.add_argument("--epochs", type=int, default=40)
    ap.add_argument("--batch", type=int, default=128)
    ap.add_argument("--hidden", type=int, default=32)
    ap.add_argument("--horizon", type=int, default=8, help="forecast steps of 15 min")
    ap.add_argument("--lookback", type=int, default=16)
    ap.add_argument("--device", default="auto", help="auto | cuda | cuda:N | cpu (cuda never falls back)")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", default=str(EDGE_ROOT / "data" / "gru.pt"))
    a = ap.parse_args(argv)

    import torch

    from .gru import GRUForecaster, resolve_device, rmse_vs_persistence

    dev = resolve_device(a.device)
    gpu = torch.cuda.get_device_name(dev) if dev.type == "cuda" else None
    print(f"torch {torch.__version__} (CUDA {torch.version.cuda}), device {dev}" + (f" = {gpu}" if gpu else ""),
          flush=True)
    t_start = time.perf_counter()
    X, t = rig_series(a.days, a.seed)
    Xte, tte = rig_series(a.test_days, a.seed + 7)
    t_data = time.perf_counter() - t_start
    print(f"data: {len(X)} train / {len(Xte)} test steps of {STEP_S:g} s from rig_model ({t_data:.0f} s)", flush=True)
    g = GRUForecaster(n_state=X.shape[1], step_s=STEP_S, horizon=a.horizon, lookback=a.lookback, hidden=a.hidden,
                      seed=a.seed, device=a.device)
    t0 = time.perf_counter()
    hist = g.fit([(X, t)], epochs=a.epochs, batch=a.batch, verbose=True)
    if dev.type == "cuda":
        torch.cuda.synchronize(dev)
    t_fit = time.perf_counter() - t0
    m, p = rmse_vs_persistence(g, Xte, tte, stride=2)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    g.save(str(out))
    report = {
        "data": "SIMULATOR (rig_model thermostat runs), not rig telemetry",
        "device": str(dev), "gpu": gpu, "torch": torch.__version__, "cuda": torch.version.cuda,
        "train_steps": int(len(X)), "test_steps": int(len(Xte)), "epochs": a.epochs, "fit_s": round(t_fit, 2),
        "val_loss_first_last": [hist["val"][0], hist["val"][-1]],
        "rmse_K_per_step_gru": [round(float(v), 4) for v in m],
        "rmse_K_per_step_persistence": [round(float(v), 4) for v in p],
        "checkpoint": str(out),
    }
    out.with_suffix(".json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
