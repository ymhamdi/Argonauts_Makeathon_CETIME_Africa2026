#!/usr/bin/env python3
"""The STM32's local_fallback schedule under rig parameter errors (docs/uart.md section 5.2).

Runs the simulated rig (security/tools/rig_model.py, the same STM32 logic as the firmware's
control.c) for 30 min on the demo plan, then cuts the setpoints: `hours` in local_fallback. Two
schedules, the rest unchanged:
  fixed    the v4 placeholder: heater 0.6, Peltier 0.25, pumps 0.6, whatever the temperatures
  thermo   the local thermostat (rig_model.FALLBACK / FALLBACK_BANDS): heater 1.0 at T_top <= 50,
           0 from 53 degC; Peltier 0.5 from T_cold >= 12, 0 at 10 degC; pumps 0.6
over the parameters the contract does not know well: the pipe + drive exchanger coupling
(UA_drive x0.5 / x1 / x2: where most of the heat goes) and the room (-8 / 0 / +8 K).

    python scripts/fallback_study.py [--hours 6] [--out docs/runs/2026-11-18/fallback-study.md]
"""
from __future__ import annotations

import argparse
import random
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "security"), str(ROOT / "security" / "tools")]
import rig_model  # noqa: E402
from rig_model import DEMO_PLAN  # noqa: E402
from sim_nodes import PlantSim  # noqa: E402

THERMO = (dict(rig_model.FALLBACK), dict(rig_model.FALLBACK_BANDS))
FIXED = ({"heater": 0.6, "pump": 0.6, "chiller": 0.25},
         {"heater": (1e9, 2e9), "chiller": (-2e9, -1e9)})   # bands that never switch: fixed duties
AMB0 = dict(rig_model.AMBIENT_BASE)
T0 = 1794800000


def run(schedule: str, ua_drive_k: float, amb_dk: float, hours: float) -> dict:
    fb, bands = THERMO if schedule == "thermo" else FIXED
    rig_model.FALLBACK.clear(), rig_model.FALLBACK.update(fb)
    rig_model.FALLBACK_BANDS.clear(), rig_model.FALLBACK_BANDS.update(bands)
    rig_model.AMBIENT_BASE.update({k: v + amb_dk for k, v in AMB0.items()})
    p = PlantSim(rng=random.Random(1), t0=T0, plan=dict(DEMO_PLAN))
    p.rig.p = replace(p.rig.p, UA_drive=p.rig.p.UA_drive * ua_drive_k)
    p.advance(T0 + 1800)                     # 30 min on the plan
    p.plan = None                            # the controller is gone: 60 s later, local_fallback
    above55 = trips = gated = 0
    prev, tmin, tmax, heat_j = False, 99.0, 0.0, 0.0
    n = int(hours * 3600)
    for k in range(n):
        p.advance(T0 + 1800 + k + 1)
        t_top = p.rig.T[-1]
        if k >= 3600:                        # the band reached after the first hour
            tmin, tmax = min(tmin, t_top), max(tmax, t_top)
        above55 += t_top > 55.0
        trips += p.rig.ksd301_open and not prev
        prev = p.rig.ksd301_open
        drive = p.rig.last.get("T_drive")
        gated += drive is not None and drive < p.rig.p.T_drive_min
        heat_j += p.duty["heater_1"] * p.rig.p.P_heater
    return {"T_top": f"{tmin:.1f}–{tmax:.1f}", "above55": above55 // 60, "ksd301": trips,
            "gated": gated // 60, "T_cold": f"{p.rig.T_cold:.1f}", "kwh": f"{heat_j / 3.6e6:.2f}"}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hours", type=float, default=6.0)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    rows = []
    for ua in (0.5, 1.0, 2.0):
        for amb in (-8, 0, 8):
            for sch in ("fixed", "thermo"):
                r = run(sch, ua, amb, a.hours)
                rows.append((ua, amb, sch, r))
                print(f"UA_drive x{ua:<3} room {amb:+d} K {sch:6} {r}", flush=True)
    head = ("| UA_drive | room | schedule | T_top after 1 h (°C) | min > 55 °C | KSD301 trips | min with T_drive < 45 °C "
            "(Peltier gated) | T_cold at the end (°C) | heater kWh |\n|---|---|---|---|---|---|---|---|---|\n")
    table = head + "".join(f"| ×{ua:g} | {amb:+d} K | {sch} | {r['T_top']} | {r['above55']} | {r['ksd301']} | {r['gated']} | "
                           f"{r['T_cold']} | {r['kwh']} |\n" for ua, amb, sch, r in rows)
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(table, encoding="utf-8")
    print(table)


if __name__ == "__main__":
    main()
