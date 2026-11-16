"""The planner's brain, transport-free: ingest verified windows, decide duties.

Used by ``edge_ai.planner`` (NATS, the live stack) and ``edge_ai.harness`` (Mayssam's
PlantSim in-process). Stage 3 is pluggable: "persistence" (default; holds the last
ambients over the horizon) or "gru" (only with a trained checkpoint and torch; not
available yet: the planner refuses rather than silently falling back).
"""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional

import numpy as np

from .estimator import RigEstimator, Window
from .rig import CONFIG_DIR, RigSpec, RigTheta, clamp01, load_json
from .rig_mpc import Plan, RigMPC
from .tariff import Tariff


class PersistenceForecaster:
    name = "persistence"

    def ambients(self, est: RigEstimator, H: int, t: Optional[float] = None) -> tuple[np.ndarray, np.ndarray]:
        return np.full(H, est.last.get("Ta1", 25.0)), np.full(H, est.last.get("Ta2", 25.0))


def make_forecaster(kind: str):
    """persistence | seasonal_naive | gru (models/gru_v0; needs torch). haffouz/edge-ai: the last
    two added (edge_ai/forecast.py); "gru" still refuses when no checkpoint exists."""
    if kind == "persistence":
        return PersistenceForecaster()
    if kind in ("seasonal_naive", "gru"):
        from .forecast import AmbientForecaster

        try:
            return AmbientForecaster(kind)
        except (FileNotFoundError, ImportError) as e:
            raise RuntimeError(f"forecaster {kind!r} unavailable: {e}") from e
    raise ValueError(f"unknown forecaster {kind!r}")


@dataclass
class Decision:
    t: float
    plan_id: str
    duties: dict[str, float]
    plan: Plan
    theta: RigTheta
    x: np.ndarray
    notes: list[str] = field(default_factory=list)


class Planner:
    def __init__(self, spec: Optional[RigSpec] = None, cfg: Optional[Mapping[str, Any]] = None,
                 tariff: Optional[Tariff] = None, prior: Optional[RigTheta] = None,
                 forecaster: Optional[str] = None):
        self.spec = spec or RigSpec.from_contract()
        self.cfg = dict(cfg or load_json(CONFIG_DIR / "planner.json"))
        self.tariff = tariff or Tariff.load()
        self.prior = prior or RigTheta.from_spec(self.spec)
        self.est = RigEstimator(self.spec, self.prior)
        self.mpc = RigMPC(self.spec, self.cfg, self.tariff)
        self.forecaster = make_forecaster(forecaster or self.cfg.get("forecaster", "persistence"))
        self.decisions = 0

    @property
    def period_s(self) -> float:
        return self.mpc.dt

    def ingest(self, vals: Window, t: float):
        return self.est.update(vals, t)

    def decide(self, t: float) -> Optional[Decision]:
        """Duties for the four actuators, or None (solver failure / no state: send nothing,
        the keeper keeps the last plan for at most 15 min, then the STM32 falls back)."""
        if self.est.x is None:
            return None
        Ta1, Ta2 = self.forecaster.ambients(self.est, self.mpc.H, t)
        plan = self.mpc.solve(self.est.x, self.est.theta, t, Ta1, Ta2, self.est.last.get("T_drive", math.nan),
                              self.est.cutoff)
        if not plan.ok:
            return None
        self.decisions += 1
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(t))
        duties = {m: clamp01(v) for m, v in plan.duties.items()}
        return Decision(t, f"mpc-{stamp}", duties, plan, self.est.theta, self.est.x.copy(), plan.notes)

    # ------------------------------------------------------------------ checkpoint
    def checkpoint(self) -> dict:
        return {"v": 1, "kind": "edge_ai.planner", "estimator": self.est.checkpoint(), "decisions": self.decisions,
                "forecaster": self.forecaster.name}

    def save_checkpoint(self, path: Path | str) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.checkpoint()), encoding="utf-8")
        tmp.replace(p)

    def restore(self, ck: Mapping[str, Any]) -> None:
        self.est.restore(ck["estimator"])
        self.decisions = int(ck.get("decisions", 0))
