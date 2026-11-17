"""Track 1 validation: "PlantSim in-process".

Drives Mayssam's simulator (``PlantSim`` from security/tools/sim_nodes.py, imported
unmodified from the stack) with either the fixed demo plan (what scripts/demo_planner.py
sends) or the MPC planner, from the same start state, seed, ambient and time step.

What PlantSim includes (checked in the code): the rig physics at 1 s steps
(rig_model.Rig.step), the STM32 clipping to [0, 1] (Stm32.setpoint), the
boot_safe -> remote -> local_fallback timeout (Stm32.update) and every interlock
(Stm32.applied). The planner's own model is the same rig_model.Rig (edge_ai.rig).
What it does NOT include, emulated here by ``KeeperEmulation`` (LABELLED, outside
PlantSim, after docs/models.md section 1 and docs/dashboard-api.md section 10): the
setpoint keeper -- it validates each request (actuator, 0..1, ttl <= 900 s), re-sends the
current setpoint every 10 s with ttl_s 60, and stops at the request's ttl (at most 15 min
after the planner's last request).

    python -m edge_ai.harness --hours 24 --out edge_ai/results/2026-11-16
"""

from __future__ import annotations

import argparse
import calendar
import csv
import json
import math
import os
import random
import subprocess
import sys
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Optional

import numpy as np

from .planner_core import Planner
from .rig import CONFIG_DIR, REPO_ROOT, RigSpec, RigTheta, load_json
from .rig_mpc import Bands
from .tariff import Tariff

TRACK = "PlantSim in-process"
WINDOW_S = 5
# the stack the simulator files are compared with: contract v4 lives on mayssam/integration
# (main still has v3 until the integration PR); override with ARGONAUTS_STACK_REF
STACK_REF = os.environ.get("ARGONAUTS_STACK_REF", "origin/mayssam/integration")
SIM_FILES = ("security/tools/sim_nodes.py", "security/tools/rig_model.py")


def _import_plantsim():
    for p in (REPO_ROOT / "security", REPO_ROOT / "security" / "tools"):
        if str(p) not in sys.path:
            sys.path.insert(0, str(p))
    from sim_nodes import PlantSim  # noqa: E402 - the stack's simulator, unmodified
    from rig_model import DEMO_PLAN  # noqa: E402
    return PlantSim, DEMO_PLAN


# ---------------------------------------------------------------------------- keeper
@dataclass
class KeeperEmulation:
    """EMULATION of the setpoint keeper (docs/models.md s1, docs/dashboard-api.md s10)."""

    actuators: tuple[str, ...]
    keepalive_s: float = 10.0
    setpoint_ttl_s: float = 60.0
    max_ttl_s: float = 900.0
    current: dict[str, dict[str, float]] = field(default_factory=dict)
    rejected: int = 0

    def request(self, machine: str, value: float, ttl_s: float, t: float) -> dict:
        if machine not in self.actuators:
            self.rejected += 1
            return {"ok": False, "reason": "not_an_actuator"}
        if not isinstance(value, (int, float)) or not math.isfinite(value) or not 0.0 <= value <= 1.0:
            self.rejected += 1
            return {"ok": False, "reason": "out_of_range"}
        if not 0 < ttl_s <= self.max_ttl_s:
            self.rejected += 1
            return {"ok": False, "reason": "bad_ttl"}
        prev = self.current.get(machine)
        changed = prev is None or prev["value"] != value
        self.current[machine] = {"value": float(value), "valid_until": t + ttl_s,
                                 "last_sent": -math.inf if changed else prev["last_sent"]}
        return {"ok": True, "valid_until": t + ttl_s}

    def tick(self, t: float, plant) -> None:
        for m, s in self.current.items():
            if t <= s["valid_until"] and t - s["last_sent"] >= self.keepalive_s - 1e-9:
                # the keeper mirrors each setpoint to the twin of that machine (docs/models.md s1)
                for target in (m, *plant.twins_of.get(m, ())):
                    plant.setpoint(target, s["value"], t, ttl_s=self.setpoint_ttl_s)
                s["last_sent"] = t


# ---------------------------------------------------------------------------- run
def _git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, timeout=20).stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


def provenance() -> dict:
    stack = _git("rev-parse", STACK_REF)
    try:
        same = subprocess.run(["git", "diff", "--quiet", STACK_REF, "--", *SIM_FILES], cwd=REPO_ROOT,
                              timeout=20).returncode == 0
    except Exception:  # noqa: BLE001
        same = False
    return {"track": TRACK, "stack_ref": STACK_REF, "stack_commit": stack, "head_commit": _git("rev-parse", "HEAD"),
            "plantsim_files_identical_to_stack": bool(same), "plantsim_files": list(SIM_FILES),
            "keeper": "EMULATED outside PlantSim (edge_ai.harness.KeeperEmulation)"}


