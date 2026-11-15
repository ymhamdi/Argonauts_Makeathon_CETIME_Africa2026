"""Heat-optimisation MPC (decision layer, not a trained model).

Receding horizon: every ``MPCConfig.dt`` (default 15 min) solve over ``horizon``
steps, apply only the first step's setpoints.

Decision variables per step k:
    P_heater[k] in [0, P_max]          (forced to 0 over the horizon if cutoff_tripped)
    Q_cold[k]   in [0, Q_cold_eff_max] (chiller dispatch; pump_1 flow follows from it)
    z[k] in {0,1}                      chiller asked to run

Model: the same RC model as Stage 1, ZOH-discretised at ``dt``, parameters theta_t from
Stage 2, cold-tank disturbance d_cold[k] from the Stage-3 forecast (or held Stage-1
estimate). Advection is linearised at one pump_1 flow over the horizon.

Why MILP, not QP: "T_drive >= T_drive_min whenever the chiller runs" is a conditional
(disjunctive) constraint -> needs the binary z[k] (big-M). The rest is linear, so the
exact problem is a small MILP; HiGHS solves it and ships with cvxpy/scipy (no extra
dependency). Pass ``chiller_schedule`` to fix z: the problem becomes convex and is
solved with OSQP.

pump_2 has no flow sensor: it is NOT a decision variable and its flow never appears.
Its thermal effect is the unknown disturbance d_cold, estimated by Stage 1.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Optional

import cvxpy as cp
import numpy as np

from .config import CP_WATER, LPM_TO_M3S, RHO_WATER, SiteConfig
from .thermal import IU_D, IU_PH, IU_QC, IU_TAC, IU_TAH, Theta, discrete_model


@dataclass(frozen=True)
class MPCConfig:
    dt: float = 900.0  # s, re-solve period and step length
    horizon: int = 24  # steps (24 x 15 min = 6 h)
    w_use: float = 1.0  # cost per K per step outside the usable band (>> one heater step ~0.04)
    w_safety: float = 10.0  # cost per K per step outside the safety band (larger breaks OSQP conditioning)
    w_move: float = 1e-5  # cost per W of setpoint change (L1, keeps it a MILP)
    big_m: float = 200.0  # K
    use_backoff_K: float = 1.0  # tighten usable bands by this margin (plan-model mismatch, 15-min ZOH)
    w_reg: float = 1e-3  # quadratic regulariser (scaled units), OSQP fixed-schedule path only
    cutoff_missing_is_tripped: bool = True  # unknown interlock bit -> treat as tripped
    time_limit_s: float = 30.0


@dataclass
class MPCInputs:
    T0: np.ndarray  # Stage-1 temperatures now (n_temps,)
    theta: Theta  # Stage-2 parameters
    price: np.ndarray  # electricity price per kWh, (H,)
    T_amb_hot: np.ndarray | float
    T_amb_cold: np.ndarray | float
    d_cold: np.ndarray | float = 0.0  # W, unmodelled cold-tank heat gain (pump_2 branch)
    cutoff_tripped: Optional[bool] = None
    T_drive_meas: float = math.nan
    flow_lin_lpm: float = 0.0  # pump_1 flow used to linearise advection
    chiller_schedule: Optional[np.ndarray] = None  # fixed z (bool, (H,)) -> convex / OSQP
    prev_P_heater: float = 0.0
    prev_Q_cold: float = 0.0


@dataclass
class MPCResult:
    ok: bool
    status: str
    solver: str
    solve_time_s: float
    P_heater: np.ndarray
    Q_cold: np.ndarray
    chiller_on: np.ndarray
    flow_1_lpm: np.ndarray
    T_pred: np.ndarray  # (H+1, n_temps)
    energy_cost: float = math.nan
    objective: float = math.nan
    max_use_violation_K: float = math.nan
    max_safety_violation_K: float = math.nan
    notes: list[str] = field(default_factory=list)

    def setpoints(self, site: SiteConfig) -> dict:
        """First-step setpoints keyed by contract machine id. pump_2 is deliberately absent."""
        return {
            site.heater.machine_id: {site.heater.power_var: float(self.P_heater[0])},
            site.chiller.machine_id: {"run": bool(self.chiller_on[0]), site.chiller.q_cold_var: float(self.Q_cold[0])},
            site.pump_1.machine_id: {site.pump_1.flow_var or "flow": float(self.flow_1_lpm[0])},
        }


def _vec(v, H: int) -> np.ndarray:
    """Scalar -> constant profile; short array -> last value held to the horizon."""
    a = np.asarray(v, float)
    if a.ndim == 0:
        return np.full(H, float(a))
    a = a.ravel()[:H]
    if len(a) == 0:
        raise ValueError("empty profile")
    return np.r_[a, np.full(H - len(a), a[-1])]


class HeatMPC:
    def __init__(self, site: SiteConfig, cfg: MPCConfig = MPCConfig()):
        self.site, self.cfg = site, cfg

    def _q_per_flow(self, theta: Theta) -> float:
        """W of cold per L/min of pump_1 flow at the nominal drive-side temperature drop."""
        return theta.COP * RHO_WATER * CP_WATER * LPM_TO_M3S * self.site.chiller.drive_dT_nominal

    def safe_fallback(self, H: int, T0: np.ndarray, status: str, notes: list[str]) -> MPCResult:
        z = np.zeros(H)
        return MPCResult(False, status, "none", 0.0, z, z.copy(), z.astype(bool), z.copy(),
                         np.repeat(np.asarray(T0, float)[None], H + 1, 0), notes=notes)

    def solve(self, inp: MPCInputs) -> MPCResult:
        s, c = self.site, self.cfg
        ch, H, nh, n = s.chiller, c.horizon, s.n_hot, s.n_temps
        notes: list[str] = []
        th = inp.theta
        T0 = np.asarray(inp.T0, float)
        if T0.shape != (n,) or not np.all(np.isfinite(T0)):
            return self.safe_fallback(H, np.nan_to_num(T0), "bad_state", ["x_t missing or non-finite"])
        price = _vec(inp.price, H)
        Tah, Tac = _vec(inp.T_amb_hot, H), _vec(inp.T_amb_cold, H)
        d = np.nan_to_num(_vec(inp.d_cold, H), nan=0.0)

        dm = discrete_model(s, th, inp.flow_lin_lpm, c.dt)
        A, B = dm.A, dm.B

        # ---- interlock
        tripped = inp.cutoff_tripped
        if tripped is None:
            tripped = c.cutoff_missing_is_tripped
            notes.append(f"cutoff_tripped unknown -> treated as {'tripped' if tripped else 'clear'}")
        P_ub = 0.0 if tripped else s.heater.P_max

        q_per_flow = self._q_per_flow(th)
        Qc_max = min(ch.Q_cold_max, q_per_flow * s.pump_1.flow_max_lpm)

        # Decision variables are scaled to [0, 1] (p = P/P_max, q = Q_cold/Qc_max) and the
        # objective to "one full-heater step at peak price" -- OSQP needs this conditioning.
        Pmax, Qmax = s.heater.P_max, max(Qc_max, 1e-9)
        p = cp.Variable(H, nonneg=True)
        q = cp.Variable(H, nonneg=True)
        P, Qc = Pmax * p, Qmax * q
        T = cp.Variable((n, H + 1))
        fixed = inp.chiller_schedule is not None
        z = np.asarray(inp.chiller_schedule, float)[:H] if fixed else cp.Variable(H, boolean=True)

        # ---- T_drive >= T_drive_min whenever z[k] = 1 (start and end of each step).
        # Step 0 starts at the *measured* T_drive when available.
        T_drive_now = inp.T_drive_meas if math.isfinite(inp.T_drive_meas) else T0[0] + ch.T_drive_offset
        allowed0 = T_drive_now >= ch.T_drive_min
        if fixed and z[0] > 0 and not allowed0:
            z = z.copy()
            z[0] = 0.0
            notes.append("chiller_schedule[0]=1 but T_drive < T_drive_min: forced off")

        W = np.vstack([Tah, Tac, d])  # exogenous inputs, (3, H)
        Bw = B[:, [IU_TAH, IU_TAC, IU_D]]
        row = lambda v: cp.reshape(v, (1, H), order="C")
        cons = [
            T[:, 0] == T0,
            T[:, 1:] == A @ T[:, :-1] + B[:, [IU_PH]] @ row(P) + B[:, [IU_QC]] @ row(Qc) + Bw @ W,
            p <= P_ub / Pmax,
            q <= z,
        ]
        top = T[0, :] + ch.T_drive_offset
        M = c.big_m
        if not fixed and not allowed0:
            cons.append(z[0] == 0)
        cons.append(top[1:] >= ch.T_drive_min - M * (1 - z))  # end of step k
        if H > 1:
            cons.append(top[1:H] >= ch.T_drive_min - M * (1 - z[1:]))  # start of step k >= 1

        # ---- temperature bands (soft)
        lo_s = np.array([s.tank_hot.safety.lo] * nh + [s.tank_cold.safety.lo] * s.n_cold)
        hi_s = np.array([s.tank_hot.safety.hi] * nh + [s.tank_cold.safety.hi] * s.n_cold)
        lo_u = np.array([s.tank_hot.use.lo] * nh + [s.tank_cold.use.lo] * s.n_cold) + c.use_backoff_K
        hi_u = np.array([s.tank_hot.use.hi] * nh + [s.tank_cold.use.hi] * s.n_cold) - c.use_backoff_K
        slack_s = cp.Variable((n, H), nonneg=True)
        slack_u = cp.Variable((n, H), nonneg=True)
        Tf = T[:, 1:]
        for lo, hi, sl in ((lo_s, hi_s, slack_s), (lo_u, hi_u, slack_u)):
            fin_lo, fin_hi = np.isfinite(lo), np.isfinite(hi)
            if fin_lo.any():
                cons.append(Tf[fin_lo] >= lo[fin_lo][:, None] - sl[fin_lo])
            if fin_hi.any():
                cons.append(Tf[fin_hi] <= hi[fin_hi][:, None] + sl[fin_hi])

        # ---- cost: electricity (heater + chiller parasitic + estimated pump_1 power)
        pump_w_per_wcold = s.pump_1.P_nominal / (s.pump_1.flow_max_lpm * q_per_flow)
        el = P + (ch.el_per_w_cold + pump_w_per_wcold) * Qc
        kwh = el * c.dt / 3.6e6
        energy_cost = price @ kwh
        cost_ref = max(float(price.max()), 1e-9) * Pmax * c.dt / 3.6e6
        move = cp.abs(P[0] - inp.prev_P_heater) + cp.abs(Qc[0] - inp.prev_Q_cold)
        if H > 1:
            move = move + cp.sum(cp.abs(cp.diff(P))) + cp.sum(cp.abs(cp.diff(Qc)))
        obj = (energy_cost + c.w_use * cp.sum(slack_u) + c.w_safety * cp.sum(slack_s) + c.w_move * move) / cost_ref
        if fixed:  # strictly convex QP for OSQP (LPs converge poorly in ADMM)
            obj = obj + c.w_reg * (cp.sum_squares(p) + cp.sum_squares(q) + cp.sum_squares(slack_u) + cp.sum_squares(slack_s))
        prob = cp.Problem(cp.Minimize(obj), cons)

        solver = "OSQP" if fixed else "HIGHS"
        t0 = time.perf_counter()
        try:
            if fixed:
                prob.solve(solver=cp.OSQP, eps_abs=1e-6, eps_rel=1e-6, max_iter=50000, polishing=True)
            else:
                prob.solve(solver=cp.HIGHS, time_limit=c.time_limit_s)
        except cp.SolverError as e:
            return self.safe_fallback(H, T0, "solver_error", notes + [str(e)])
        dt_s = time.perf_counter() - t0
        if prob.status not in (cp.OPTIMAL, cp.OPTIMAL_INACCURATE) or p.value is None:
            return self.safe_fallback(H, T0, prob.status, notes)

        zv = np.asarray(z.value if not fixed else z, float).round().astype(bool)
        Pv = np.clip(P.value, 0.0, P_ub)
        Qv = np.where(zv, np.clip(Qc.value, 0.0, Qc_max), 0.0)
        flow = np.where(zv, np.clip(Qv / q_per_flow, 0.0, s.pump_1.flow_max_lpm), 0.0)
        return MPCResult(
            ok=True, status=prob.status, solver=solver, solve_time_s=dt_s,
            P_heater=Pv, Q_cold=Qv, chiller_on=zv, flow_1_lpm=flow, T_pred=np.asarray(T.value).T,
            energy_cost=float(energy_cost.value), objective=float(prob.value),
            max_use_violation_K=float(slack_u.value.max()), max_safety_violation_K=float(slack_s.value.max()),
            notes=notes + ([f"solver status {prob.status}"] if prob.status != cp.OPTIMAL else []),
        )
