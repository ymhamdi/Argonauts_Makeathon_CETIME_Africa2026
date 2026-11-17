"""The planner's brain, transport-free: ingest verified windows, decide duties.

Used by ``edge_ai.planner`` (NATS, the live stack) and ``edge_ai.harness`` (Mayssam's
PlantSim in-process). Stage 3 (``edge_ai.forecast``) forecasts the two room temperatures over
the horizon: "persistence" (default), "seasonal_naive" or "seasonal_damped" (period from
planner.json ``forecaster_period_s``; persistence until one period of history exists).
"gru" needs a trained checkpoint and torch; none exists for this input yet: the planner
refuses rather than silently falling back.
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
from .forecast import METHODS, AmbientForecaster
from .health import DescalingMonitor
from .rig import CONFIG_DIR, RigSpec, RigTheta, clamp01, load_json
from .rig_mpc import Plan, RigMPC
from .tariff import Tariff


def PersistenceForecaster() -> AmbientForecaster:  # noqa: N802 - kept for callers of the old class
    return AmbientForecaster("persistence")


def make_forecaster(kind: str, cfg: Optional[Mapping[str, Any]] = None, step_s: float = 300.0):
    c = cfg or {}
    if kind in METHODS:
        return AmbientForecaster(kind, step_s=step_s, period_s=float(c.get("forecaster_period_s", 86400.0)),
                                 phi=float(c.get("forecaster_phi", 0.98)))
    if kind == "gru":
        raise RuntimeError("forecaster 'gru' needs a trained checkpoint and torch (Phase 3); none exists yet. "
                           "Use 'persistence'.")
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
        self.forecaster = make_forecaster(forecaster or self.cfg.get("forecaster", "persistence"), self.cfg,
                                          self.mpc.dt)
        self.decisions = 0
        self.health = DescalingMonitor(self.spec, self.cfg.get("descaling"))
        self.alerts: list[dict] = []

    @property
    def period_s(self) -> float:
        return self.mpc.dt

    def ingest(self, vals: Window, t: float):
        step = self.est.update(vals, t)
        self.forecaster.observe(t, self.est)
        self.alerts += self.health.update(t, self.est)
        return step

    def pop_alerts(self) -> list[dict]:
        """Health alerts raised or cleared since the last call (edge_ai.health)."""
        a, self.alerts = self.alerts, []
        return a

    def decide(self, t: float) -> Optional[Decision]:
        """Duties for the four actuators, or None (solver failure / no state: send nothing,
        the keeper keeps the last plan for at most 15 min, then the STM32 falls back)."""
        if self.est.x is None:
            return None
        Ta1, Ta2 = self.forecaster.ambients(self.est, self.mpc.H, t)
        plan = self.mpc.solve(self.est.x, self.est.theta, t, Ta1, Ta2, self.est.last.get("T_drive", math.nan),
                              self.est.cutoff, chiller_on=self.est.last.get("chiller_duty", 0.0) > 0)
        if not plan.ok:
            return None
        self.decisions += 1
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(t))
        duties = {m: clamp01(v) for m, v in plan.duties.items()}
        return Decision(t, f"mpc-{stamp}", duties, plan, self.est.theta, self.est.x.copy(), plan.notes)

    # ------------------------------------------------------------------ checkpoint
    def checkpoint(self) -> dict:
        return {"v": 1, "kind": "edge_ai.planner", "estimator": self.est.checkpoint(), "decisions": self.decisions,
                "forecaster": self.forecaster.name, "forecaster_state": self.forecaster.checkpoint(),
                "health": self.health.checkpoint()}

    def save_checkpoint(self, path: Path | str) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.checkpoint()), encoding="utf-8")
        tmp.replace(p)

    def restore(self, ck: Mapping[str, Any]) -> None:
        self.est.restore(ck["estimator"])
        self.decisions = int(ck.get("decisions", 0))
        if "forecaster_state" in ck:
            self.forecaster.restore(ck["forecaster_state"])
        if "health" in ck:  # checkpoints older than the descaling monitor have none
            self.health.restore(ck["health"])