def run(policy: str, hours: float, seed: int, t0: int, tariff: Tariff, flat: Tariff, theta_scale: float = 1.0,
        cfg_over: Optional[dict] = None, every_csv_s: int = 60, fouling: Optional[dict] = None) -> dict:
    """fouling = {"pct", "start_h", "ramp_h"}: INJECTED fault for the descaling test, the plant's true
    UA_drive falls linearly by pct % from start_h over ramp_h (PlantSim's own code is not modified:
    its frozen RigParams is replaced between windows)."""
    PlantSim, DEMO_PLAN = _import_plantsim()
    spec = RigSpec.from_contract()
    cfg = dict(load_json(CONFIG_DIR / "planner.json"))
    cfg.update(cfg_over or {})
    bands = Bands.from_config(spec, cfg)
    plant = PlantSim(None, random.Random(seed), t0, plan=None, warm=True)
    keeper = KeeperEmulation(spec.actuators)
    prior = RigTheta.from_spec(spec, scale=theta_scale)
    planner = Planner(spec, cfg, tariff, prior=prior)
    period = planner.period_s
    ttl = spec.setpoint_request_stale_s
    vals = plant.window(t0)
    planner.ingest(vals, t0)
    t = t0
    end = t0 + int(hours * 3600)
    m = {"time_s": 0.0, "in_band_s": {"hot": 0.0, "cold": 0.0, "both": 0.0},
         "max_violation_K": {"hot_hi": 0.0, "hot_lo": 0.0, "cold_hi": 0.0, "cold_lo": 0.0},
         "T_top_max": -math.inf, "above_T_max_mpc_s": 0.0,
         "energy_Wh": {a: 0.0 for a in spec.actuators}, "cost": {"tariff": 0.0, "flat": 0.0},
         "Q_cold_emulated_Wh": 0.0, "Q_drive_true_Wh": 0.0, "duty_sum": {a: 0.0 for a in spec.actuators},
         "duty_min": {a: 1.0 for a in spec.actuators}, "duty_max": {a: 0.0 for a in spec.actuators},
         "interlock_windows": {"heater_inhibit": 0, "chiller_inhibit": 0, "ksd301_open": 0},
         "mode_windows": {}, "decisions": 0, "decision_failures": 0, "solve_s": [], "slack_K_max": {},
         "rules": {"cutoff_forced_heater_off": 0, "chiller_gated_step0": 0, "above_ceiling_heater_off": 0}, "keeper_rejected": 0}
    m["alerts"] = []
    ua0 = plant.rig.p.UA_drive
    rows = []
    stm = plant.stm
    dev_hot, dev_cold = plant.board_of[spec.heater], plant.board_of[spec.chiller]
    while t < end:
        if (t - t0) % period == 0:
            if policy == "fixed":
                plan = dict(DEMO_PLAN)
            else:
                d = planner.decide(t)
                if d is None:
                    m["decision_failures"] += 1
                    plan = None
                else:
                    plan = d.duties
                    m["solve_s"].append(d.plan.solve_time_s)
                    for k, v in d.plan.slack_K.items():
                        m["slack_K_max"][k] = max(m["slack_K_max"].get(k, 0.0), v)
                    for k, v in d.plan.rules.items():
                        m["rules"][k] += int(bool(v))
            m["decisions"] += 1
            if plan:
                for mach, v in plan.items():
                    keeper.request(mach, float(v), ttl, t)
        keeper.tick(t, plant)
        if fouling:
            x = min(max((t - t0 - fouling["start_h"] * 3600) / (fouling["ramp_h"] * 3600), 0.0), 1.0)
            plant.rig.p = replace(plant.rig.p, UA_drive=ua0 * (1.0 - fouling["pct"] / 100.0 * x))
        e0 = dict(plant.energy)
        vals = plant.window(t + WINDOW_S)
        t += WINDOW_S
        planner.ingest(vals, t)
        for a in planner.pop_alerts():
            m["alerts"].append({"h": round((t - t0) / 3600, 2), "state": a["state"], "drop_pct": a["drop_pct"],
                                "true_drop_pct": round(100 * (1 - plant.rig.p.UA_drive / ua0), 1),
                                "slope_ci95": a["slope_ci95"]})
        # ---- ground truth from the plant
        e1 = plant.energy
        dJ = lambda k: e1.get(k, 0.0) - e0.get(k, 0.0)  # noqa: E731
        T = [*reversed(plant.rig.T), plant.rig.T_cold]  # rig_model order is bottom -> top
        hot_ok = bands.hot_lo <= T[0] <= bands.hot_hi
        cold_ok = bands.cold_lo <= T[-1] <= bands.cold_hi
        m["T_top_max"] = max(m["T_top_max"], T[0])
        m["above_T_max_mpc_s"] += WINDOW_S * (T[0] > bands.hot_hi)
        m["time_s"] += WINDOW_S
        m["in_band_s"]["hot"] += WINDOW_S * hot_ok
        m["in_band_s"]["cold"] += WINDOW_S * cold_ok
        m["in_band_s"]["both"] += WINDOW_S * (hot_ok and cold_ok)
        mv = m["max_violation_K"]
        mv["hot_hi"] = max(mv["hot_hi"], T[0] - bands.hot_hi)
        mv["hot_lo"] = max(mv["hot_lo"], bands.hot_lo - T[0])
        mv["cold_hi"] = max(mv["cold_hi"], T[-1] - bands.cold_hi)
        mv["cold_lo"] = max(mv["cold_lo"], bands.cold_lo - T[-1])
        p_pump = lambda mach: float(vals.get(mach, {}).get(spec.names[f"P_pump:{mach}"][1]) or 0.0)  # noqa: E731
        wh = {spec.heater: dJ("P_heater") / 3600.0, spec.chiller: dJ("P_peltier") / 3600.0,
              spec.pump_hot: p_pump(spec.pump_hot) * WINDOW_S / 3600.0,
              spec.pump_cold: p_pump(spec.pump_cold) * WINDOW_S / 3600.0}
        tot_kwh = sum(wh.values()) / 1000.0
        mid = t - WINDOW_S / 2
        m["cost"]["tariff"] += float(tariff.price(mid)) * tot_kwh
        m["cost"]["flat"] += float(flat.price(mid)) * tot_kwh
        for a, v in wh.items():
            m["energy_Wh"][a] += v
        qc = spec.get(vals, "Q_cold")
        m["Q_cold_emulated_Wh"] += (qc if math.isfinite(qc) else 0.0) * WINDOW_S / 3600.0
        m["Q_drive_true_Wh"] += dJ("Q_drive") / 3600.0
        for a in spec.actuators:
            dv = float(plant.duty.get(a, 0.0))
            m["duty_sum"][a] += dv
            m["duty_min"][a] = min(m["duty_min"][a], dv)
            m["duty_max"][a] = max(m["duty_max"][a], dv)
        m["interlock_windows"]["heater_inhibit"] += int(stm[dev_hot].heater_inhibit)
        m["interlock_windows"]["chiller_inhibit"] += int(stm[dev_cold].chiller_inhibit)
        m["interlock_windows"]["ksd301_open"] += int(plant.rig.ksd301_open)
        for dev, mode in plant.modes().items():
            m["mode_windows"].setdefault(dev, {}).setdefault(mode, 0)
            m["mode_windows"][dev][mode] += 1
        if (t - t0) % every_csv_s == 0:
            rows.append({"t": t, **dict(zip((*spec.hot_layers, spec.cold_var), T)),
                         **{f"duty_{a}": float(plant.duty.get(a, 0.0)) for a in spec.actuators},
                         "P_heater_W": dJ("P_heater") / WINDOW_S, "P_peltier_W": dJ("P_peltier") / WINDOW_S,
                         "Q_cold_emulated_W": qc, "price": float(tariff.price(mid)),
                         "mode_hot": plant.modes()[dev_hot], "mode_cold": plant.modes()[dev_cold],
                         "UA_drive_true": plant.rig.p.UA_drive, "UA_drive_est": planner.est.theta.UA_drive})
    m["keeper_rejected"] = keeper.rejected
    n_win = m["time_s"] / WINDOW_S
    m["duty_mean"] = {a: m["duty_sum"].pop(a) / n_win for a in list(m["duty_sum"])}
    del m["duty_sum"]
    m["energy_Wh"]["total"] = sum(v for k, v in m["energy_Wh"].items())
    s = np.asarray(m.pop("solve_s"), float)
    m["solve_time_s"] = ({"median": float(np.median(s)), "p95": float(np.percentile(s, 95)),
                          "max": float(s.max()), "n": int(s.size)} if s.size else
                         {"median": None, "p95": None, "max": None, "n": 0})  # fixed plan: no solver
    m["final_theta"] = planner.est.theta.to_dict()
    m["rls_updates"] = planner.est.n_updates
    return {"policy": policy, "theta_scale": theta_scale, "period_s": period, "metrics": m, "series": rows,
            "bands": bands.__dict__, "horizon_s": float(cfg["horizon_s"]) if policy == "mpc" else None,
            "forecaster": planner.forecaster.name if policy == "mpc" else None}


