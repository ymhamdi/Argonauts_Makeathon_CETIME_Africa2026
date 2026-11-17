"""Health assessment (ISO 13374 "health assessment" + a first "prognostics"): descaling alert
on the node-2 drive exchanger.

Scale on the drive exchanger lowers its UA. Stage 2 (``estimator.py``) regresses, on every
steady 60 s window pair, Q_drive (signed by node 2's ESP32 from meter_in_2) on
T_drive - T_amb2: y = UA_drive phi. This module uses those raw pairs (verified telemetry only):

- bins: least-squares UA of the pairs of each ``bin_s`` (30 min) bin, sum(phi y) / sum(phi^2),
  kept when it has at least ``min_obs_per_bin`` pairs. Bins are nearly independent. The
  smoothed RLS estimate is NOT used for the test: its lag-1 autocorrelation is about 0.99
  (forgetting factor 0.995), which leaves about one effective sample per day;
- baseline: median of the bins of the first ``baseline_h`` hours after ``warmup_h``. It is saved in
  the planner checkpoint, so a restart of a fouled rig does not learn the fouled value as normal;
- cleanliness factor CF = level / baseline (the usual heat-exchanger fouling indicator), with
  level = median of the last ``level_n`` bins (3 h: a dip shorter than 1.5 h never moves it);
- raised when CF <= 1 - ``drop_raise`` (0.85) on ``persist_n`` consecutive bins; cleared when
  CF >= 1 - ``drop_clear`` (after descaling);
- trend (information, not a condition): least-squares slope of the bins over ``trend_h`` with a
  95 % interval (effective sample size of AR(1) residuals), and, when it is significantly
  decreasing, a linear extrapolation of the hours left until CF reaches 1 - ``prognosis_drop``.
  A sudden step inside the window also reads as "decreasing": the trend does not tell scale from
  a sensor or valve fault, hence the advice to check the meters first.

The payload has the stack's alert shape (docs/dashboard-api.md section 8, like twin_divergence).
Known limits: the UA is an effective one, slightly flow dependent (pump_1 0.6 -> 0.9 changes it by
about 1 %); a drifting T_drive / meter_in_2 sensor looks like fouling.
"""

from __future__ import annotations

import math
import statistics
from typing import Any, Mapping, Optional

import numpy as np

DEFAULTS = {"enabled": True, "bin_s": 1800.0, "min_obs_per_bin": 5, "warmup_h": 1.0, "baseline_h": 6.0,
            "level_n": 6, "persist_n": 2, "trend_h": 12.0, "min_trend_bins": 8,
            "drop_raise": 0.15, "drop_clear": 0.075, "prognosis_drop": 0.30}


def slope_ci95(t_s: np.ndarray, y: np.ndarray) -> tuple[float, float, float, float]:
    """OLS slope per day and its 95 % interval with the AR(1) effective sample size
    n_eff = n (1 - r1) / (1 + r1) (Santer et al. 2000). Returns (slope, lo, hi, n_eff); lo and hi
    are nan with too few effective samples."""
    from scipy import stats

    t = (t_s - t_s.mean()) / 86400.0
    n = len(t)
    sxx = float(np.sum(t * t))
    b = float(np.sum(t * (y - y.mean())) / sxx)
    res = y - (y.mean() + b * t)
    r1 = float(np.corrcoef(res[:-1], res[1:])[0, 1]) if n > 3 and np.std(res) > 0 else 0.0
    r1 = min(max(r1 if math.isfinite(r1) else 0.0, 0.0), 0.95)
    n_eff = n * (1.0 - r1) / (1.0 + r1)
    if n_eff <= 3.0:
        return b, math.nan, math.nan, n_eff
    se = math.sqrt(float(np.sum(res * res)) / (n_eff - 2) / sxx)
    q = float(stats.t.ppf(0.975, n_eff - 2))
    return b, b - q * se, b + q * se, n_eff


