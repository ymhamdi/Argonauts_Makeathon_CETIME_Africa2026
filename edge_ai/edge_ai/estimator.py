"""Stages 1-2 for the stack's rig: Kalman filter on the tank temperatures and RLS on the
parameters that are identifiable from verified telemetry (docs/edge-ai/MISMATCH_PLAN.md).

Stage 1  x = [hot-tank layers top -> bottom (as many as the contract has), T_cold],
         model = rig_model.Rig (edge_ai.rig.discrete_model), inputs = measured P_heater,
         P_peltier, pump_1 flow (meter_out_1.flow, the shared sensor) and both ambients.
Stage 2  RLS with forgetting (Haffouz's ``rls.RLS`` core) on 60 s window means:
         - UA_hot:   P_heat - C_hot dT_mean/dt - Q_sent = UA_hot (T_mean - T_amb1),
                     Q_sent = G (T_supply - T_return) at meter_out_1
         - UA_drive: Q_drive (node 2 ESP32 estimate) = UA_drive (T_drive - T_amb2)
         - UA_leg:   supply leg, T_s2 - T_amb1 = exp(-UA_leg / G) (T_s1 - T_amb1)
         - cold:     C_cold dT_c/dt = UA_cold_eff lift - eta0 P_pelt + slope lift P_pelt
         COP is NOT estimated: the ESP32 derives Q_cold from COP_used, so that regression
         would only give the constant back (mismatch 2). rig_model's K_MIX and
         HEATER_TO_TOP are used as they are (not identifiable without more sensors).
Every estimate is clipped to [0.25, 4] x its prior (guard against poorly excited data).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional

import numpy as np

from .rig import RigSpec, RigTheta, discrete_model, with_theta
from .rls import RLS

Window = Mapping[str, Mapping[str, Any]]


@dataclass
class EstStep:
    t: float
    x: np.ndarray
    innovation: np.ndarray
    nis: float
    n_used: int
    theta: RigTheta
    held: tuple[str, ...] = ()


@dataclass
class _Acc:
    t0: float = math.nan
    n: int = 0
    sums: dict = field(default_factory=dict)

    def add(self, t: float, **kv: float) -> None:
        if math.isnan(self.t0):
            self.t0 = t
        for k, v in kv.items():
            if v is not None and math.isfinite(v):
                s, c = self.sums.get(k, (0.0, 0))
                self.sums[k] = (s + v, c + 1)
        self.n += 1

    def mean(self, k: str) -> float:
        s, c = self.sums.get(k, (0.0, 0))
        return s / c if c else math.nan


class RigEstimator:
    def __init__(self, spec: RigSpec, prior: RigTheta, *, lam: float = 0.995, window_s: float = 60.0,
                 q_temp: float = 2e-4, r_temp: float = 0.05 ** 2, P0: float = 1.0):
        self.spec, self.prior = spec, prior
        self.theta = prior
        self.window_s = window_s
        self.q, self.r = q_temp, r_temp
        self.x: Optional[np.ndarray] = None
        self.n = spec.n_layers + 1
        self.ic = spec.ix_cold
        self.P = np.eye(self.n) * P0
        self.t = math.nan
        self.last: dict[str, float] = {}
        self.cutoff: Optional[bool] = None
        self.acc = _Acc()
        self.prev_win: Optional[dict] = None
        self.rls = {
            "UA_hot": RLS([prior.UA_hot], [[1.0]], lam, max_trace=1e3),
            "UA_drive": RLS([prior.UA_drive], [[10.0]], lam, max_trace=1e3),
            "UA_leg": RLS([prior.UA_leg], [[0.1]], lam, max_trace=1e3),
            "cold": RLS([prior.UA_cold_eff, prior.eta0, prior.eta_slope], np.diag([0.5, 0.5, 1e-3]), lam,
                        max_trace=1e3),
        }
        self.n_updates = {k: 0 for k in self.rls}
        # the last raw regression pair (t, phi, y) of each scalar RLS: edge_ai.health tests trends on
        # these (nearly independent), not on the smoothed RLS estimate
        self.last_obs: dict[str, tuple[float, float, float]] = {}

    # ------------------------------------------------------------------ inputs
    def _in(self, name: str, v: float, held: list[str], fallback: float = math.nan) -> float:
        if v is not None and math.isfinite(v):
            self.last[name] = v
            return v
        held.append(name)
        return self.last.get(name, fallback)

    def inputs(self, vals: Window, held: list[str]) -> dict[str, float]:
        g = lambda r: self.spec.get(vals, r)  # noqa: E731
        cut = vals.get(self.spec.names["cutoff"][0], {}).get(self.spec.names["cutoff"][1])
        if cut is not None:
            self.cutoff = bool(cut)
        return {
            "P_heat": self._in("P_heat", g("P_heat"), held, 0.0),
            "P_pelt": self._in("P_pelt", g("P_pelt"), held, 0.0),
            "flow": self._in("flow", g("flow_out"), held, 0.0),
            "Ta1": self._in("Ta1", g("T_amb_hot"), held, 25.0),
            "Ta2": self._in("Ta2", g("T_amb_cold"), held, 25.0),
            "T_s1": g("T_supply_out"), "T_r1": g("T_return_out"), "T_s2": g("T_supply_in"),
            "T_drive": self._in("T_drive", g("T_drive"), held),
            "chiller_duty": self._in("chiller_duty", g(f"duty:{self.spec.chiller}"), held, 0.0),
            "Q_drive": g("Q_drive"), "Q_cold": g("Q_cold"),
        }

    # ------------------------------------------------------------------ main
    def update(self, vals: Window, t: float) -> Optional[EstStep]:
        """Ingest one 5 s window (values as signed by the boards) ending at time t (s)."""
        held: list[str] = []
        u = self.inputs(vals, held)
        y = self.spec.layers(vals)
        if self.x is None:
            if np.all(np.isnan(y)):
                return None
            self.x = np.where(np.isnan(y), np.nanmean(y), y)
            self.t = t
            return EstStep(t, self.x.copy(), np.full(self.n, np.nan), math.nan, int((~np.isnan(y)).sum()),
                           self.theta, tuple(held))
        dt = t - self.t
        if dt <= 0:
            return None
        self.t = t
        # ---- Stage 1: predict with the inputs of this window, correct with its temperatures
        lift = u["Ta2"] - self.x[self.ic]
        dm = discrete_model(self.spec, self.theta, u["flow"], lift, dt)
        uu = np.array([u["P_heat"], u["P_pelt"], u["Ta1"], u["Ta2"]])
        x_prior = dm.A @ self.x + dm.B @ uu + dm.c
        P_prior = dm.A @ self.P @ dm.A.T + np.eye(self.n) * self.q * dt
        ok = ~np.isnan(y)
        innov = np.full(self.n, np.nan)
        nis = math.nan
        if ok.any():
            H = np.eye(self.n)[ok]
            R = np.eye(int(ok.sum())) * self.r
            S = H @ P_prior @ H.T + R
            K = np.linalg.solve(S, H @ P_prior).T
            nu = y[ok] - H @ x_prior
            self.x = x_prior + K @ nu
            IKH = np.eye(self.n) - K @ H
            self.P = IKH @ P_prior @ IKH.T + K @ R @ K.T
            innov[ok] = nu
            nis = float(nu @ np.linalg.solve(S, nu))
        else:
            self.x, self.P = x_prior, P_prior
        self.P = 0.5 * (self.P + self.P.T)
        # ---- Stage 2: window means, then one RLS step per completed window
        nl = self.ic
        Tm = float(np.nanmean(y[:nl])) if ok[:nl].all() else math.nan  # all layers: C_hot dT_mean is the stored heat
        self.acc.add(t, Tm=Tm, Tc=y[nl], **{k: v for k, v in u.items()})
        if t - self.acc.t0 >= self.window_s:
            self._rls_step(t)
            self.acc = _Acc()
        return EstStep(t, self.x.copy(), innov, nis, int(ok.sum()), self.theta, tuple(held))

    def _rls_step(self, t: float) -> None:
        a = self.acc
        cur = {k: a.mean(k) for k in ("Tm", "Tc", "P_heat", "P_pelt", "flow", "Ta1", "Ta2", "T_s1", "T_r1",
                                       "T_s2", "T_drive", "Q_drive")}
        cur["t"] = t
        prev, self.prev_win = self.prev_win, cur
        if prev is None:
            return
        dt = cur["t"] - prev["t"]
        mid = {k: 0.5 * (cur[k] + prev[k]) for k in cur if k != "t"}
        sp, th = self.spec, self.theta
        G = sp.flow_W_per_K(mid["flow"])
        fin = lambda *ks: all(math.isfinite(mid[k]) for k in ks)  # noqa: E731
        # Only window pairs with steady inputs: across a duty change the window means do not
        # balance (1.5 h PlantSim run, 2026-11-16: such pairs gave UA_hot samples of -2 W/K
        # against a true 0.5 and dragged the estimate to 0.34).
        steady = lambda k, tol: math.isfinite(cur[k] - prev[k]) and abs(cur[k] - prev[k]) <= tol  # noqa: E731
        hot_steady = steady("P_heat", 10.0) and steady("flow", 0.05)
        cold_steady = steady("P_pelt", 3.0)
        # hot tank energy balance
        if hot_steady and fin("Tm", "P_heat", "Ta1", "T_s1", "T_r1") and math.isfinite(cur["Tm"] - prev["Tm"]):
            dTm = (cur["Tm"] - prev["Tm"]) / dt
            q_sent = G * (mid["T_s1"] - mid["T_r1"])
            phi = mid["Tm"] - mid["Ta1"]
            if abs(phi) > 3.0:
                self.rls["UA_hot"].update([phi], mid["P_heat"] - sp.C_hot * dTm - q_sent)
                self.n_updates["UA_hot"] += 1
        # drive exchanger at node 2
        if hot_steady and G > 1.0 and fin("Q_drive", "T_drive", "Ta2") and mid["T_drive"] - mid["Ta2"] > 3.0:
            self.rls["UA_drive"].update([mid["T_drive"] - mid["Ta2"]], mid["Q_drive"])
            self.last_obs["UA_drive"] = (t, mid["T_drive"] - mid["Ta2"], mid["Q_drive"])
            self.n_updates["UA_drive"] += 1
        # supply leg of pipe_12
        if hot_steady and G > 1.0 and fin("T_s1", "T_s2", "Ta1"):
            r = (mid["T_s2"] - mid["Ta1"]) / (mid["T_s1"] - mid["Ta1"]) if mid["T_s1"] - mid["Ta1"] > 5.0 else math.nan
            if math.isfinite(r) and 0.0 < r < 1.0:
                self.rls["UA_leg"].update([1.0], -G * math.log(r))
                self.n_updates["UA_leg"] += 1
        # cold tank
        if cold_steady and fin("Tc", "Ta2", "P_pelt") and math.isfinite(cur["Tc"] - prev["Tc"]):
            lift = mid["Ta2"] - mid["Tc"]
            y = sp.C_cold * (cur["Tc"] - prev["Tc"]) / dt
            self.rls["cold"].update([lift, -mid["P_pelt"], lift * mid["P_pelt"]], y)
            self.n_updates["cold"] += 1
        self.theta = self._theta()

    def _theta(self) -> RigTheta:
        pr = self.prior
        clip = lambda v, p: float(min(max(v, 0.25 * p), 4.0 * p)) if math.isfinite(v) else p  # noqa: E731
        c = self.rls["cold"].theta
        return with_theta(
            pr,
            UA_hot=clip(self.rls["UA_hot"].theta[0], pr.UA_hot),
            UA_drive=clip(self.rls["UA_drive"].theta[0], pr.UA_drive),
            UA_leg=clip(self.rls["UA_leg"].theta[0], pr.UA_leg),
            UA_cold_eff=clip(c[0], pr.UA_cold_eff),
            eta0=clip(c[1], pr.eta0),
            eta_slope=clip(c[2], pr.eta_slope),
        )

    # ------------------------------------------------------------------ persistence
    def checkpoint(self) -> dict:
        return {"t": self.t, "x": None if self.x is None else self.x.tolist(), "P": self.P.tolist(),
                "theta": self.theta.to_dict(), "last": self.last, "cutoff": self.cutoff,
                "rls": {k: {"theta": r.theta.tolist(), "P": r.P.tolist()} for k, r in self.rls.items()},
                "n_updates": self.n_updates}

    def restore(self, ck: Mapping[str, Any]) -> None:
        self.t = float(ck["t"])
        self.x = None if ck["x"] is None else np.asarray(ck["x"], float)
        self.P = np.asarray(ck["P"], float)
        self.last = dict(ck["last"])
        self.cutoff = ck["cutoff"]
        for k, r in ck["rls"].items():
            self.rls[k].theta = np.asarray(r["theta"], float)
            self.rls[k].P = np.asarray(r["P"], float)
        self.n_updates = dict(ck["n_updates"])
        self.theta = self._theta()
