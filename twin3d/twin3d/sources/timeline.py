"""Bake, then render. `bake` runs a source headless and writes a timeline (gzip JSON: meta, plans by id,
states); `load` reads it back; `sample` gives the state for any video time, with the temperatures
interpolated between two windows (display only: the windows themselves are the source's)."""

from __future__ import annotations

import gzip
import json
import logging
import subprocess
import sys
import time
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path
from typing import Any

from ..state import PlanView, SceneState

log = logging.getLogger("twin3d")
REPO = Path(__file__).resolve().parents[3]


def _git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True, timeout=20, check=False).stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


def bake(states: Iterable[SceneState], path: Path, meta: dict[str, Any]) -> list[SceneState]:
    t_start = time.perf_counter()
    plans: dict[str, dict] = {}
    rows, kept = [], []
    for s in states:
        kept.append(s)
        d = s.to_json()
        if s.plan:
            plans.setdefault(s.plan.plan_id, d["plan"])
            d["plan"] = s.plan.plan_id
        rows.append(d)
        if len(rows) % 720 == 0:
            log.info("[SIM] baked %.1f h of simulated time", s.t_rel / 3600)
    wall = time.perf_counter() - t_start
    sim_h = kept[-1].t_rel / 3600 if kept else 0.0
    meta = {**meta, "stack_commit": _git("rev-parse", "HEAD"), "dirty": bool(_git("status", "--porcelain")),
            "command": "twin3d " + " ".join(sys.argv[1:]), "wall_s": round(wall, 1),
            "sim_hours_per_wall_minute": round(sim_h / (wall / 60), 2) if wall else None, "windows": len(rows)}
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as f:
        json.dump({"meta": meta, "plans": plans, "states": rows}, f, separators=(",", ":"))
    log.info("[SIM] baked %d windows (%.1f simulated h) in %.0f s -> %s", len(rows), sim_h, wall, path)
    return kept


def load(path: Path) -> tuple[dict[str, Any], list[SceneState]]:
    with gzip.open(path, "rt", encoding="utf-8") as f:
        d = json.load(f)
    plans = d["plans"]
    out = []
    for r in d["states"]:
        if isinstance(r.get("plan"), str):
            r["plan"] = plans[r["plan"]]
        out.append(SceneState.from_json(r))
    return d["meta"], out


def _lerp(a: Any, b: Any, x: float) -> Any:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return a + (b - a) * x
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        return [_lerp(p, q, x) for p, q in zip(a, b)]
    return a


def sample(states: list[SceneState], t_rel: float) -> SceneState:
    """The window at t_rel, its truth / twin_truth interpolated towards the next window."""
    if t_rel <= states[0].t_rel:
        return states[0]
    if t_rel >= states[-1].t_rel:
        return states[-1]
    dt = states[1].t_rel - states[0].t_rel
    i = min(int((t_rel - states[0].t_rel) // dt), len(states) - 2)
    a, b = states[i], states[i + 1]
    x = (t_rel - a.t_rel) / (b.t_rel - a.t_rel)
    return replace(a, truth={k: _lerp(v, b.truth.get(k), x) for k, v in a.truth.items()},
                   twin_truth={k: _lerp(v, b.twin_truth.get(k), x) for k, v in a.twin_truth.items()},
                   t_rel=t_rel)


__all__ = ["PlanView", "bake", "load", "sample"]