class DescalingMonitor:
    """Feeds on the estimator after every window; ``update`` returns the alerts to emit (0 or 1)."""

    variable = "UA_drive"

    def __init__(self, spec: Any, cfg: Optional[Mapping[str, Any]] = None):
        c = {**DEFAULTS, **{k: v for k, v in (cfg or {}).items() if not k.startswith("_")}}
        self.cfg = c
        self.enabled = bool(c["enabled"])
        self.site = spec.site_of[spec.chiller]
        self.machine = spec.chiller
        self.t_start: Optional[float] = None
        self.bin_start: Optional[float] = None
        self.obs: list[tuple[float, float]] = []      # (phi, y) of the open bin
        self.bins: list[tuple[float, float]] = []     # (bin mid time, UA)
        self.last_updates = 0
        self.baseline: Optional[float] = None
        self.below_n = 0
        self.raised = False
        self.status: dict[str, Any] = {}

    def update(self, t: float, est: Any) -> list[dict]:
        if not self.enabled:
            return []
        c = self.cfg
        if self.t_start is None:
            self.t_start = self.bin_start = t
        n_upd = int(est.n_updates.get(self.variable, 0))
        if n_upd != self.last_updates and self.variable in est.last_obs:
            _, phi, y = est.last_obs[self.variable]
            self.obs.append((phi, y))
        self.last_updates = n_upd
        if t < self.bin_start + c["bin_s"]:
            return []
        if len(self.obs) >= c["min_obs_per_bin"]:
            phi = np.array([o[0] for o in self.obs])
            y = np.array([o[1] for o in self.obs])
            self.bins.append((self.bin_start + c["bin_s"] / 2, float(phi @ y / (phi @ phi))))
        self.obs = []
        self.bin_start += c["bin_s"] * (math.floor((t - self.bin_start) / c["bin_s"]))
        keep_s = max(c["trend_h"], c["warmup_h"] + c["baseline_h"]) * 3600.0 + c["bin_s"]
        self.bins = [b for b in self.bins if b[0] >= t - keep_s]
        if self.baseline is None:
            b0 = self.t_start + c["warmup_h"] * 3600.0
            if t < b0 + c["baseline_h"] * 3600.0:
                return []
            base = [ua for tb, ua in self.bins if tb >= b0]
            if len(base) < 3:
                return []
            self.baseline = float(statistics.median(base))
        return self._assess(t)

    def _assess(self, t: float) -> list[dict]:
        c = self.cfg
        if not self.bins:
            return []
        level = float(statistics.median(ua for _, ua in self.bins[-int(c["level_n"]):]))
        cf = level / self.baseline
        win = [b for b in self.bins if b[0] >= t - c["trend_h"] * 3600.0]
        slope = lo = hi = math.nan
        n_eff = 0.0
        if len(win) >= c["min_trend_bins"]:
            slope, lo, hi, n_eff = slope_ci95(np.array([b[0] for b in win]), np.array([b[1] for b in win]))
        trend = "decreasing" if hi < 0 else "increasing" if lo > 0 else "no significant trend"
        hours_left = math.nan
        target = self.baseline * (1.0 - c["prognosis_drop"])
        if trend == "decreasing" and level > target:
            hours_left = (level - target) / -slope * 24.0
        self.status = {"cf": cf, "level": level, "trend": trend, "slope_per_day": slope, "ci95": (lo, hi),
                       "bins": len(win), "n_eff": n_eff, "hours_to_prognosis_drop": hours_left}
        self.below_n = self.below_n + 1 if cf <= 1.0 - c["drop_raise"] else 0
        if not self.raised and self.below_n >= c["persist_n"]:
            self.raised = True
            return [self._alert("raised", t)]
        if self.raised and cf >= 1.0 - c["drop_clear"]:
            self.raised = False
            return [self._alert("cleared", t)]
        return []

    def _alert(self, state: str, t: float) -> dict:
        s, c = self.status, self.cfg
        r = lambda v, k=4: None if v is None or not math.isfinite(v) else round(v, k)  # noqa: E731
        advice = ("drive exchanger UA back near its baseline" if state == "cleared" else
                  "drive exchanger UA below 85 % of its baseline: check meter_in_2, T_drive and the valves, "
                  "then descale")
        return {
            "type": "descaling", "state": state, "severity": "warning" if state == "raised" else "info",
            "site": self.site, "machine": self.machine, "variable": self.variable, "unit": "W/K",
            "baseline": r(self.baseline), "estimate": r(s["level"]), "cleanliness_factor": r(s["cf"], 3),
            "drop_pct": r(100.0 * (1.0 - s["cf"]), 1), "threshold_pct": r(100.0 * c["drop_raise"], 1),
            "trend": s["trend"], "slope_per_day": r(s["slope_per_day"]),
            "slope_ci95": [r(s["ci95"][0]), r(s["ci95"][1])], "bins": s["bins"], "n_eff": r(s["n_eff"], 1),
            "hours_to_drop_pct": {str(round(100 * c["prognosis_drop"])): r(s["hours_to_prognosis_drop"], 1)},
            "prognosis": "linear extrapolation of the last trend_h hours",
            "source": "edge_ai Stage 2 regression on verified telemetry (estimated, not measured)",
            "advice": advice, "ts": int(t * 1000)}

    # ------------------------------------------------------------------ persistence
    def checkpoint(self) -> dict:
        return {"t_start": self.t_start, "bin_start": self.bin_start, "obs": self.obs, "bins": self.bins,
                "last_updates": self.last_updates, "baseline": self.baseline, "below_n": self.below_n,
                "raised": self.raised}

    def restore(self, ck: Mapping[str, Any]) -> None:
        self.t_start, self.bin_start = ck.get("t_start"), ck.get("bin_start")
        self.obs = [tuple(o) for o in ck.get("obs", [])]
        self.bins = [tuple(b) for b in ck.get("bins", [])]
        self.last_updates = int(ck.get("last_updates", 0))
        self.baseline = ck.get("baseline")
        self.below_n = int(ck.get("below_n", 0))
        self.raised = bool(ck.get("raised", False))
