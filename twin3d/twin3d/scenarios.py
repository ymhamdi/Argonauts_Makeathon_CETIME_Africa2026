"""Declarative scenarios (configs/scenarios/*.yaml): events at simulated times, captions (FR / EN),
camera cues and expected outcomes, asserted headless by `twin3d bench`.

Event knobs (each with from_s / to_s, seconds since the start of the run):
  keeper_stop: true        the setpoint keeper is gone (no keep-alive reaches any board)
  planner_stop: true       no new plan (the keeper keeps the last one until its TTL)
  netcut: [site2]          those boards are off the network (no setpoint in, no packet out)
  twin_offset: 1.5         PlantSim's twin bias on the hot tank, degC (as demo.py divergence / drift)
  overclaim: 30            site1's outlet meter over-claims, % (as demo.py overclaim)
  sensor_dropout: [site1]  the board's T_top probe reads missing (injected fault)
  clamp_off: 99            the STM32's software clamp lifted to this degC (injected fault, in-process only)
  tamper: true             one signed packet altered after signing (proof layer)
  force_heater: 1.0        the heater request overridden at each decision (injected, in-process only)
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .contract_map import ContractMap

CONFIG = Path(__file__).resolve().parents[1] / "configs"
SITE_KNOBS = ("netcut", "sensor_dropout")


@dataclass
class Scenario:
    id: str
    hours: float
    seed: int = 7
    t0: int = calendar.timegm((2026, 11, 16, 0, 0, 0))
    policy: str = "mpc"
    tariff: str | None = None
    proof_period_s: float = 60.0
    events: list[dict[str, Any]] = field(default_factory=list)
    captions: list[dict[str, Any]] = field(default_factory=list)
    shots: list[dict[str, Any]] = field(default_factory=list)
    asserts: list[dict[str, Any]] = field(default_factory=list)
    video: dict[str, Any] = field(default_factory=dict)
    plant: str = "rig"                 # rig | factory (configs/factory/sizing.yaml)
    playback: dict[str, Any] = field(default_factory=dict)

    def active(self, t_rel: float) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for e in self.events:
            if e["from_s"] <= t_rel < e.get("to_s", float("inf")):
                for k, v in e.items():
                    if k in ("from_s", "to_s"):
                        continue
                    if k in SITE_KNOBS:
                        out.setdefault(k, set()).update(v)
                    else:
                        out[k] = v
        return out

    def caption(self, t_rel: float) -> dict[str, str] | None:
        for c in self.captions:
            if c["from_s"] <= t_rel < c.get("to_s", float("inf")):
                return {"fr": c["fr"], "en": c.get("en", c["fr"])}
        return None


def load(name_or_path: str, cm: ContractMap) -> Scenario:
    p = Path(name_or_path)
    if not p.exists():
        p = CONFIG / "scenarios" / f"{name_or_path}.yaml"
    if not p.exists():
        names = sorted(x.stem for x in (CONFIG / "scenarios").glob("*.yaml"))
        raise FileNotFoundError(f"[SCENARIO] no scenario {name_or_path!r}; available: {', '.join(names)}")
    d = yaml.safe_load(p.read_text(encoding="utf-8"))
    device_of_site = {s: next(e.device for e in cm.entities.values() if e.site == s and e.source != "simulated")
                      for s in {e.site for e in cm.entities.values() if e.source != "simulated"}}
    for e in d.get("events", []):
        for k in SITE_KNOBS:
            if k in e:
                unknown = set(e[k]) - set(device_of_site)
                if unknown:
                    raise ValueError(f"[SCENARIO] {p.name}: {k} names unknown measured sites {sorted(unknown)}")
                e[k] = [device_of_site[s] for s in e[k]]
    return Scenario(**d)


# ---------------------------------------------------------------------------- asserts
def _window(states, a):
    lo, hi = a.get("during", [0, float("inf")])
    return [s for s in states if lo <= s.t_rel <= hi]


def check(states: list, sc: Scenario, cm: ContractMap) -> list[tuple[str, bool, str]]:
    """Each assert -> (description, passed, detail)."""
    out = []
    dev = {e.site: e.device for e in cm.entities.values() if e.source != "simulated"}
    for a in sc.asserts:
        kind = a["kind"]
        ws = _window(states, a)
        if kind == "mode":
            board = dev[a["site"]]
            got = sorted({s.modes.get(board) for s in ws})
            ok = got == [a["is"]]
            out.append((f"{a['site']} in {a['is']} during {a['during']}", ok, f"modes seen {got}"))
        elif kind == "max_T_top":
            mx = max(s.truth["T_layers"][-1] for s in ws)
            ok = mx <= a["le"]
            out.append((f"T_top <= {a['le']} degC during {a['during']}", ok, f"max {mx:.2f} degC"))
        elif kind == "max_T_cold":
            mx = max(s.truth["T_cold"] for s in ws)
            out.append((f"T_cold <= {a['le']} degC during {a['during']}", mx <= a["le"], f"max {mx:.2f} degC"))
        elif kind == "alert":
            hits = [x for s in ws for x in s.alerts if x["type"] == a["type"] and x["state"] == a.get("state", "raised")]
            ok = bool(hits) if a.get("expect", "some") == "some" else not hits
            out.append((f"{a['type']} {a.get('state', 'raised')}: {a.get('expect', 'some')} during {a['during']}",
                        ok, f"{len(hits)} seen"))
        elif kind == "duty_zero":
            m = a["machine"]
            vals = sorted({round(s.duties[m], 4) for s in ws})
            ok = vals == [0.0]
            out.append((f"{m} duty 0 during {a['during']}", ok, f"duties seen {vals[:5]}"))
        elif kind == "ksd301":
            opened = [s.t_rel for s in ws if s.truth["ksd301_open"]]
            mx = max(s.truth["T_layers"][-1] for s in ws)
            # bimetal cycle: it must close again after its FIRST opening (with the heater still forced it then reopens)
            reclose = next((s for s in ws if opened and s.t_rel > opened[0] and not s.truth["ksd301_open"]), None)
            ok = bool(opened) and mx <= a["max_T_top"] and (reclose is not None or not a.get("recloses"))
            when = f"{reclose.t_rel:.0f} s (T_top {reclose.truth['T_layers'][-1]:.2f} at the window's end)" if reclose else None
            out.append((f"KSD301 opens, T_top <= {a['max_T_top']} degC" + (", recloses" if a.get("recloses") else ""), ok,
                        f"open at t={opened[0] if opened else None} s, max T_top {mx:.2f}, recloses at {when}"))
        elif kind == "rejected":
            last = ws[-1].proof if ws else None
            ok = bool(last and last.packets_rejected >= a["ge"] and last.tampered)
            out.append((f"altered packet rejected (>= {a['ge']})", ok,
                        (f"rejected {last.packets_rejected if last else 0}, reason "
                         f"{(last.last_reject or {}).get('reason') if last else None}")))
        else:
            out.append((f"unknown assert {kind!r}", False, "fix the scenario file"))
    return out
