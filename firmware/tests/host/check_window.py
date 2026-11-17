#!/usr/bin/env python3
"""The C 5 s window (firmware/esp32/node/main/window.c) against the Python reference
(security/argosec/window.py), on random windows built with the gateway's reference encoder
of docs/uart.md: random values, missing sensors (0x8000 / 0xFFFF), optional sensors fitted
or not (`present`), 1 to 5 frames per window, both nodes.

Checked per window: the same machines, the same variables in the same (contract) order,
null where the reference is null, every number within half a unit of its printed precision,
cutoff_tripped = any, the heartbeat mode = the last frame's. Node 2: Q_drive / COP_used /
Q_cold are recomputed from the meter_in_2 values the C code signed in the same window
(docs/uart.md section 4.3: anyone can recompute them from the signed packets), and are null
exactly when argosec.window.window_estimates gives null.

    python firmware/tests/host/check_window.py path/to/host_window [--windows 400] [--seed 1]
"""
from __future__ import annotations

import argparse
import json
import re
import random
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "security"), str(ROOT / "gateway" / "tests")]
import test_uart_doc as ref  # noqa: E402
from argosec.window import aggregate, window_estimates  # noqa: E402

IDX = ref.IDX
TOL = {"degC": 0.005, "W": 0.05, "L/min": 0.0005, "ratio": 0.00005, "m/s2": 0.0005, "V": 0.0005}
NODE = {0x12: ["heater_1", "tank_hot_1", "pump_1", "meter_out_1", "ambient_1", "teg_1"],
        0x13: ["chiller_1", "tank_cold_1", "pump_2", "meter_in_2", "ambient_2"]}
RANGE = {"degC": (5.0, 62.0), "W": (0.0, 320.0), "L/min": (0.0, 2.2), "ratio": (0.0, 1.0),
         "m/s2": (0.0, 3.0), "V": (-0.1, 1.2)}
DECIMALS = {"degC": 2, "W": 1, "L/min": 3, "ratio": 4, "m/s2": 3, "V": 3}


def random_sample(ftype: int, rng: random.Random, fitted: dict) -> dict:
    """One STM32 sample as the reference encoder takes it (None = missing marker)."""
    vals: dict = {"heartbeat": {"mode": rng.choice(ref.CONTROL_MODES)}}
    for title_row in ref.table(ref.TELEMETRY[ftype][0]):
        field, _, _, target = title_row
        if field in ("t_ms", "mode", "present"):
            continue
        m = re.match(r"`(\w+)\.(\w+)`", target)
        if not m:
            continue
        mach, var = m.groups()
        unit = IDX[mach]["var_specs"][var]["unit"]
        if unit == "bool":
            vals.setdefault(mach, {})[var] = rng.random() < 0.15
            continue
        if var in ("vib_rms", "V_teg") and not fitted[var]:
            continue                                   # not fitted in this frame: present bit clear
        lo, hi = RANGE[unit]
        v = None if rng.random() < 0.12 else round(rng.uniform(lo, hi), DECIMALS[unit])
        vals.setdefault(mach, {})[var] = v
    return vals


def expected_window(samples: list[dict]) -> dict:
    out = {}
    for mach in samples[0].keys() | set().union(*samples):
        if mach == "heartbeat":
            continue
        agg = aggregate([s.get(mach, {}) for s in samples], IDX[mach]["var_specs"])
        if agg:
            out[mach] = agg
    for mach in list(out):
        if any(s["agg"] == "formula" for s in IDX[mach]["var_specs"].values()):
            out[mach].update(window_estimates(mach, IDX, out))
    return out


def compare(got: dict, exp: dict, last_mode: str, ctx: str) -> list[str]:
    errs = []
    if got.get("heartbeat") != {"mode": last_mode}:
        errs.append(f"{ctx}: heartbeat {got.get('heartbeat')} != {last_mode}")
    machines = [m for m in got if m != "heartbeat"]
    if set(machines) != set(exp):
        return errs + [f"{ctx}: machines {machines} != {sorted(exp)}"]
    for mach in machines:
        g, e = got[mach], exp[mach]
        order = [n for n in IDX[mach]["var_specs"] if n in e]
        if list(g) != order:
            errs.append(f"{ctx} {mach}: keys {list(g)} != {order}")
            continue
        for var in order:
            unit = IDX[mach]["var_specs"][var]["unit"]
            gv, ev = g[var], e[var]
            if var in ("Q_drive", "COP_used", "Q_cold"):
                continue                                   # checked below from the signed meter values
            if ev is None or isinstance(ev, bool):
                if gv != ev:
                    errs.append(f"{ctx} {mach}.{var}: {gv} != {ev}")
            elif gv is None or abs(gv - ev) > TOL[unit] + 1e-9:
                errs.append(f"{ctx} {mach}.{var}: {gv} != {ev} (tol {TOL[unit]})")
    if "chiller_1" in got:
        ch, met = got["chiller_1"], got.get("meter_in_2", {})
        f, ts, tr = met.get("flow"), met.get("T_supply"), met.get("T_return")
        ref_null = exp["chiller_1"]["Q_drive"] is None
        if ref_null != (ch["Q_drive"] is None) or ref_null != (ch["Q_cold"] is None):
            errs.append(f"{ctx} chiller_1: Q null-ness {ch} vs reference {exp['chiller_1']}")
        elif not ref_null:
            q = round(f / 60 * 1.0 * 4186 * (ts - tr), 1)
            if abs(ch["Q_drive"] - q) > 0.05 + 1e-9 or abs(ch["Q_cold"] - 0.7 * ch["Q_drive"]) > 0.05 + 1e-9:
                errs.append(f"{ctx} chiller_1: Q_drive {ch['Q_drive']} / Q_cold {ch['Q_cold']} vs signed meter {q}")
        if abs(ch["COP_used"] - 0.7) > 1e-9:
            errs.append(f"{ctx} chiller_1: COP_used {ch['COP_used']}")
    return errs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("host_window")
    ap.add_argument("--windows", type=int, default=400)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    rng = random.Random(a.seed)
    lines, cases, seq = [], [], 0
    for w in range(a.windows):
        ftype = 0x12 if w % 2 == 0 else 0x13
        n = rng.randint(1, 5)
        fitted = {"vib_rms": rng.random() < 0.6, "V_teg": rng.random() < 0.6}
        samples, frames = [], []
        for _ in range(n):
            if rng.random() < 0.2:                       # a sensor fitted only in some frames
                fitted = {k: (not v if rng.random() < 0.5 else v) for k, v in fitted.items()}
            vals = random_sample(ftype, rng, fitted)
            frame = ref.encode(ftype, vals, seq=seq & 0xFF)
            seq += 1
            frames.append(frame)
            samples.append(ref.decode(frame))
        lines += [f.hex() for f in frames] + ["--"]
        cases.append((samples, samples[-1]["heartbeat"]["mode"]))
    r = subprocess.run([a.host_window], input="\n".join(lines) + "\n", capture_output=True, text=True, check=True)
    outs = r.stdout.strip().splitlines()
    if len(outs) != len(cases):
        print(f"FAIL: {len(outs)} windows out, {len(cases)} in")
        return 1
    errs = []
    for i, (out, (samples, mode)) in enumerate(zip(outs, cases)):
        errs += compare(json.loads(out), expected_window(samples), mode, f"window {i}")
    for e in errs[:20]:
        print("FAIL", e)
    print(f"check_window: {len(cases)} windows ({sum(len(s) for s, _ in cases)} frames), "
          f"{len(errs)} mismatches -> {'FAIL' if errs else 'PASS'}")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
