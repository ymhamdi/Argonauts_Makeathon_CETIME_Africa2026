"""Train and benchmark the Stage 3 GRU (B3-B5). Fixed seeds; reruns give the same numbers.

    python tools/train_gru.py ambient [--days 30]   # -> models/gru_v0        (stack planner)
    python tools/train_gru.py demand  [--days 30]   # -> models/gru_demand_v0 (twin MPC)

ambient: Mayssam's PlantSim (rig_model.py, needs STACK_ROOT) under the fixed demo plan,
    through Youssef's Stage 1 (RigEstimator). Series: (T_amb site1, T_amb site2) as Stage 1
    sees them at each 300 s decision. This is the only exogenous input of the stack
    simulator, and what the stack MPC takes over its horizon. Tank states are NOT a target:
    they follow the controller, so a forecast learned under one policy says nothing about the
    MPC's own (the MPC predicts them with its physics model).
demand: the twin (edge_ai.sim, emulated cooling) driven by data/demand_pattern.py with
    jitter, through Stage 1 (TankKalmanFilter's d_cold), 300 s means. Scored against the
    TRUE demand. Not used by the stack (pump_2 has no thermal effect in rig_model.py).

Split by time: first 2/3 of the days train, next 1/6 validation (early-stopping view
only), last 1/6 test (held out, scored once). Baselines on the same forecast origins:
persistence and seasonal naive (same time yesterday).
"""

from __future__ import annotations

import argparse
import calendar
import json
import random
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from edge_ai.forecast import MODELS_DIR, benchmark, param_count, save_model  # noqa: E402
from edge_ai.gru import GRUForecaster  # noqa: E402

STEP = 300.0
DAY = int(86400 / STEP)
T0 = calendar.timegm((2026, 11, 16, 0, 0, 0))


def ambient_series(days: float, seed: int):
    from edge_ai.estimator import RigEstimator
    from edge_ai.harness import _import_plantsim
    from edge_ai.rig import RigSpec, RigTheta

    PlantSim, DEMO = _import_plantsim()
    spec = RigSpec.from_contract()
    plant = PlantSim(None, random.Random(seed), T0, plan=None, warm=True)
    est = RigEstimator(spec, RigTheta.from_spec(spec))
    t, X, ts = T0, [], []
    for k in range(int(days * 86400 / 5)):
        if k % 12 == 0:  # keeper-like keep-alive of the fixed plan
            for m, v in DEMO.items():
                plant.setpoint(m, v, t, 60)
        t += 5
        est.update(plant.window(t), t)
        if (t - T0) % STEP == 0:
            X.append([est.last.get("Ta1", np.nan), est.last.get("Ta2", np.nan)])
            ts.append(float(t))
    X = np.asarray(X, float)
    for j in range(X.shape[1]):  # hold the last valid value over dropouts
        for i in range(1, len(X)):
            if not np.isfinite(X[i, j]):
                X[i, j] = X[i - 1, j]
    return X, np.asarray(ts), None, ["T_amb_site1", "T_amb_site2"]


def demand_series(days: float, seed: int):
    from edge_ai.config import DEFAULT_SITE, Measurement
    from edge_ai.data.demand_pattern import DemandConfig
    from edge_ai.kalman import TankKalmanFilter
    from edge_ai.sim import RuleController, Twin, TwinConfig

    site, dt = DEFAULT_SITE, 60.0
    tw = Twin(site, TwinConfig(seed=seed, demand=DemandConfig(seed=seed, jitter=True)))
    ctl = RuleController(seed=seed)
    kf = TankKalmanFilter(site, tw.theta_true())
    k_per = int(STEP / dt)
    est, true, ts, acc_e, acc_t = [], [], [], [], []
    for k in range(int(days * 86400 / dt)):
        tel = tw.step(ctl(site, kf.temps if kf.initialized else tw.T, tw.t), dt)
        kf.step(Measurement.from_telemetry(site, tel), dt if kf.initialized else 0.0)
        acc_e.append(kf.cold_load)
        acc_t.append(tw.d_cold)
        if (k + 1) % k_per == 0:
            est.append([np.mean(acc_e)])
            true.append([np.mean(acc_t)])
            ts.append(tw.t)
            acc_e, acc_t = [], []
    return np.asarray(est), np.asarray(ts) + T0, np.asarray(true), ["cold_demand_W"]


