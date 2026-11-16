"""Closed-loop comparison on the simulation twin: rule baseline vs MPC variants.

    python examples/closed_loop.py [--hours 48] [--policies rule,mpc_persistence] [--out results/A7]

Same twin, seed, demand pattern (jitter on) and TOU tariff for every policy. Reports energy
cost, heater energy in peak hours, and comfort on both tanks: K*h and worst excursion above
the cold limit (12 degC), below the cold minimum (5 degC) and above the hot cap (55 degC).
Writes <out>.json and <out>.png.

Policies: rule (thermostat, reacts every 5 s window), mpc_persistence (MPC every 300 s,
demand forecast = persistence), mpc_gru (MPC + saved GRU demand forecast, models/gru_demand_v0;
--retrain trains a fresh one first). TRACK: the twin (emulated cooling, pump_2 = demand), NOT rig_model.py.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np

from edge_ai.config import DEFAULT_SITE as SITE
from edge_ai.data.demand_pattern import DemandConfig
from edge_ai.mpc import HeatMPC
from edge_ai.sim import Duties, RuleController, Twin, TwinConfig
from edge_ai.state import ThreeStageState

DT = 5.0  # s, one ESP32 window
STEP = SITE.decision_period_s
PEAK = (10.0, 16.0)
SEED = 5
COLD_HI, COLD_LO, HOT_HI = SITE.tank_cold.use.hi, SITE.tank_cold.safety.lo, SITE.hot_plan_max_C


def price_at(hours):
    hours = np.asarray(hours) % 24
    return np.where((hours >= PEAK[0]) & (hours < PEAK[1]), 0.5, 0.1)


def electric_w(tw: Twin) -> float:
    s, d = SITE, tw.duties
    peltier = s.chiller.P_nominal * d.chiller if tw.chiller_on else 0.0
    return tw.P_heater + s.pump_1.P_nominal * d.pump_1 + peltier


def make_forecaster(policy: str):
    if policy == "mpc_gru":
        from edge_ai.forecast import DemandGRU  # models/gru_demand_v0 (tools/train_gru.py demand)

        return DemandGRU()
    return None


def run(policy: str, hours: float, spinup_h: float = 3.0) -> dict:
    # demand seed 5: the GRU was trained on demand seed 0, so these days are unseen (no leakage)
    tw = Twin(SITE, TwinConfig(seed=SEED, demand=DemandConfig(seed=SEED, jitter=True)), T0=[45.0] * SITE.n_hot + [12.0])
    st = ThreeStageState(SITE, forecaster=make_forecaster(policy))
    mpc, rule = HeatMPC(SITE), RuleController(seed=SEED)
    H = mpc.cfg.horizon
    duties, prev_P, prev_Q = Duties(), 0.0, 0.0
    acc = dict(cost=0.0, heater_kwh_peak=0.0, cold_Kh_above=0.0, cold_worst_above=0.0, cold_Kh_below=0.0,
               cold_worst_below=0.0, hot_Kh_above=0.0, hot_worst_above=0.0, chiller_h=0.0)
    solve_t, fallbacks, flow_src = [], 0, {}
    trace = []
    every = int(STEP / DT)
    for k in range(int(hours * 3600 / DT)):
        h = tw.hour()
        if policy == "rule":
            duties = rule(SITE, st.kf.temps if st.kf.initialized else tw.T, tw.t)
        elif k % every == 0:
            r = mpc.solve(st.mpc_inputs(price=price_at(h + STEP / 3600 * np.arange(H)),
                                        prev_P_heater=prev_P, prev_Q_drive=prev_Q))
            solve_t.append(r.solve_time_s)
            fallbacks += not r.ok
            d = r.duties
            duties = Duties(heater=d[SITE.heater.machine_id], pump_1=d[SITE.pump_1.machine_id],
                            chiller=d[SITE.chiller.machine_id])
            prev_P, prev_Q = float(r.P_heater[0]), float(r.Q_drive[0])
        tel = tw.step(duties, DT)
        ks = st.update(tel, tw.t)
        if ks is not None:
            flow_src[ks.flow_source] = flow_src.get(ks.flow_source, 0) + 1
        acc["cost"] += float(price_at(h)) * electric_w(tw) * DT / 3.6e6
        acc["chiller_h"] += tw.chiller_on * DT / 3600
        if PEAK[0] <= h < PEAK[1]:
            acc["heater_kwh_peak"] += tw.P_heater * DT / 3.6e6
        if tw.t > spinup_h * 3600:
            Tc, Th = tw.T[-1], tw.T[: SITE.n_hot].max()
            for key, exc in (("cold_%s_above", Tc - COLD_HI), ("cold_%s_below", COLD_LO - Tc), ("hot_%s_above", Th - HOT_HI)):
                if exc > 0:
                    acc[key % "Kh"] += exc * DT / 3600
                    acc[key % "worst"] = max(acc[key % "worst"], exc)
        if k % 12 == 0:
            trace.append([tw.t / 3600, *tw.T, tw.d_cold, float(st.kf.cold_load), tw.P_heater, tw.Q_drive])
    th = st.theta
    n = sum(flow_src.values())
    return dict(policy=policy, hours=hours, **{k: round(v, 4) for k, v in acc.items()},
                mean_solve_s=round(float(np.mean(solve_t)), 3) if solve_t else 0.0, mpc_fallbacks=fallbacks,
                flow_source_share={k: round(v / n, 3) for k, v in flow_src.items()},
                theta={"UA_hot": round(th.UA_hot, 3), "UA_cold": round(th.UA_cold, 3), "COP": th.COP},
                trace=trace)


def plot(results: list[dict], path: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(3, 1, figsize=(11, 9), sharex=True)
    nh = SITE.n_hot
    for r in results:
        tr = np.array(r["trace"])
        ax[0].plot(tr[:, 0], tr[:, 1 + nh], lw=1, label=r["policy"])  # cold tank
        ax[1].plot(tr[:, 0], tr[:, 1:1 + nh].max(1), lw=1, label=r["policy"])  # hottest hot layer
    tr = np.array(results[0]["trace"])
    ax[2].plot(tr[:, 0], tr[:, 2 + nh], "k", lw=1, label="cold demand (true)")
    for r in results:
        t2 = np.array(r["trace"])
        ax[2].plot(t2[:, 0], t2[:, 3 + nh], lw=0.8, alpha=0.8, label=f"d_cold KF ({r['policy']})")
    ax[0].axhline(COLD_HI, color="r", ls="--", lw=0.8)
    ax[0].axhline(COLD_HI - 1.5, color="r", ls=":", lw=0.8)
    ax[0].set_ylabel("T_cold (°C)")
    ax[1].axhline(HOT_HI, color="r", ls="--", lw=0.8)
    ax[1].set_ylabel("max hot layer (°C)")
    ax[2].set_ylabel("cold load (W)")
    ax[2].set_xlabel("time (h)")
    for a in ax:
        a.legend(fontsize=7, loc="upper right")
        a.grid(alpha=0.3)
        for d in range(int(tr[-1, 0] // 24) + 1):
            a.axvspan(24 * d + PEAK[0], 24 * d + PEAK[1], color="orange", alpha=0.08)
    fig.suptitle("Closed loop on the twin (jittered demand, peak tariff shaded)")
    fig.tight_layout()
    fig.savefig(path, dpi=110)


def table(results: list[dict]) -> str:
    base = next((r for r in results if r["policy"] == "rule"), None)
    rows = ["| Policy | Cost | Heater kWh in peak | Cold K·h > 12 °C | Cold worst | Cold K·h < 5 °C | Hot K·h > 55 °C | Hot worst | Solve |",
            "|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        rel = f" ({100 * (r['cost'] / base['cost'] - 1):+.1f} %)" if base and r is not base else ""
        rows.append(f"| {r['policy']} | {r['cost']:.4f}{rel} | {r['heater_kwh_peak']:.3f} | {r['cold_Kh_above']:.3f} | "
                    f"+{r['cold_worst_above']:.2f} K | {r['cold_Kh_below']:.3f} | {r['hot_Kh_above']:.3f} | "
                    f"+{r['hot_worst_above']:.2f} K | {r['mean_solve_s']:.2f} s |")
    return "\n".join(rows)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=float, default=48)
    ap.add_argument("--policies", default="rule,mpc_persistence")
    ap.add_argument("--out", default="results/closed_loop")
    ap.add_argument("--retrain", action="store_true", help="retrain models/gru_demand_v0 first (fixed seed)")
    a = ap.parse_args()
    if a.retrain:
        import sys

        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
        import train_gru

        train_gru.main(["demand"])
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    results = []
    for pol in a.policies.split(","):
        t0 = time.time()
        r = run(pol, a.hours)
        print(f"{pol}: done in {time.time() - t0:.0f} s  flow sources {r['flow_source_share']}  "
              f"fallbacks {r['mpc_fallbacks']}  theta {r['theta']}", flush=True)
        results.append(r)
    print(table(results))
    out.with_suffix(".json").write_text(json.dumps([{k: v for k, v in r.items() if k != "trace"} for r in results], indent=1))
    plot(results, out.with_suffix(".png"))
    print("wrote", out.with_suffix(".json"), out.with_suffix(".png"))
