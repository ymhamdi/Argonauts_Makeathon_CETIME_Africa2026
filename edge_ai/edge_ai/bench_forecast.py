"""Stage 3 benchmark (edge_ai.forecast), time-based split, on two series:

1. the planner's real input: the two room temperatures as the stack signs them, from Mayssam's
   PlantSim (verified-window values, 5 s, averaged to the MPC's 300 s step), horizons 3 h and
   24 h, period 2 h (rig_model.AMB_PERIOD: the simulator's room cycle; a real room: 24 h);
2. a SYNTHETIC heat / cold demand (edge_ai.forecast.synthetic_demand; the rig has no demand
   signal), 24 h horizon, period 1 day.

    python -m edge_ai.bench_forecast --out edge_ai/results/<date>_forecast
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

from .forecast import METHODS, benchmark, synthetic_demand
from .harness import _import_plantsim, provenance

T0 = calendar.timegm((2026, 11, 16, 0, 0, 0))


def plantsim_ambients(days: float, seed: int = 7, step_s: float = 300.0) -> np.ndarray:
    PlantSim, DEMO_PLAN = _import_plantsim()
    plant = PlantSim(None, random.Random(seed), T0, plan=DEMO_PLAN, warm=True)
    n = int(days * 86400 / step_s)
    per = int(step_s // 5)
    X = np.zeros((n, 2))
    t = T0
    for i in range(n):
        acc = np.zeros(2)
        for _ in range(per):
            t += 5
            w = plant.window(t)
            acc += (w["ambient_1"]["T_amb"], w["ambient_2"]["T_amb"])
        X[i] = acc / per
    return X


def table(name: str, r: dict, unit: str) -> list[str]:
    lines = [f"### {name}", "",
             f"{r['n_steps']} steps of {r['step_s']:g} s; train = first {r['train_steps']} steps, "
             f"test = {r['test_origins']} forecast origins after them; horizon {r['horizon_steps']} steps "
             f"({r['horizon_steps'] * r['step_s'] / 3600:g} h); period {r['period_s'] / 3600:g} h; "
             f"phi (seasonal_damped, fitted on train) {r['phi']:g}.", "",
             f"| Method | RMSE ({unit}) | MAE ({unit}) | RMSE per channel | RMSE 1 step / mid / last | Skill vs persistence |",
             "|---|---|---|---|---|---|"]
    H = r["horizon_steps"]
    for m in METHODS:
        x = r[m]
        ps = x["rmse_per_step"]
        lines.append(f"| {m}{' (best)' if m == r['best'] else ''} | {x['rmse']:.3f} | {x['mae']:.3f} | "
                     f"{' / '.join(f'{v:.3f}' for v in x['rmse_per_channel'])} | "
                     f"{ps[0]:.3f} / {ps[H // 2]:.3f} / {ps[-1]:.3f} | "
                     f"{x.get('skill_vs_persistence', 0.0):+.1%} |")
    return lines + [""]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days-ambient", type=float, default=7.0)
    ap.add_argument("--days-demand", type=int, default=28)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    t = time.perf_counter()
    amb = plantsim_ambients(a.days_ambient)
    res = {"provenance": provenance(), "command": "python -m edge_ai.bench_forecast " + " ".join(sys.argv[1:]),
           "ambient_3h": benchmark(amb, 300.0, 36, 7200.0, channels=["T_amb site1", "T_amb site2"]),
           "ambient_24h": benchmark(amb, 300.0, 288, 7200.0, channels=["T_amb site1", "T_amb site2"])}
    _, dem = synthetic_demand(a.days_demand, 300.0, seed=1)
    res["demand_24h_synthetic"] = benchmark(dem, 300.0, 288, 86400.0, origin_every=12,
                                            channels=["heat (W)", "cold (W)"])
    (out / "forecast_benchmark.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
    lines = ["# Stage 3 forecast benchmark", "",
             f"`{res['command']}`, branch head `{res['provenance']['head_commit'][:7]}`, "
             f"{time.perf_counter() - t:.0f} s. Time-based split (never shuffled), errors on the test part only.", "",
             "## 1. The planner's input: room temperatures (PlantSim, as signed)", "",
             "PlantSim's room temperature is a 2 h sinusoid of +-0.6 K plus DS18B20-class noise: a seasonal "
             "method with that period should reach the noise floor, persistence cannot. On the real rig the "
             "period is one day (planner.json `forecaster_period_s` 86400).", ""]
    lines += table("Horizon 3 h (the deployed MPC horizon)", res["ambient_3h"], "K")
    lines += table("Horizon 24 h (N = 288)", res["ambient_24h"], "K")
    lines += ["## 2. SYNTHETIC heat / cold demand (no demand signal exists on the rig)", "",
              "Daily windows with day-to-day jitter of start (+-45 min), amplitude (+-20 %) and duration (+-1 h), "
              "a weekly swing and noise (edge_ai.forecast.synthetic_demand, the concept of Haffouz's "
              "docs/demand_pattern.md). Seasonal naive is the bar a learned demand model must clear.", ""]
    lines += table("Horizon 24 h, 28 days (train 19.6 d, test 8.4 d)", res["demand_24h_synthetic"], "W")
    (out / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