def plot(path: Path, model, X, t, Y, names, i0: int, H: int, lookback: int, res: dict, title: str) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(1 + len(names), 1, figsize=(11, 3 + 2.6 * len(names)))
    steps = (np.arange(H) + 1) * STEP / 3600
    for k, lab in (("gru", "GRU"), ("persistence", "persistence"), ("seasonal_naive", "seasonal naive")):
        ax[0].plot(steps, res[k]["rmse_per_step"], marker=".", label=f"{lab} (RMSE {res[k]['rmse']:.3f})")
    ax[0].set_xlabel("lead time (h)")
    ax[0].set_ylabel("RMSE, held-out days")
    ax[0].legend(fontsize=8)
    ax[0].grid(alpha=0.3)
    span = slice(i0, i0 + DAY)
    th = (t[span] - t[i0]) / 3600
    origins = range(i0 + lookback, i0 + DAY - H, 2 * H // 3 or 1)
    for c, nm in enumerate(names):
        a = ax[1 + c]
        a.plot(th, Y[span, c], "k", lw=1, label="actual")
        for j, i in enumerate(origins):
            f = model.predict(X[i - lookback : i], t[i - 1])[:, c]
            tt = (t[i : i + H] - t[i0]) / 3600
            a.plot(tt, f, color="C0", lw=1, label="GRU" if j == 0 else None)
            a.plot(tt, X[i - DAY : i - DAY + H, c], color="C2", lw=0.8, ls="--", label="seasonal naive" if j == 0 else None)
        a.set_ylabel(nm)
        a.legend(fontsize=7, loc="upper right")
        a.grid(alpha=0.3)
    ax[-1].set_xlabel("first held-out day (h)")
    fig.suptitle(title)
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def main(argv=None) -> dict:
    ap = argparse.ArgumentParser()
    ap.add_argument("target", choices=("ambient", "demand"))
    ap.add_argument("--days", type=float, default=30)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--hidden", type=int, default=32)
    ap.add_argument("--epochs", type=int, default=40)
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    H = 36 if a.target == "ambient" else 24  # = horizon of the MPC that uses it (3 h rig MPC, 2 h twin MPC)
    L = 24  # 2 h of history
    out = Path(a.out or MODELS_DIR / ("gru_v0" if a.target == "ambient" else "gru_demand_v0"))
    t_start = time.time()
    X, t, Y, names = (ambient_series if a.target == "ambient" else demand_series)(a.days, a.seed)
    Y = X if Y is None else Y
    n = len(X)
    n_tr, n_va = int(n * 2 / 3), int(n / 6)
    gen_s = time.time() - t_start
    g = GRUForecaster(n_state=X.shape[1], step_s=STEP, horizon=H, lookback=L, hidden=a.hidden, seed=a.seed)
    hist = g.fit([(X[: n_tr + n_va], t[: n_tr + n_va])], epochs=a.epochs, val_frac=n_va / (n_tr + n_va))
    res = benchmark(g, X, t, n_tr + n_va, n, H, DAY, L, target=Y)
    res["channels"] = names
    res["params"] = param_count(g)
    res["split_days"] = {"train": n_tr / DAY, "val": n_va / DAY, "test": (n - n_tr - n_va) / DAY}
    res["final_loss"] = {"train": hist["train"][-1], "val": hist["val"][-1]}
    train_cfg = {"target": a.target, "days": a.days, "seed": a.seed, "epochs": a.epochs, "lr": 3e-3, "batch": 128,
                 "step_s": STEP, "lookback": L, "horizon": H, "split": "time-based: train 2/3, val 1/6, test 1/6",
                 "data": ("PlantSim (security/tools/sim_nodes.py, rig_model.py, unmodified) fixed demo plan, "
                          "RigEstimator last ambients at each 300 s decision" if a.target == "ambient" else
                          "edge_ai.sim.Twin + RuleController, DemandConfig(jitter=True), TankKalmanFilter d_cold, "
                          "300 s means; scored vs true demand"),
                 "data_gen_s": round(gen_s, 1)}
    save_model(g, out, train_cfg, res)
    plot(out / "benchmark.png", g, X, t, Y, names, n_tr + n_va, H, L, res,
         f"GRU {a.target} forecast vs baselines, held-out days ({res['params']} params)")
    print(json.dumps({k: v for k, v in res.items() if k not in ("gru", "persistence", "seasonal_naive")}, indent=1))
    for k in ("gru", "persistence", "seasonal_naive"):
        print(f"{k:15s} RMSE {res[k]['rmse']:.4f}  per channel {res[k]['rmse_per_channel']}")
    print("saved", out)
    return res


if __name__ == "__main__":
    main()
