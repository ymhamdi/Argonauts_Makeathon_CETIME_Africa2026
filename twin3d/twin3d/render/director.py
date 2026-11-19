"""Camera director + time map, both declared in the scenario's `video` block:
  timemap: [[video_s, sim_s], ...]   piecewise linear: which simulated second each video second shows
  shots:   [{from, to, eye: [start, end], target: [start, end], ease}]   smooth camera moves, no jump cut
           unless two shots meet with different positions on purpose."""

from __future__ import annotations

from typing import Any

import numpy as np


def ease(x: float, kind: str = "inout") -> float:
    x = max(0.0, min(1.0, x))
    if kind == "linear":
        return x
    return x * x * (3 - 2 * x) if kind == "inout" else 1 - (1 - x) ** 2


class Director:
    def __init__(self, video: dict[str, Any]):
        self.duration = float(video["duration_s"])
        tm = np.asarray(video["timemap"], dtype=float)
        self.tv, self.ts = tm[:, 0], tm[:, 1]
        self.shots = video["shots"]
        self.panels = video.get("panels", [[0, self.duration]])

    def sim_time(self, tv: float) -> float:
        return float(np.interp(tv, self.tv, self.ts))

    def speed(self, tv: float, dt: float = 0.5) -> float:
        """Simulated seconds per video second around tv (shown on the HUD)."""
        return (self.sim_time(tv + dt) - self.sim_time(tv - dt)) / (2 * dt)

    def camera(self, tv: float) -> tuple[list[float], list[float]]:
        shot = next((s for s in self.shots if s["from"] <= tv < s["to"]), self.shots[-1])
        x = ease((tv - shot["from"]) / max(1e-6, shot["to"] - shot["from"]), shot.get("ease", "inout"))
        lerp = lambda a, b: [p + (q - p) * x for p, q in zip(a, b)]
        return lerp(*shot["eye"]), lerp(*shot["target"])

    def show_panels(self, tv: float) -> bool:
        return any(a <= tv < b for a, b in self.panels)
