"""MPC for the stack's rig, in duties (heater_1, pump_1, chiller_1, pump_2).

Objective (a), decided at G1: keep both tanks in their bands at minimum electricity cost.
The hot-tank ceiling is HARD: T_top <= T_max_mpc (contract; 55 degC) minus a model-error
margin on every predicted step. The other band edges are soft (slack + heavy penalty) so
the MILP is never infeasible; the slack used is reported. If the tank is already above the
ceiling, the ceiling of each step becomes the heater-off prediction (heater forced off
until the tank is back under it). The emulated Q_cold is a KPI, never optimised.

Per decision (every ``control.decision_period_s`` = 300 s) and for each pump_1 duty in
``pump1_candidates`` (flow fixed within a solve keeps the model linear):
    variables per block of ``block_steps`` steps: heater duty h in [0,1], chiller duty
    c in [0,1], chiller on/off z in {0,1} (c <= z)
    x_{k+1} = A x_k + B [P_heater h, P_peltier c, T_amb1, T_amb2]
    chiller on  =>  T_drive >= T_drive_min + 1 and T_cold >= T_min + 1 at the start and
                    end of each step (the STM32 release thresholds); step 0 uses the
                    measured T_drive
    T_top_k <= T_max_mpc - ceiling_margin_K  (hard, k >= 1)
    cutoff_tripped true or unknown  =>  heater 0 over the whole horizon
    cost = sum price_k (P_heater h + P_peltier c + P_pump1 d1 + P_pump2 d2) dt
The cheapest candidate (objective incl. slack penalties) wins; its first block is sent.
pump_2 is fixed (planner.json, G1 decision 3). HiGHS ships with cvxpy. The model
(A, B) is rig_model.Rig itself, composed over the decision period (edge_ai.rig).
"""

from __future__ import annotations

import math
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional

import cvxpy as cp
import numpy as np

from .rig import IX_TOP, U_PH, U_PP, U_TA1, U_TA2, RigSpec, RigTheta, discrete_model, loop_coeffs, rig_module
from .tariff import Tariff


@dataclass
class Bands:
    hot_lo: float
    hot_hi: float            # T_max_mpc: the HARD ceiling (contract)
    hot_ceiling_plan: float  # what the plan may reach: T_max_mpc - ceiling_margin_K
    cold_lo: float
    cold_hi: float
    gate_T_drive: float      # planning gate on predicted steps: release + drive_plan_margin_K (46.5)
    gate_T_cold: float
    release_T_drive: float   # REQUIREMENT, the STM32's release threshold (T_drive_min + 1 = 46)
    hold_T_drive: float      # REQUIREMENT, the STM32's cut threshold (T_drive_min = 45)
    hold_plan_T_drive: float  # end of step 0 with the Peltier running: cut + drive_plan_margin_K (45.5)
    drive_floor: float       # soft floor on T_drive (Peltier always available): gate + drive_floor_margin_K

    @classmethod
    def from_config(cls, spec: RigSpec, cfg: Mapping[str, Any]) -> "Bands":
        m = float(cfg.get("chiller_gate_margin_K", 1.0))   # STM32 release offset (requirement: +1 K)
        pm = float(cfg.get("drive_plan_margin_K", 0.0))      # planner's margin above the STM32 thresholds
        gate = spec.T_drive_min + m + pm
        t_max_mpc = t_max_mpc_of(spec, cfg)
        return cls(hot_lo=spec.T_in_min, hot_hi=t_max_mpc,
                   hot_ceiling_plan=t_max_mpc - float(cfg.get("ceiling_margin_K", 0.0)),
                   cold_lo=spec.T_min_cold + float(cfg["cold_band"]["lo_from_T_min_plus"]),
                   cold_hi=spec.T_cold_nominal, gate_T_drive=gate, gate_T_cold=spec.T_min_cold + m,
                   release_T_drive=spec.T_drive_min + m, hold_T_drive=spec.T_drive_min,
                   hold_plan_T_drive=spec.T_drive_min + pm,
                   drive_floor=gate + float(cfg.get("drive_floor_margin_K", math.nan)))


def t_max_mpc_of(spec: RigSpec, cfg: Mapping[str, Any]) -> float:
    """The planner's hard hot-tank ceiling: the contract's control.T_max_mpc (v4: 55 degC).
    No fallback: a contract without it is refused (Mayssam, 2026-11-16)."""
    if spec.T_max_mpc is None:
        raise ValueError("contract: control.T_max_mpc missing (the MPC's hard hot-tank ceiling, contract v4)")
    return float(spec.T_max_mpc)


