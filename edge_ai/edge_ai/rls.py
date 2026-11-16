"""Stage 2 -- recursive least squares with forgetting for the slow parameters theta_t.

Regressions (whole-tank energy balances; mixing and advection cancel out):

  hot tank:   P_heater - C_hot dT_hot_mean/dt = UA_hot (T_hot_mean - T_amb) + (1/COP) Q_cold
              -> theta_hot = [UA_hot, 1/COP]       (joint: both appear linearly)
  cold tank:  C_cold dT_cold_mean/dt + Q_cold    = UA_cold (T_amb - T_cold_mean)
              -> theta_cold = [UA_cold]
              Updated ONLY while pump_2 is known to be off: its flow is not measured,
              so when it runs the extra heat gain is unknown and the sample is skipped
              (P_pump_2 missing -> also skipped).

Samples are averaged over ``RLSConfig.window_s`` windows before differentiating.
Every update exposes the a-priori residual and its variance so a plausibility /
fault check (CUSUM etc.) can be bolted on later via ``RLSUpdate``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from .config import RLSConfig, SiteConfig, ThetaPrior
from .thermal import Theta


@dataclass
class RLSUpdate:
    name: str
    t: float
    phi: np.ndarray
    y: float
    e_prior: float  # y - phi' theta_{k-1}  (innovation)
    s_prior: float  # lam + phi' P phi  (scales e_prior)
    e_post: float  # y - phi' theta_k
    theta: np.ndarray


class RLS:
    """theta_k = theta_{k-1} + K (y - phi' theta_{k-1}),  P_k = (P - K phi' P) / lam."""

    def __init__(self, theta0, P0, lam: float, max_trace: float = math.inf):
        self.theta = np.asarray(theta0, float).copy()
        self.P = np.atleast_2d(np.asarray(P0, float)).copy()
        if self.P.shape == (1, 1) and len(self.theta) > 1:
            self.P = np.eye(len(self.theta)) * self.P[0, 0]
        self.lam, self.max_trace = lam, max_trace

    def update(self, phi, y: float) -> tuple[float, float, float]:
        phi = np.asarray(phi, float)
        e = y - phi @ self.theta
        Pphi = self.P @ phi
        s = self.lam + phi @ Pphi
        K = Pphi / s
        self.theta = self.theta + K * e
        self.P = (self.P - np.outer(K, Pphi)) / self.lam
        self.P = 0.5 * (self.P + self.P.T)
        tr = np.trace(self.P)
        if tr > self.max_trace:  # windup guard when the regressor is not exciting
            self.P *= self.max_trace / tr
        return float(e), float(s), float(y - phi @ self.theta)


@dataclass
class _Window:
    t0: float = math.nan
    n: int = 0
    sums: dict = field(default_factory=dict)

    def add(self, **kv: float) -> None:
        for k, v in kv.items():
            if not math.isnan(v):
                s, c = self.sums.get(k, (0.0, 0))
                self.sums[k] = (s + v, c + 1)
        self.n += 1

    def mean(self, k: str) -> float:
        s, c = self.sums.get(k, (0.0, 0))
        return s / c if c else math.nan

    def complete(self, k: str) -> bool:
        return self.sums.get(k, (0.0, 0))[1] == self.n and self.n > 0


class ThermalParamEstimator:
    """Online UA_hot, UA_cold and COP from the Stage-1 state and measured inputs."""

    def __init__(self, site: SiteConfig, prior: ThetaPrior, cfg: RLSConfig = RLSConfig()):
        self.site, self.cfg, self.prior = site, cfg, prior
        self.hot = RLS([prior.UA_hot, 1.0 / prior.COP], np.diag([cfg.P0_UA, cfg.P0_inv_cop]), cfg.lam, cfg.max_trace)
        self.cold = RLS([prior.UA_cold], [[cfg.P0_UA]], cfg.lam, cfg.max_trace)
        self._win = _Window()
        self._prev: Optional[dict] = None
        self.last: dict[str, RLSUpdate] = {}

    @property
    def theta(self) -> Theta:
        lo, hi = self.cfg.ua_clip
        clo, chi = self.cfg.cop_clip
        inv_cop = self.hot.theta[1]
        cop = 1.0 / inv_cop if inv_cop > 0 else chi
        return Theta(
            UA_hot=float(np.clip(self.hot.theta[0], lo, hi)),
            UA_cold=float(np.clip(self.cold.theta[0], lo, hi)),
            COP=float(np.clip(cop, clo, chi)),
        )

    def theta_by_asset(self) -> dict[str, dict[str, float]]:
        th = self.theta
        s = self.site
        return {
            s.tank_hot.machine_id: {"UA_loss": th.UA_hot},
            s.tank_cold.machine_id: {"UA_loss": th.UA_cold},
            s.chiller.machine_id: {"COP_nominal": th.COP},
        }

    def update(self, t: float, x_temps: np.ndarray, P_heater: float, Q_cold: float,
               T_amb_hot: float, T_amb_cold: float, P_pump_2: float,
               cutoff_tripped: Optional[bool] = None) -> list[RLSUpdate]:
        """Feed one sample (any rate). Returns the RLS updates done at this call (0..2)."""
        s = self.site
        nh = s.n_hot
        wh = np.asarray(s.tank_hot.ua_fractions)
        wc = np.asarray(s.tank_cold.ua_fractions)
        if cutoff_tripped:
            P_heater = 0.0
        pump2_off = (not math.isnan(P_pump_2)) and P_pump_2 < s.pump_2_on_threshold_w
        if math.isnan(self._win.t0):
            self._win.t0 = t
        self._win.add(
            Th=float(np.mean(x_temps[:nh])), Tc=float(np.mean(x_temps[nh:])),
            Lh=float(wh @ x_temps[:nh]), Lc=float(wc @ x_temps[nh:]),
            Ph=P_heater, Qc=Q_cold, Tah=T_amb_hot, Tac=T_amb_cold,
            p2off=1.0 if pump2_off else math.nan,
        )
        if t - self._win.t0 < self.cfg.window_s:
            return []
        w, self._win = self._win, _Window(t0=t)
        cur = {k: w.mean(k) for k in ("Th", "Tc", "Lh", "Lc", "Ph", "Qc", "Tah", "Tac")}
        cur["t"] = 0.5 * (w.t0 + t)
        cur["p2off"] = w.complete("p2off")
        prev, self._prev = self._prev, cur
        if prev is None:
            return []
        dt = cur["t"] - prev["t"]
        mid = {k: 0.5 * (cur[k] + prev[k]) for k in ("Lh", "Lc", "Ph", "Qc", "Tah", "Tac")}
        out: list[RLSUpdate] = []

        # hot tank: [UA_hot, 1/COP]
        y_h = mid["Ph"] - s.tank_hot.capacity * (cur["Th"] - prev["Th"]) / dt
        phi_h = np.array([mid["Lh"] - mid["Tah"], mid["Qc"]])
        if np.all(np.isfinite(phi_h)) and math.isfinite(y_h):
            e, sp, ep = self.hot.update(phi_h, y_h)
            out.append(RLSUpdate("hot", t, phi_h, y_h, e, sp, ep, self.hot.theta.copy()))

        # cold tank: [UA_cold], only when pump_2 known off for both windows
        if cur["p2off"] and prev["p2off"]:
            y_c = s.tank_cold.capacity * (cur["Tc"] - prev["Tc"]) / dt + mid["Qc"]
            phi_c = np.array([mid["Tac"] - mid["Lc"]])
            if np.all(np.isfinite(phi_c)) and math.isfinite(y_c):
                e, sp, ep = self.cold.update(phi_c, y_c)
                out.append(RLSUpdate("cold", t, phi_c, y_c, e, sp, ep, self.cold.theta.copy()))
        for u in out:
            self.last[u.name] = u
        return out