# ---------------------------------------------------------------------------- report
def _label(r: dict) -> str:
    h = f", H {r['horizon_s'] / 3600:g} h" if r.get("horizon_s") else ""
    h += f", {r['forecaster']}" if r.get("forecaster") not in (None, "persistence") else ""
    return f"{r['policy']}{h}{'' if r['theta_scale'] == 1.0 else f' (priors x{r['theta_scale']:g})'}"


def _fmt_run(r: dict) -> list[str]:
    m = r["metrics"]
    T = m["time_s"]
    e = m["energy_Wh"]
    return [
        f"| {_label(r)} "
        f"| {e['total']:.0f} | {e.get('heater_1', 0):.0f} / {e.get('pump_1', 0):.0f} / {e.get('chiller_1', 0):.0f} / {e.get('pump_2', 0):.0f} "
        f"| {m['cost']['tariff']:.3f} | {m['cost']['flat']:.3f} "
        f"| {100 * m['in_band_s']['hot'] / T:.1f} % / {100 * m['in_band_s']['cold'] / T:.1f} % "
        f"| {max(m['max_violation_K']['hot_hi'], m['max_violation_K']['hot_lo'], 0):.2f} / "
        f"{max(m['max_violation_K']['cold_hi'], m['max_violation_K']['cold_lo'], 0):.2f} "
        f"| {m['T_top_max']:.2f} ({m['above_T_max_mpc_s']:.0f} s above) "
        f"| {m['Q_cold_emulated_Wh']:.0f} |"]