def pump2_duty_of(spec: RigSpec, cfg: Mapping[str, Any]) -> float:
    """pump_2's fixed duty: a number, or "rig_model.DEMO_PLAN" (the simulator's demo plan)."""
    v = cfg["pump2_duty"]
    if v == "rig_model.DEMO_PLAN":
        return float(rig_module().DEMO_PLAN[spec.pump_cold])
    return float(v)


@dataclass
class Plan:
    ok: bool
    status: str
    duties: dict[str, float]
    solve_time_s: float
    n_solves: int
    objective: float = math.nan
    energy_cost: float = math.nan
    slack_K: dict[str, float] = field(default_factory=dict)
    T_pred: Optional[np.ndarray] = None
    notes: list[str] = field(default_factory=list)
    rules: dict[str, bool] = field(default_factory=dict)


class RigMPC:
    def __init__(self, spec: RigSpec, cfg: Mapping[str, Any], tariff: Tariff):
        self.spec, self.cfg, self.tariff = spec, cfg, tariff
        self.dt = spec.decision_period_s if cfg.get("decision_period_s", "contract") == "contract" \
            else float(cfg["decision_period_s"])
        self.H = max(1, int(round(float(cfg["horizon_s"]) / self.dt)))
        self.block = max(1, int(cfg.get("block_steps", 1)))
        # YF-S201: a pump_1 duty that moves water must keep pipe_12 inside the flowmeter range
        # (contract flow_range_min, +10 %), or the settlement period is unmetered
        lo = spec.flow_range_min * 1.1 / spec.flow_max_hot if spec.flow_max_hot > 0 else 0.0
        bad = [p for p in cfg["pump1_candidates"] if 0 < float(p) < lo]
        if bad:
            raise ValueError(f"pump1_candidates {bad}: below {lo:.2f} the YF-S201 ({spec.flow_range_min} L/min) "
                             "cannot meter pipe_12")
        self.bands = Bands.from_config(spec, cfg)
        self.pump2 = pump2_duty_of(spec, cfg)

    @staticmethod
    def _big_m(dm, Bh, Bc, W, x0, lc, Ta1, Ta2, b, fallback: float = 200.0):
        """Per-step big-M of the chiller gates, as tight as the model allows (a loose M was
        the solve-time bottleneck: HiGHS spent seconds branching on the on/off binaries).

        The rig model is monotone (A >= 0, heater only adds heat, the Peltier only cools the
        cold tank), so the lowest reachable states are: top layer with the heater off, cold
        tank with the Peltier at full power over the whole horizon. M = gate - that lower
        bound (+1 K) makes each gate exactly inactive when the chiller is off. If the model is
        not monotone, fall back to a constant M."""
        H = W.shape[1]
        ic = dm.A.shape[0] - 1
        mono = ((dm.A >= -1e-12).all() and (Bh >= -1e-12).all() and (np.abs(Bc[:ic]) <= 1e-12).all()
                and (Bc[ic] <= 1e-12).all() and lc.T_drive[0] >= 0)
        if not mono:
            return np.full(H + 1, fallback), np.full(H + 1, fallback)
        lo = np.empty((ic + 1, H + 1))
        lo[:, 0] = x0
        for k in range(H):  # heater 0, Peltier 1: hot rows do not see the Peltier
            lo[:, k + 1] = dm.A @ lo[:, k] + Bc[:, 0] + W[:, k]
        kk = np.minimum(np.arange(H + 1), H - 1)
        drive_lo = lc.T_drive[0] * lo[IX_TOP] + lc.T_drive[1] * Ta1[kk] + lc.T_drive[2] * Ta2[kk]
        gate_d = max(b.gate_T_drive, b.release_T_drive, b.hold_T_drive)
        return (np.maximum(gate_d - drive_lo, 0.0) + 1.0, np.maximum(b.gate_T_cold - lo[ic], 0.0) + 1.0)

    def _solve_one(self, p1: float, x0, th: RigTheta, t_now: float, Ta1: np.ndarray, Ta2: np.ndarray,
                   T_drive_meas: float, heater_ub: float, lift: float, chiller_on: bool = False):
        sp, b, H, dt = self.spec, self.bands, self.H, self.dt
        flow = sp.flow_max_hot * p1
        dm = discrete_model(sp, th, flow, lift, dt, pump2_duty=self.pump2)
        lc = loop_coeffs(sp, th, flow)
        ic = sp.ix_cold
        # step 0 (the one that is sent) is its own block; then blocks of `block` steps
        nb = 1 + math.ceil((H - 1) / self.block) if H > 1 else 1
        blk = np.array([0] + [1 + (k - 1) // self.block for k in range(1, H)])
        E = np.zeros((nb, H))
        E[blk, np.arange(H)] = 1.0  # block -> step expansion
        hb, cb = cp.Variable(nb, nonneg=True), cp.Variable(nb, nonneg=True)
        zb = cp.Variable(nb, boolean=True)
        h, c, z = hb @ E, cb @ E, zb @ E
        X = cp.Variable((sp.n_layers + 1, H + 1))
        s_hot_lo, s_cold_hi, s_cold_lo, s_drive_lo = (cp.Variable(H, nonneg=True) for _ in range(4))
        Bh = dm.B[:, [U_PH]] * sp.P_heater
        Bc = dm.B[:, [U_PP]] * sp.P_peltier
        W = dm.B[:, [U_TA1]] @ Ta1[None, :] + dm.B[:, [U_TA2]] @ Ta2[None, :] + dm.c[:, None]
        # hard ceiling; where even heater-off cannot get under it (tank already above), the
        # ceiling of that step is the heater-off prediction itself (always feasible)
        xf = np.empty((sp.n_layers + 1, H + 1))
        xf[:, 0] = x0
        for k in range(H):
            xf[:, k + 1] = dm.A @ xf[:, k] + W[:, k]
        ceil = np.maximum(b.hot_ceiling_plan, xf[IX_TOP, 1:] + 1e-6)
        relaxed = np.flatnonzero(ceil > b.hot_ceiling_plan)  # steps whose end is above the ceiling anyway
        row = lambda v: cp.reshape(v, (1, H), order="C")  # noqa: E731
        drive = lambda k: lc.T_drive[0] * X[IX_TOP, k] + lc.T_drive[1] * Ta1[min(k, H - 1)] \
            + lc.T_drive[2] * Ta2[min(k, H - 1)]  # noqa: E731
        M_drive, M_cold = self._big_m(dm, Bh, Bc, W, x0, lc, Ta1, Ta2, b)
        cons = [X[:, 0] == x0, X[:, 1:] == dm.A @ X[:, :-1] + Bh @ row(h) + Bc @ row(c) + W,
                hb <= heater_ub, cb <= zb, cb <= 1.0]
        if relaxed.size:
            cons.append(h[relaxed] == 0)  # heater off through every step that ends above the ceiling
        # step 0 is judged on the MEASURED T_drive with the STM32's own hysteresis: a running
        # Peltier stays allowed down to T_drive_min (45), a stopped one needs the release
        # (46); predicted steps keep the planning gate (gate_T_drive) against model error
        thr0 = b.hold_T_drive if chiller_on else b.release_T_drive
        allowed0 = (math.isfinite(T_drive_meas) and T_drive_meas >= thr0
                    and x0[ic] >= b.gate_T_cold and lc.G > 0)
        if not allowed0:
            cons.append(zb[0] == 0)
        if lc.G <= 0:
            cons.append(zb == 0)
        for k in range(H):
            zk = z[k]
            g_end = (b.hold_plan_T_drive if chiller_on else b.gate_T_drive) if k == 0 else b.gate_T_drive
            if k > 0:
                cons += [drive(k) >= b.gate_T_drive - M_drive[k] * (1 - zk),
                         X[ic, k] >= b.gate_T_cold - M_cold[k] * (1 - zk)]
            cons += [drive(k + 1) >= g_end - M_drive[k + 1] * (1 - zk),
                     X[ic, k + 1] >= b.gate_T_cold - M_cold[k + 1] * (1 - zk)]
        Tt, Tc = X[IX_TOP, 1:], X[ic, 1:]
        bo = float(self.cfg.get("plan_backoff_K", 0.0))  # plan inside the band: the optimum rides its edge
        cons += [Tt <= ceil, Tt >= b.hot_lo + bo - s_hot_lo, Tc <= b.cold_hi - bo + s_cold_hi,
                 Tc >= b.cold_lo + bo - s_cold_lo]
        # keep the Peltier available: the hot tank does not coast below the STM32 release
        # (v4 PlantSim, 2026-11-16: with only T_in_min 40 as floor the plan let T_drive saw
        # between 40 and 46 and the STM32 cut the Peltier for hours)
        if math.isfinite(b.drive_floor) and lc.G > 0:
            cons += [drive(k + 1) >= b.drive_floor - s_drive_lo[k] for k in range(H)]
        else:
            cons.append(s_drive_lo == 0)
        price = self.tariff.price(t_now + dt * np.arange(H))
        p_fixed = sp.P_pump_hot * p1 + sp.P_pump_cold * self.pump2
        watts = sp.P_heater * h + sp.P_peltier * c + p_fixed
        energy_cost = cp.sum(cp.multiply(price, watts)) * dt / 3.6e6
        cost_ref = max(float(price.max()), 1e-9) * (sp.P_heater + sp.P_peltier) * dt / 3.6e6
        w_b = float(self.cfg["w_band"])
        move = cp.sum(cp.abs(cp.diff(hb))) + cp.sum(cp.abs(cp.diff(cb))) if nb > 1 else 0
        obj = energy_cost / cost_ref + w_b * cp.sum(s_hot_lo + s_cold_hi + s_cold_lo + s_drive_lo) + 1e-3 * move
        prob = cp.Problem(cp.Minimize(obj), cons)
        try:
            prob.solve(solver=cp.HIGHS, time_limit=float(self.cfg.get("solver_time_limit_s", 20.0)),
                       mip_rel_gap=float(self.cfg.get("solver_mip_rel_gap", 1e-4)))
        except cp.SolverError as e:
            return None, f"solver_error: {e}"
        if prob.status not in (cp.OPTIMAL, cp.OPTIMAL_INACCURATE) or hb.value is None:
            return None, str(prob.status)
        res = {
            "p1": p1, "obj": float(prob.value), "cost": float(energy_cost.value),
            "h": float(np.clip(hb.value[0], 0, 1)), "c": float(np.clip(cb.value[0], 0, 1)) if zb.value[0] > 0.5 else 0.0,
            "z0": bool(zb.value[0] > 0.5), "allowed0": allowed0, "T": np.asarray(X.value),
            "ceiling_relaxed": bool(relaxed.size),
            "slack": {"hot_lo": float(s_hot_lo.value.max()), "drive_lo": float(s_drive_lo.value.max()),
                      "cold_hi": float(s_cold_hi.value.max()), "cold_lo": float(s_cold_lo.value.max())},
        }
        return res, str(prob.status)

    def solve(self, x0: np.ndarray, theta: RigTheta, t_now: float, Ta1: np.ndarray, Ta2: np.ndarray,
              T_drive_meas: float, cutoff: Optional[bool], chiller_on: bool = False) -> Plan:
        notes: list[str] = []
        x0 = np.asarray(x0, float)
        if x0.shape != (self.spec.n_layers + 1,) or not np.all(np.isfinite(x0)):
            return Plan(False, "bad_state", {}, 0.0, 0, notes=["state missing or non-finite"])
        tripped = cutoff
        rules = {"cutoff_forced_heater_off": False, "chiller_gated_step0": False, "above_ceiling_heater_off": False}
        if tripped is None:
            tripped = bool(self.cfg.get("cutoff_missing_is_tripped", True))
            notes.append(f"cutoff_tripped unknown -> treated as {'tripped' if tripped else 'clear'}")
        if tripped:
            rules["cutoff_forced_heater_off"] = True
        heater_ub = 0.0 if tripped else 1.0
        Ta1, Ta2 = np.broadcast_to(np.asarray(Ta1, float), (self.H,)), np.broadcast_to(np.asarray(Ta2, float), (self.H,))
        lift = float(Ta2[0] - x0[self.spec.ix_cold])
        t0 = time.perf_counter()
        best, statuses = None, []
        cands = [float(p) for p in self.cfg["pump1_candidates"]]
        one = lambda p1: self._solve_one(p1, x0, theta, t_now, Ta1, Ta2, T_drive_meas, heater_ub, lift,  # noqa: E731
                                         chiller_on)
        # the candidates are independent MILPs: HiGHS releases the GIL, so threads run them
        # side by side (solver_threads 1 = one after the other)
        workers = max(1, min(int(self.cfg.get("solver_threads", 1)), len(cands)))
        if workers > 1:
            with ThreadPoolExecutor(workers) as ex:
                results = list(ex.map(one, cands))
        else:
            results = [one(p1) for p1 in cands]
        for p1, (r, st) in zip(cands, results):
            statuses.append(f"p1={p1}:{st}")
            if r is not None and (best is None or r["obj"] < best["obj"] - 1e-9):
                best = r
        dt_s = time.perf_counter() - t0
        n = len(self.cfg["pump1_candidates"])
        if best is None:
            return Plan(False, "no_feasible_solution", {}, dt_s, n, notes=notes + statuses, rules=rules)
        rules["chiller_gated_step0"] = not best["allowed0"]
        rules["above_ceiling_heater_off"] = best["ceiling_relaxed"]
        sp = self.spec
        duties = {sp.heater: best["h"], sp.pump_hot: best["p1"], sp.chiller: best["c"], sp.pump_cold: self.pump2}
        return Plan(True, "optimal", duties, dt_s, n, objective=best["obj"], energy_cost=best["cost"],
                    slack_K=best["slack"], T_pred=best["T"], notes=notes, rules=rules)
