"""Stage 2: recursive least squares with forgetting for the slow parameters theta_t.

Regressions (whole-tank energy balances, averaged over ``RLSConfig.window_s``;
layer mixing and advection inside a tank cancel out):

  hot tank:   P_heater - Q_out - C_hot dT_hot_mean/dt = UA_hot (T_hot_mean - T_amb_1)
              Q_out = heat leaving through pipe_12, MEASURED by meter_out_1.
              -> theta_hot = [UA_hot]

  cold tank:  C_cold dT_cold_mean/dt = UA_cold (T_amb_2 - T_cold_mean) - COP * Q_drive
              Q_drive = drive heat at meter_in_2 (chiller_1.Q_drive, or recomputed
              from the duty-estimated flow below the YF-S201 range).
              Default (team decision A1): COP is FIXED at COP_nominal ("assumed")
              -> theta_cold = [UA_cold], y = C_cold dT/dt + COP Q_drive.
              ``RLSConfig.estimate_cop=True`` (simulator only) -> theta_cold = [UA_cold, COP].
              On the rig the cold tank is cooled only by the Peltier's few W, so a
              cold-tank COP estimate would not mean COP_nominal there.
              Updated only while pump_2 is known to be off (its cold load is not
              measured), unless ``SiteConfig.cold_rls_requires_pump2_off`` is False.

Every update exposes the a-priori residual (``RLSUpdate``) for a later fault check.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from .config import Measurement, RLSConfig, SiteConfig, ThetaPrior
from .thermal import Theta


@dataclass
class RLSUpdate:
    name: str
    t: float
    phi: np.ndarray
    y: float
    e_prior: float  # y - phi' theta_{k-1}  (innovation)
    s_prior: float  # lam + phi' P phi
    e_post: float
    theta: np.ndarray


class RLS:
    """theta_k = theta_{k-1} + K (y - phi' theta_{k-1}),  P_k = (P - K phi' P) / lam."""

    def __init__(self, theta0, P0, lam: float, max_trace: float = math.inf):
        self.theta = np.asarray(theta0, float).copy()
        self.P = np.atleast_2d(np.asarray(P0, float)).copy()
        if self.P.shape == (1, 1) and len(self.theta) > 1:
            self.P = np.eye(len(self.theta)) * self.P[0, 0]
        self.lam, self.max_trace = lam, max_trace
        self.n_updates = 0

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
        self.n_updates += 1
        return float(e), float(s), float(y - phi @ self.theta)


@dataclass
class _Window:
    t0: float = math.nan
    n: int = 0
    sums: dict = field(default_factory=dict)

    def add(self, **kv: float) -> None:
        for k, v in kv.items():
            if math.isfinite(v):
                s, c = self.sums.get(k, (0.0, 0))
                self.sums[k] = (s + v, c + 1)
        self.n += 1

    def mean(self, k: str) -> float:
        s, c = self.sums.get(k, (0.0, 0))
        return s / c if c else math.nan

    def complete(self, k: str) -> bool:
        return self.n > 0 and self.sums.get(k, (0.0, 0))[1] == self.n


class ThermalParamEstimator:
    """Online UA_hot, UA_cold and COP from the Stage-1 state and measured inputs."""

    def __init__(self, site: SiteConfig, prior: ThetaPrior, cfg: RLSConfig = RLSConfig()):
        self.site, self.cfg, self.prior = site, cfg, prior
        self.hot = RLS([prior.UA_hot], [[cfg.P0_UA]], cfg.lam, cfg.max_trace)
        if cfg.estimate_cop:
            self.cold = RLS([prior.UA_cold, prior.COP], np.diag([cfg.P0_UA, cfg.P0_cop]), cfg.lam, cfg.max_trace)
        else:
            self.cold = RLS([prior.UA_cold], [[cfg.P0_UA]], cfg.lam, cfg.max_trace)
        self._win = _Window()
        self._prev: Optional[dict] = None
        self.last: dict[str, RLSUpdate] = {}

    @property
    def theta(self) -> Theta:
        lo, hi = self.cfg.ua_clip
        clo, chi = self.cfg.cop_clip
        return Theta(
            UA_hot=float(np.clip(self.hot.theta[0], lo, hi)),
            UA_cold=float(np.clip(self.cold.theta[0], lo, hi)),
            COP=float(np.clip(self.cold.theta[1], clo, chi)) if self.cfg.estimate_cop else self.prior.COP,
        )

    def theta_by_asset(self) -> dict[str, dict[str, dict]]:
        """{machine: {param: {"value", "theta_source"}}}; theta_source "rls" or "assumed"."""
        th, s = self.theta, self.site
        cop_src = "rls" if self.cfg.estimate_cop else "assumed"
        return {
            s.tank_hot.machine_id: {"UA_loss": {"value": th.UA_hot, "theta_source": "rls"}},
            s.tank_cold.machine_id: {"UA_loss": {"value": th.UA_cold, "theta_source": "rls"}},
            s.chiller.machine_id: {"COP_nominal": {"value": th.COP, "theta_source": cop_src},
                                   "HX_drive_UA": {"value": s.chiller.UA_drive_prior, "theta_source": "assumed"}},
        }

    def update(self, t: float, x_temps: np.ndarray, m: Measurement) -> list[RLSUpdate]:
        """Feed one sample (any rate). Returns the RLS updates done at this call (0..2)."""
        s = self.site
        nh, nT = s.n_hot, s.n_temps
        wh = np.asarray(s.tank_hot.ua_fractions)
        wc = np.asarray(s.tank_cold.ua_fractions)
        P_h = 0.0 if m.cutoff_tripped else m.P_heater
        q_out = m.Q_out_hot
        p2 = m.pump_2_duty
        pump2_off = math.isfinite(p2) and p2 < s.pump_2_on_duty
        cold_ok = pump2_off or not s.cold_rls_requires_pump2_off
        if math.isnan(self._win.t0):
            self._win.t0 = t
        self._win.add(
            Th=float(np.mean(x_temps[:nh])), Tc=float(np.mean(x_temps[nh:nT])),
            Lh=float(wh @ x_temps[:nh]), Lc=float(wc @ x_temps[nh:nT]),
            Ph=P_h, Qo=q_out, Qd=m.Q_drive, Tah=m.T_amb_hot, Tac=m.T_amb_cold,
            cold_ok=1.0 if cold_ok else math.nan,
        )
        if t - self._win.t0 < self.cfg.window_s:
            return []
        w, self._win = self._win, _Window(t0=t)
        keys = ("Th", "Tc", "Lh", "Lc", "Ph", "Qo", "Qd", "Tah", "Tac")
        cur = {k: w.mean(k) for k in keys}
        cur["t"] = 0.5 * (w.t0 + t)
        cur["cold_ok"] = w.complete("cold_ok")
        # inputs must be (almost) complete in the window, else the balance is biased
        cur["hot_inputs_ok"] = all(w.sums.get(k, (0, 0))[1] >= 0.8 * w.n for k in ("Ph", "Qo", "Tah"))
        cur["cold_inputs_ok"] = all(w.sums.get(k, (0, 0))[1] >= 0.8 * w.n for k in ("Qd", "Tac"))
        prev, self._prev = self._prev, cur
        if prev is None:
            return []
        dt = cur["t"] - prev["t"]
        mid = {k: 0.5 * (cur[k] + prev[k]) for k in keys}
        out: list[RLSUpdate] = []

        if cur["hot_inputs_ok"] and prev["hot_inputs_ok"]:
            y = mid["Ph"] - mid["Qo"] - s.tank_hot.capacity * (cur["Th"] - prev["Th"]) / dt
            phi = np.array([mid["Lh"] - mid["Tah"]])
            if np.all(np.isfinite(phi)) and math.isfinite(y):
                e, sp, ep = self.hot.update(phi, y)
                out.append(RLSUpdate("hot", t, phi, y, e, sp, ep, self.hot.theta.copy()))

        if cur["cold_ok"] and prev["cold_ok"] and cur["cold_inputs_ok"] and prev["cold_inputs_ok"]:
            y = s.tank_cold.capacity * (cur["Tc"] - prev["Tc"]) / dt
            if self.cfg.estimate_cop:
                phi = np.array([mid["Tac"] - mid["Lc"], -mid["Qd"]])
            else:
                y = y + self.prior.COP * mid["Qd"]
                phi = np.array([mid["Tac"] - mid["Lc"]])
            if np.all(np.isfinite(phi)) and math.isfinite(y):
                e, sp, ep = self.cold.update(phi, y)
                out.append(RLSUpdate("cold", t, phi, y, e, sp, ep, self.cold.theta.copy()))
        for u in out:
            self.last[u.name] = u
        return out