def write_report(out: Path, runs: list[dict], args: argparse.Namespace, tariff: Tariff, flat: Tariff) -> None:
    out.mkdir(parents=True, exist_ok=True)
    prov = provenance()
    summary = {"provenance": prov, "hours": args.hours, "seed": args.seed, "t0": args.t0,
               "t0_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(args.t0)),
               "tariff": tariff.label, "flat_tariff": flat.label,
               "command": "python -m edge_ai.harness " + " ".join(sys.argv[1:]),
               "runs": [{k: v for k, v in r.items() if k != "series"} for r in runs]}
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    for r in runs:
        h = f"_H{r['horizon_s'] / 3600:g}h" if r.get("horizon_s") and args.horizon_h else ""
        name = f"series_{r['policy']}{h}{'' if r['theta_scale'] == 1.0 else f'_x{r['theta_scale']:g}'}.csv"
        with (out / name).open("w", newline="", encoding="utf-8") as f:
            if r["series"]:
                w = csv.DictWriter(f, fieldnames=list(r["series"][0]))
                w.writeheader()
                w.writerows(r["series"])
    lines = [
        f"# Fixed plan vs MPC: {TRACK}", "",
        f"- Track: **{TRACK}**. Simulator: `PlantSim` from `{STACK_REF}` @ `{prov['stack_commit'][:7]}`, "
        f"files identical to the stack: **{prov['plantsim_files_identical_to_stack']}**. "
        f"Branch head `{prov['head_commit'][:7]}`.",
        f"- Keeper: {prov['keeper']}.",
        f"- {args.hours:g} h simulated from {summary['t0_utc']} (t0 = {args.t0}), seed {args.seed}, 1 s physics, "
        f"5 s windows, decisions (MPC and fixed plan alike) every {runs[0]['period_s']:g} s of simulated time "
        f"(contract control.decision_period_s).",
        f"- Tariff: **{tariff.label}**. Flat reference: {flat.label}.",
        f"- Bands: hot T_top {runs[0]['bands']['hot_lo']:g} degC (soft) to {runs[0]['bands']['hot_hi']:g} degC "
        f"(T_max_mpc, HARD: the plan stays under {runs[0]['bands']['hot_ceiling_plan']:g}), "
        f"cold {runs[0]['bands']['cold_lo']:g}-{runs[0]['bands']['cold_hi']:g} degC (soft).",
        "", "| Run | Electricity Wh (total) | heater / pump_1 / chiller / pump_2 Wh | Cost, placeholder tariff | "
        "Cost, flat tariff | Time in band hot / cold | Largest violation hot / cold (K) | Max T_top degC | "
        "Emulated Q_cold Wh (KPI) |",
        "|---|---|---|---|---|---|---|---|---|"]
    for r in runs:
        lines += _fmt_run(r)
    lines += ["", "Pump energies are P_nominal x duty (the contract's estimated `P_pump`); heater and Peltier "
              "energies are PlantSim's true integrals. The emulated Q_cold is COP_used x Q_drive as signed by "
              "node 2's ESP32: a KPI, not optimised, and not cooling.", ""]
    for r in runs:
        mm = r["metrics"]
        lines += [f"## {_label(r)}", "",
                  f"- Duty mean (min-max): " + ", ".join(
                      f"{a} {mm['duty_mean'][a]:.2f} ({mm['duty_min'][a]:.2f}-{mm['duty_max'][a]:.2f})"
                      for a in mm["duty_mean"]),
                  f"- STM32 interlock windows (5 s): {mm['interlock_windows']}",
                  f"- STM32 modes (5 s windows): {mm['mode_windows']}",
                  f"- Decisions {mm['decisions']}, failures {mm['decision_failures']}, keeper rejections "
                  f"{mm['keeper_rejected']}",
                  ("- MPC solve time (all pump_1 candidates): median {median:.2f} s, p95 {p95:.2f} s, "
                   "max {max:.2f} s over {n} decisions".format(**mm["solve_time_s"]) if mm["solve_time_s"]["n"]
                   else "- MPC solve time: n/a (fixed plan, no solver)"),
                  f"- Safety rules triggered (decisions): {mm['rules']}",
                  f"- Planned slack used, max K: {mm['slack_K_max']}",
                  f"- Stage 2 final estimates: {mm['final_theta']} (updates {mm['rls_updates']})",
                  f"- Descaling alerts (edge_ai.health): {mm.get('alerts') or 'none'}", ""]
    (out / "summary.md").write_text("\n".join(lines), encoding="utf-8")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hours", type=float, default=24.0)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--t0", type=int, default=calendar.timegm((2026, 11, 16, 0, 0, 0)),
                    help="simulation start, unix s (default 2026-11-16 00:00 UTC)")
    ap.add_argument("--policies", default="fixed,mpc")
    ap.add_argument("--theta-scale", type=float, action="append", default=None,
                    help="extra MPC runs with every estimated prior multiplied by this (repeatable)")
    ap.add_argument("--tariff", default=str(CONFIG_DIR / "tariff.placeholder.json"))
    ap.add_argument("--horizon-h", type=float, default=None,
                    help="MPC horizon in hours for this run (default: planner.json horizon_s)")
    ap.add_argument("--forecaster", choices=("persistence", "seasonal_naive", "seasonal_damped"), default=None,
                    help="Stage 3 for the room temperatures (default: planner.json)")
    ap.add_argument("--forecaster-period-h", type=float, default=None,
                    help="its period (PlantSim's room cycle is 2 h: rig_model.AMB_PERIOD; a real room: 24 h)")
    ap.add_argument("--fouling", metavar="PCT,START_H,RAMP_H", default=None,
                    help="INJECTED fault: the plant's UA_drive falls by PCT %% from START_H over RAMP_H hours")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    over = {"horizon_s": a.horizon_h * 3600} if a.horizon_h else {}
    if a.forecaster:
        over["forecaster"] = a.forecaster
    if a.forecaster_period_h:
        over["forecaster_period_s"] = a.forecaster_period_h * 3600
    over = over or None
    foul = dict(zip(("pct", "start_h", "ramp_h"), map(float, a.fouling.split(",")))) if a.fouling else None
    tariff, flat = Tariff.load(a.tariff), Tariff.load(CONFIG_DIR / "tariff.flat.json")
    runs = []
    for pol in a.policies.split(","):
        t_start = time.perf_counter()
        runs.append(run(pol, a.hours, a.seed, a.t0, tariff, flat, cfg_over=over, fouling=foul))
        print(f"{pol}: done in {time.perf_counter() - t_start:.0f} s", flush=True)
    for sc in a.theta_scale or []:
        t_start = time.perf_counter()
        runs.append(run("mpc", a.hours, a.seed, a.t0, tariff, flat, theta_scale=sc, cfg_over=over, fouling=foul))
        print(f"mpc priors x{sc:g}: done in {time.perf_counter() - t_start:.0f} s", flush=True)
    write_report(Path(a.out), runs, a, tariff, flat)
    print((Path(a.out) / "summary.md").read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
