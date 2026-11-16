"""Heat-optimisation MPC (decision layer, not a trained model).

Receding horizon: every ``MPCConfig.dt`` (default = contract ``decision_period_s``,
300 s) solve over ``horizon`` steps, apply only the first step.

Decision variables per step k:
    P_heater[k] in [0, P_max]        forced to 0 over the horizon if cutoff_tripped
    Q_drive[k]  in [0, Q_drive_max]  drive heat sent to chiller_1 (cold = COP * Q_drive)
    z[k] in {0,1}                    chiller asked to run

Model: the Stage-1 RC model, ZOH at ``dt``, theta_t from Stage 2, loop closed as a
heat draw (hot tank loses Q_drive / (1 - pipe loss)), advection linearised at the
measured pump_1 flow. Exogenous: T_amb per site, d_cold (pump_2 cold load) and
d_hot (heat demand) from Stage 3 / Stage 1.

Why MILP, not QP: "T_drive >= T_drive_min whenever the chiller runs" is a conditional
constraint -> binary z[k] with big-M. Everything else is linear, so the exact
problem is a small MILP, solved with HiGHS (bundled with cvxpy/scipy). With a fixed
``chiller_schedule`` it is convex and solved with OSQP (CLARABEL if OSQP stalls).

Output: ``MPCResult.duties`` = the duty (0..1) per actuator for ``setpoint_request``
(heater_1, pump_1, chiller_1). pump_2 is NOT commanded: it is the scripted cold demand
(data/demand_pattern.py); the MPC sees it only as the d_cold forecast it pre-cools for.

Hot tank: the upper bound is ``tank_hot.safety.hi`` <= ``SiteConfig.hot_plan_max_C`` (55 degC).
The STM32 (59) and KSD301 (60) cutoffs are never part of the plan.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Optional

import cvxpy as cp
import numpy as np

from .config import SiteConfig
from .thermal import (IU_DC, IU_DH, IU_PH, IU_QD, IU_QOUT, IU_TAC, IU_TAH, Theta, discrete_model, drive_heat,
                      flow_for_drive_heat, loop_conductance)

MIN_FLOW_LPM = 0.1  # below this the pipe is stagnant and T_drive does not show the tank


@dataclass(frozen=True)
class MPCConfig:
    dt: float = 300.0  # s, = control.decision_period_s
    horizon: int = 24  # steps (24 x 5 min = 2 h)
    w_use: float = 1.0  # cost per K per step outside the usable band
    w_safety: float = 10.0  # cost per K per step outside the safety band (larger breaks OSQP conditioning)
    w_move: float = 1e-5  # cost per W of setpoint change (L1, keeps it a MILP)
    big_m: float = 200.0  # K
    drive_margin_K: float = 1.0  # plan T_drive this far above T_drive_min (pipe loss, sensor error)
    # Cold tank: plan this far below its usable limit (12 -> 10.5 degC, A4): plan/model mismatch,
    # 5-min decisions vs a 1 L tank warming ~0.6 K/min under the 40 W demand.
    cold_backoff_K: float = 1.5
    w_reg: float = 1e-3  # quadratic regulariser (scaled units), OSQP fixed-schedule path only
    cutoff_missing_is_tripped: bool = True
    time_limit_s: float = 30.0


@dataclass
class MPCInputs:
    T0: np.ndarray  # Stage-1 temperatures now (n_temps,)
    theta: Theta  # Stage-2 parameters
    price: np.ndarray  # electricity price per kWh, (H,)
    T_amb_hot: np.ndarray | float
    T_amb_cold: np.ndarray | float
    d_cold: np.ndarray | float = 0.0  # W, cold load (pump_2 branch, unmeasured)
    d_hot: np.ndarray | float = 0.0  # W, heat demand drawn from the hot tank
    cutoff_tripped: Optional[bool] = None
    T_drive_meas: float = math.nan
    flow_meas_lpm: float = 0.0  # pump_1 flow now (linearisation + stagnant-pipe check)
    Q_drive_max: Optional[float] = None  # W, what the exchanger can take now (None -> config)
    chiller_schedule: Optional[np.ndarray] = None  # fixed z -> convex / OSQP
    prev_P_heater: float = 0.0
    prev_Q_drive: float = 0.0


@dataclass
class MPCResult:
    ok: bool
    status: str
    solver: str
    solve_time_s: float
    P_heater: np.ndarray
    Q_drive: np.ndarray
    chiller_on: np.ndarray
    T_pred: np.ndarray  # (H+1, n_temps)
    Q_cold: np.ndarray = field(default_factory=lambda: np.zeros(0))  # COP * Q_drive (prediction)
    duties: dict = field(default_factory=dict)  # first step, contract machine id -> duty 0..1
    energy_cost: float = math.nan
    objective: float = math.nan
    max_use_violation_K: float = math.nan
    max_safety_violation_K: float = math.nan
    notes: list[str] = field(default_factory=list)

    def setpoint_requests(self, plan_id: str = "mpc") -> dict:
        """Payloads for argonauts.<site>.<machine>.setpoint_request (docs/models.md §1)."""
        return {m: {"value": round(float(v), 4), "plan_id": plan_id} for m, v in self.duties.items()}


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
    def __init__(self, site: SiteConfig, cfg: Optional[MPCConfig] = None):
        self.site = site
        self.cfg = cfg or MPCConfig(dt=site.decision_period_s)
        if site.tank_hot.safety.hi > site.hot_plan_max_C:  # SiteConfig checks too; MPC must never plan above
            raise ValueError("hot-tank planning bound above 55 degC")

    def safe_duties(self) -> dict:
        s = self.site
        return {s.heater.machine_id: 0.0, s.pump_1.machine_id: self._idle_pump_duty(), s.chiller.machine_id: 0.0}

    def _idle_pump_duty(self) -> float:
        f = self.site.chiller.pump_idle_flow_lpm
        return self.site.pump_1.duty_for_flow(f) if f > 0 else 0.0

    def safe_fallback(self, H: int, T0: np.ndarray, status: str, notes: list[str]) -> MPCResult:
        z = np.zeros(H)
        return MPCResult(False, status, "none", 0.0, z, z.copy(), z.astype(bool),
                         np.repeat(np.asarray(T0, float)[None], H + 1, 0), z.copy(), self.safe_duties(), notes=notes)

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
        dh = np.nan_to_num(_vec(inp.d_hot, H), nan=0.0)
        dc = np.nan_to_num(_vec(inp.d_cold, H), nan=0.0)
        flow = inp.flow_meas_lpm if math.isfinite(inp.flow_meas_lpm) else 0.0

        # advection linearised at least at the chiller's run flow: at 0 the model would miss that
        # running the chiller pulls cold return water up through the hot tank within minutes
        dm = discrete_model(s, th, max(flow, ch.min_run_flow_lpm), c.dt, loop="heat")
        A, B = dm.A, dm.B
        B_qd = B[:, IU_QOUT] / (1.0 - s.pipe_loss_frac) + B[:, IU_QD]
        # Second, no-flow prediction for the hot-tank UPPER bound only. With the pump stopped the
        # heater's heat stays in the top layer; the run-flow model above spreads it down the tank
        # and under-predicts T_top (closed loop: up to 59 degC, i.e. the STM32 cut took over).
        # Pump off <=> chiller off, so the no-flow bound applies on the steps with z = 0.
        dm0 = discrete_model(s, th, 0.0, c.dt, loop="heat")
        A0, B0 = dm0.A, dm0.B
        B0_qd = B0[:, IU_QOUT] / (1.0 - s.pipe_loss_frac) + B0[:, IU_QD]

        tripped = inp.cutoff_tripped
        if tripped is None:
            tripped = c.cutoff_missing_is_tripped
            notes.append(f"cutoff_tripped unknown -> treated as {'tripped' if tripped else 'clear'}")
        P_ub = 0.0 if tripped else s.heater.P_max
        Qd_max = ch.Q_drive_max if inp.Q_drive_max is None else min(ch.Q_drive_max, max(inp.Q_drive_max, 0.0))
        # running the chiller means pump_1 >= min_run_flow, which already moves this much drive heat
        Qd_min = min(drive_heat(loop_conductance(ch.min_run_flow_lpm), T0[0] + ch.T_drive_offset, float(Tac[0]),
                                ch.UA_drive_prior), Qd_max)

        # scaled decision variables (OSQP conditioning): p = P/P_max, q = Q_drive/Qd_ref
        Pmax, Qref = s.heater.P_max, max(Qd_max, 1e-6)
        p = cp.Variable(H, nonneg=True)
        q = cp.Variable(H, nonneg=True)
        P, Qd = Pmax * p, Qref * q
        T = cp.Variable((n, H + 1))
        Tn = cp.Variable((n, H + 1))  # no-flow prediction (hot upper bound only)
        fixed = inp.chiller_schedule is not None
        z = np.asarray(inp.chiller_schedule, float)[:H] if fixed else cp.Variable(H, boolean=True)

        # T_drive at the start of step 0: measured if the pipe is flowing, else predicted from the tank
        if math.isfinite(inp.T_drive_meas) and flow >= MIN_FLOW_LPM:
            T_drive_now = inp.T_drive_meas
        else:
            T_drive_now = T0[0] + ch.T_drive_offset
            notes.append("pipe stagnant or T_drive missing: T_drive(0) from T_top + offset")
        T_drive_req = ch.T_drive_min + c.drive_margin_K
        allowed0 = T_drive_now >= T_drive_req
        if fixed and z[0] > 0 and not allowed0:
            z = z.copy()
            z[0] = 0.0
            notes.append("chiller_schedule[0]=1 but T_drive < T_drive_min: forced off")

        W = np.vstack([Tah, Tac, dh, dc])
        Bw = B[:, [IU_TAH, IU_TAC, IU_DH, IU_DC]]
        row = lambda v: cp.reshape(v, (1, H), order="C")
        cons = [
            T[:, 0] == T0,
            T[:, 1:] == A @ T[:, :-1] + B[:, [IU_PH]] @ row(P) + B_qd[:, None] @ row(Qd) + Bw @ W,
            Tn[:, 0] == T0,
            Tn[:, 1:] == A0 @ Tn[:, :-1] + B0[:, [IU_PH]] @ row(P) + B0_qd[:, None] @ row(Qd)
            + B0[:, [IU_TAH, IU_TAC, IU_DH, IU_DC]] @ W,
            p <= P_ub / Pmax,
            q <= z * (Qd_max / Qref),
            q >= z * (Qd_min / Qref),
        ]
        top = T[0, :] + ch.T_drive_offset
        M = c.big_m
        if not fixed and not allowed0:
            cons.append(z[0] == 0)
        cons.append(top[1:] >= T_drive_req - M * (1 - z))  # end of step k
        if H > 1:
            cons.append(top[1:H] >= T_drive_req - M * (1 - z[1:]))  # start of step k >= 1

        lo_s = np.array([s.tank_hot.safety.lo] * nh + [s.tank_cold.safety.lo] * s.n_cold)
        hi_s = np.array([s.tank_hot.safety.hi] * nh + [s.tank_cold.safety.hi] * s.n_cold)
        lo_u = np.array([s.tank_hot.use.lo] * nh + [s.tank_cold.use.lo + c.cold_backoff_K] * s.n_cold)
        hi_u = np.array([s.tank_hot.use.hi] * nh + [s.tank_cold.use.hi - c.cold_backoff_K] * s.n_cold)
        slack_s = cp.Variable((n, H), nonneg=True)
        slack_u = cp.Variable((n, H), nonneg=True)
        Tf = T[:, 1:]
        slack_n = cp.Variable((nh, H), nonneg=True)
        # only on steps where the chiller is off AND pump_1 then stops (idle flow below the run flow)
        if ch.pump_idle_flow_lpm < ch.min_run_flow_lpm - 1e-9:
            cons.append(Tn[:nh, 1:] <= s.tank_hot.safety.hi + slack_n + M * row(z))
        for lo, hi, sl in ((lo_s, hi_s, slack_s), (lo_u, hi_u, slack_u)):
            fl, fh = np.isfinite(lo), np.isfinite(hi)
            if fl.any():
                cons.append(Tf[fl] >= lo[fl][:, None] - sl[fl])
            if fh.any():
                cons.append(Tf[fh] <= hi[fh][:, None] + sl[fh])

        # electricity: heater + Peltier while running + pump_1 (estimated, ~proportional to Q_drive)
        pump_w_per_w = s.pump_1.P_nominal / max(Qd_max, 1.0)
        el = P + pump_w_per_w * Qd + ch.P_nominal * ch.on_duty * z
        energy_cost = price @ (el * c.dt / 3.6e6)
        cost_ref = max(float(price.max()), 1e-9) * Pmax * c.dt / 3.6e6
        move = cp.abs(P[0] - inp.prev_P_heater) + cp.abs(Qd[0] - inp.prev_Q_drive)
        if H > 1:
            move = move + cp.sum(cp.abs(cp.diff(P))) + cp.sum(cp.abs(cp.diff(Qd)))
        obj = (energy_cost + c.w_use * cp.sum(slack_u) + c.w_safety * (cp.sum(slack_s) + cp.sum(slack_n)) + c.w_move * move) / cost_ref
        if fixed:  # strictly convex QP for OSQP
            obj = obj + c.w_reg * (cp.sum_squares(p) + cp.sum_squares(q) + cp.sum_squares(slack_u) + cp.sum_squares(slack_s) + cp.sum_squares(slack_n))
        prob = cp.Problem(cp.Minimize(obj), cons)

        solver = "OSQP" if fixed else "HIGHS"
        t0 = time.perf_counter()
        ok_status = (cp.OPTIMAL, cp.OPTIMAL_INACCURATE)
        try:
            if fixed:
                # OSQP (first-order ADMM) is fast but stalls on some states of this problem
                # (status user_limit, seen on the 4-layer tank). The QP is convex, so fall back
                # to CLARABEL (interior point, ships with cvxpy) rather than return no plan.
                try:
                    prob.solve(solver=cp.OSQP, eps_abs=1e-6, eps_rel=1e-6, max_iter=100000, polishing=True,
                               adaptive_rho_interval=25)
                except cp.SolverError:
                    pass
                if prob.status not in ok_status:
                    notes.append(f"OSQP status {prob.status}: re-solved with CLARABEL")
                    solver = "CLARABEL"
                    prob.solve(solver=cp.CLARABEL)
            else:
                prob.solve(solver=cp.HIGHS, time_limit=c.time_limit_s)
        except cp.SolverError as e:
            return self.safe_fallback(H, T0, "solver_error", notes + [str(e)])
        dt_s = time.perf_counter() - t0
        if prob.status not in (cp.OPTIMAL, cp.OPTIMAL_INACCURATE) or p.value is None:
            return self.safe_fallback(H, T0, prob.status, notes)

        zv = np.asarray(z.value if not fixed else z, float).round().astype(bool)
        Pv = np.clip(np.asarray(P.value), 0.0, P_ub)
        Qv = np.where(zv, np.clip(np.asarray(Qd.value), Qd_min, Qd_max), 0.0)
        res = MPCResult(
            ok=True, status=prob.status, solver=solver, solve_time_s=dt_s,
            P_heater=Pv, Q_drive=Qv, chiller_on=zv, T_pred=np.asarray(T.value).T, Q_cold=th.COP * Qv,
            energy_cost=float(energy_cost.value), objective=float(prob.value),
            max_use_violation_K=float(slack_u.value.max()), max_safety_violation_K=float(max(slack_s.value.max(), slack_n.value.max())),
            notes=notes + ([f"solver status {prob.status}"] if prob.status != cp.OPTIMAL else []),
        )
        res.duties = self._duties(res, T_drive_now, float(Tac[0]))
        return res

    def _duties(self, r: MPCResult, T_drive: float, T_sink: float) -> dict:
        s, ch = self.site, self.site.chiller
        on = bool(r.chiller_on[0]) and r.Q_drive[0] > 0
        if on:
            f = flow_for_drive_heat(float(r.Q_drive[0]), T_drive, T_sink, ch.UA_drive_prior, s.pump_1.flow_max_lpm)
            pump = s.pump_1.duty_for_flow(max(f, ch.min_run_flow_lpm))  # calibration curve (A5)
        else:
            pump = self._idle_pump_duty()
        return {
            s.heater.machine_id: float(np.clip(r.P_heater[0] / s.heater.P_max, 0.0, 1.0)),
            s.pump_1.machine_id: float(np.clip(pump, 0.0, 1.0)),
            s.chiller.machine_id: ch.on_duty if on else 0.0,
        }
