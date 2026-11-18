"""The live stack's rig, as the planner sees it.

* Names and parameters come from the contract (``contract/site.example.json``) through the
  stack's own parser (``argosec.siteconfig``): no hand-copied machine ids or values.
* The plant model IS ``security/tools/rig_model.py`` (Mayssam's energy-balanced rig, the
  physics the simulator runs): its ``Rig.step`` and ``Rig.loop`` are evaluated around an
  operating point to get the planner's linear model, so there is no second set of
  equations or constants to keep in sync. The only values the planner changes are the
  ones Stage 2 estimates (UA_hot, UA_leg, UA_drive, UA_cold + K_back, Peltier eta0 and
  slope); they are passed to rig_model through its ``RigParams`` and, for the Peltier
  constants, by a temporary patch of its module constants during the evaluation.

State  x = [hot-tank layers top -> bottom (N = the contract's layer variables), T_cold]
Inputs u = [P_heat (W), P_pelt (W), T_amb1, T_amb2]; the pump_1 duty is a parameter of the
linear model (fixed per solve / per Kalman step). The rig is affine in (x, u) for a given
pump duty, except the Peltier term (bilinear in T_cold and duty: linearised at the
current lift) and the KSD301 (the operating point stays below it). The discrete model is
the exact composition of rig_model's own 1 s Euler steps.
"""

from __future__ import annotations

import json
import math
import os
import sys
import threading
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from functools import cached_property
from pathlib import Path
from typing import Any, Mapping, Optional

import numpy as np

EDGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = EDGE_ROOT.parent
CONFIG_DIR = EDGE_ROOT / "settings"
IX_TOP = 0  # the cold tank is the last state: index spec.n_layers
U_PH, U_PP, U_TA1, U_TA2 = range(4)


def default_contract_path() -> Path:
    env = os.environ.get("SITE_JSON")
    p = Path(env) if env else REPO_ROOT / "contract" / "site.example.json"
    return p if p.is_absolute() else REPO_ROOT / p


def load_json(path: Path | str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


_RM = None
_RIG_LOCK = threading.RLock()  # _rig patches rig_model module globals: one evaluation at a time


def rig_module():
    """security/tools/rig_model.py, imported from the repo (the stack's plant model)."""
    global _RM
    if _RM is None:
        for p in (REPO_ROOT / "security", REPO_ROOT / "security" / "tools"):
            if str(p) not in sys.path:
                sys.path.insert(0, str(p))
        import rig_model  # noqa: E402

        _RM = rig_model
    return _RM


# ---------------------------------------------------------------------------- contract
@dataclass(frozen=True)
class RigSpec:
    """Machine roles, variable names and contract parameters (no hand-copied names)."""

    heater: str
    tank_hot: str
    pump_hot: str
    meter_out: str
    chiller: str
    tank_cold: str
    pump_cold: str
    meter_in: str
    ambient_hot: str
    ambient_cold: str
    site_of: Mapping[str, str]
    hot_layers: tuple[str, ...]  # contract variable names, top -> bottom (N >= 2)
    cold_var: str
    P_heater: float
    T_max_hot: float
    T_max_mpc: Optional[float]  # planner's hard ceiling, from the contract when it has one
    T_in_min: float
    flow_max_hot: float
    P_pump_hot: float
    P_pump_cold: float
    P_peltier: float
    flow_range_min: float  # L/min, pipe meter's flowmeter minimum (YF-S201 1.0; 0 = none in the contract)
    T_drive_min: float
    T_cold_nominal: float
    T_min_cold: float
    COP_nominal: float
    rho: float  # kg/L
    c_p: float  # J/(kg K)
    decision_period_s: float
    setpoint_request_stale_s: float
    names: Mapping[str, tuple[str, str]]  # semantic role -> (machine, contract variable)
    index: Mapping[str, Any]  # argosec machine_index (what rig_model.RigParams.from_index reads)

    @property
    def actuators(self) -> tuple[str, ...]:
        return (self.heater, self.pump_hot, self.chiller, self.pump_cold)

    @property
    def n_layers(self) -> int:
        return len(self.hot_layers)

    @property
    def ix_cold(self) -> int:
        return len(self.hot_layers)

    @cached_property
    def rig_params(self):
        """rig_model.RigParams from the contract, exactly as the simulator builds them."""
        return rig_module().RigParams.from_index(
            self.index, heater=self.heater, tank_hot=self.tank_hot, pump_1=self.pump_hot, chiller=self.chiller,
            tank_cold=self.tank_cold, pump_2=self.pump_cold, meter=self.meter_out)

    @property
    def C_hot(self) -> float:
        return self.rig_params.C_hot

    @property
    def C_cold(self) -> float:
        return self.rig_params.C_cold

    @property
    def site_hot(self) -> str:
        return self.site_of[self.heater]

    @property
    def site_cold(self) -> str:
        return self.site_of[self.chiller]

    @classmethod
    def from_contract(cls, path: Path | str | None = None) -> "RigSpec":
        from argosec.siteconfig import load_site, machine_index  # contract parser of the stack

        site = load_site(Path(path) if path else default_contract_path())
        idx = machine_index(site)
        real = {m: i for m, i in idx.items() if i.get("source") == "measured" and not i.get("twin_of")}

        def one(pred, what: str) -> str:
            hits = [m for m, i in real.items() if pred(i)]
            if len(hits) != 1:
                raise ValueError(f"contract: expected exactly one {what}, found {hits}")
            return hits[0]

        heater = one(lambda i: i["type"] == "heater", "heater")
        tank_hot = one(lambda i: i["type"] == "tank" and i.get("variant") == "hot_stratified", "hot tank")
        tank_cold = one(lambda i: i["type"] == "tank" and i.get("variant") == "cold_mixed", "cold tank")
        chiller = one(lambda i: i["type"] == "chiller", "chiller")
        s_hot, s_cold = real[heater]["site"], real[chiller]["site"]
        pump_hot = one(lambda i: i["type"] == "pump" and i["site"] == s_hot, "pump on the hot site")
        pump_cold = one(lambda i: i["type"] == "pump" and i["site"] == s_cold, "pump on the cold site")
        meter_out = one(lambda i: i["type"] == "pipe_meter" and i["site"] == s_hot, "pipe meter on the hot site")
        meter_in = one(lambda i: i["type"] == "pipe_meter" and i["site"] == s_cold, "pipe meter on the cold site")
        amb_hot = one(lambda i: i["type"] == "ambient" and i["site"] == s_hot, "ambient on the hot site")
        amb_cold = one(lambda i: i["type"] == "ambient" and i["site"] == s_cold, "ambient on the cold site")
        layers = tuple(v for v, s in real[tank_hot]["var_specs"].items() if s["unit"] == "degC")  # top ... bottom (not the leak bit)
        if len(layers) < 2:
            raise ValueError(f"contract: hot tank has {len(layers)} layer variables, the planner needs >= 2")
        (cold_var,) = tuple(real[tank_cold]["var_specs"])
        p = lambda m, k: float(real[m]["params"][k])  # noqa: E731
        rho, c_p = p(meter_out, "rho"), p(meter_out, "c_p")
        ctl = site["control"]
        t_max_mpc = next((float(real[m]["params"]["T_max_mpc"]) for m in (tank_hot, heater, chiller)
                          if "T_max_mpc" in real[m]["params"]), None)
        if t_max_mpc is None and "T_max_mpc" in ctl:
            t_max_mpc = float(ctl["T_max_mpc"])

        def var(m: str, unit: str, kind: str | None = None, has: str = "") -> tuple[str, str]:
            """The one variable of machine m with this unit (and kind / name fragment). A
            shared variable (site.json shared_sensor, e.g. v4 chiller_1.T_drive =
            meter_in_2.T_supply) resolves to the machine and variable that actually sign it."""
            hits = [n for n, s in real[m]["var_specs"].items()
                    if s["unit"] == unit and (kind is None or s["kind"] == kind) and has.lower() in n.lower()]
            if len(hits) != 1:
                raise ValueError(f"contract: {m}: expected one {unit}/{kind}/{has!r} variable, found {hits}")
            ref = real[m]["shared"].get(hits[0])
            return tuple(ref.split(".", 1)) if ref else (m, hits[0])

        names = {
            "P_heat": var(heater, "W", "measured"), "cutoff": var(heater, "bool"),
            "flow_out": var(meter_out, "L/min"), "T_supply_out": var(meter_out, "degC", has="supply"),
            "T_return_out": var(meter_out, "degC", has="return"),
            "flow_in": var(meter_in, "L/min"), "T_supply_in": var(meter_in, "degC", has="supply"),
            "T_return_in": var(meter_in, "degC", has="return"),
            "T_drive": var(chiller, "degC", "measured"), "P_pelt": var(chiller, "W", has="pelt"),
            "Q_drive": var(chiller, "W", "estimated", has="drive"), "Q_cold": var(chiller, "W", "estimated", has="cold"),
            "COP_used": var(chiller, "ratio", "estimated"),
            "T_amb_hot": var(amb_hot, "degC"), "T_amb_cold": var(amb_cold, "degC"),
        }
        for m in (heater, pump_hot, chiller, pump_cold):
            names[f"duty:{m}"] = var(m, "ratio", "measured")
        for m in (pump_hot, pump_cold):
            if any(s["unit"] == "W" for s in real[m]["var_specs"].values()):
                names[f"P_pump:{m}"] = var(m, "W")
        return cls(
            heater=heater, tank_hot=tank_hot, pump_hot=pump_hot, meter_out=meter_out, chiller=chiller,
            tank_cold=tank_cold, pump_cold=pump_cold, meter_in=meter_in, ambient_hot=amb_hot,
            ambient_cold=amb_cold, site_of={m: i["site"] for m, i in idx.items()},
            hot_layers=layers, cold_var=cold_var,
            P_heater=p(heater, "P_nominal"), T_max_hot=min(p(heater, "T_max"), p(tank_hot, "T_max")),
            T_max_mpc=t_max_mpc, T_in_min=p(tank_hot, "T_in_min"), flow_max_hot=p(pump_hot, "flow_max"),
            P_pump_hot=p(pump_hot, "P_nominal"), P_pump_cold=p(pump_cold, "P_nominal"),
            P_peltier=p(chiller, "P_nominal"), T_drive_min=p(chiller, "T_drive_min"),
            flow_range_min=float(real[meter_out]["params"].get("flow_range_min", 0.0)),
            T_cold_nominal=p(chiller, "T_cold_nominal"), T_min_cold=p(tank_cold, "T_min"),
            COP_nominal=p(chiller, "COP_nominal"), rho=rho, c_p=c_p,
            decision_period_s=float(ctl["decision_period_s"]),
            setpoint_request_stale_s=float(ctl["setpoint_request_stale_s"]),
            names=names, index=idx,
        )

    def get(self, vals: Mapping[str, Mapping[str, Any]], role: str) -> float:
        """A numeric value from a ``{machine: {variable: value}}`` window, nan if missing."""
        m, v = self.names[role]
        x = vals.get(m, {}).get(v)
        if x is None or isinstance(x, bool):
            return float(x) if isinstance(x, bool) else math.nan
        try:
            return float(x)
        except (TypeError, ValueError):
            return math.nan

    def layers(self, vals: Mapping[str, Mapping[str, Any]]) -> np.ndarray:
        """[hot layers top -> bottom..., T_cold] from a window, nan where missing."""
        hot = vals.get(self.tank_hot, {})
        cold = vals.get(self.tank_cold, {})
        f = lambda d, k: float(d[k]) if isinstance(d.get(k), (int, float)) and not isinstance(d.get(k), bool) else math.nan  # noqa: E731
        return np.array([f(hot, n) for n in self.hot_layers] + [f(cold, self.cold_var)])

    def flow_W_per_K(self, flow_lpm: float) -> float:
        """Heat-capacity rate G = rho * c_p * flow (W/K) for a flow in L/min."""
        return max(flow_lpm, 0.0) / 60.0 * self.rho * self.c_p


# ---------------------------------------------------------------------------- estimated parameters
@dataclass(frozen=True)
class RigTheta:
    """The parameters Stage 2 estimates. Starting values = rig_model / contract values."""

    UA_hot: float
    UA_leg: float
    UA_drive: float
    eta0: float
    eta_slope: float
    UA_cold_eff: float  # UA_cold + K_back (only their sum is identifiable from the cold tank)

    @classmethod
    def from_spec(cls, spec: RigSpec, scale: float = 1.0) -> "RigTheta":
        """``scale`` multiplies every estimated parameter (wrong-prior runs, e.g. 1.3)."""
        RM, bp = rig_module(), spec.rig_params
        return cls(UA_hot=bp.UA_hot * scale, UA_leg=bp.UA_leg * scale, UA_drive=bp.UA_drive * scale,
                   eta0=RM.PELT_ETA0 * scale, eta_slope=RM.PELT_ETA_SLOPE, UA_cold_eff=(bp.UA_cold + RM.K_BACK) * scale)

    def to_dict(self) -> dict:
        return asdict(self)


def with_theta(th: RigTheta, **kw) -> RigTheta:
    return replace(th, **kw)


@contextmanager
def _rig(spec: RigSpec, th: RigTheta, Ta1: float, Ta2: float):
    """A rig_model.Rig with the estimated parameters and the given ambients (temporary
    patch of rig_model's ``ambient`` and Peltier constants, restored on exit). Serialised by a
    lock, so the MPC can solve its pump candidates in threads."""
    RM = rig_module()
    with _RIG_LOCK:
        yield from _rig_locked(RM, spec, th, Ta1, Ta2)


def _rig_locked(RM, spec: RigSpec, th: RigTheta, Ta1: float, Ta2: float):
    params = replace(spec.rig_params, UA_hot=th.UA_hot, UA_leg=th.UA_leg, UA_drive=th.UA_drive,
                     UA_cold=max(th.UA_cold_eff - RM.K_BACK, 0.0))
    saved = (RM.ambient, RM.PELT_ETA0, RM.PELT_ETA_SLOPE)
    RM.ambient = lambda site, t: Ta1 if site == spec.site_hot else Ta2
    RM.PELT_ETA0, RM.PELT_ETA_SLOPE = th.eta0, th.eta_slope
    try:
        rig = RM.Rig(params)
        if len(rig.T) != spec.n_layers:
            raise ValueError(f"rig_model has {len(rig.T)} hot-tank layers, the contract {spec.n_layers} "
                             f"({spec.hot_layers}): they must agree")
        yield rig
    finally:
        RM.ambient, RM.PELT_ETA0, RM.PELT_ETA_SLOPE = saved


def _step1(rig, spec: RigSpec, x: np.ndarray, duty: Mapping[str, float]) -> np.ndarray:
    """One rig_model.Rig.step of 1 s from state x (top -> bottom, cold), KSD301 closed."""
    n = spec.n_layers
    rig.T = [float(v) for v in x[:n][::-1]]  # rig_model order is bottom -> top
    rig.T_cold = float(x[n])
    rig.ksd301_open = False
    rig.step(0.0, 1.0, duty, site_hot=spec.site_hot, site_cold=spec.site_cold)
    return np.array(rig.T[::-1] + [rig.T_cold], float)


# ---------------------------------------------------------------------------- linear model
@dataclass
class LinearModel:
    A: np.ndarray  # (N+1, N+1)
    B: np.ndarray  # (N+1, 4) columns: P_heat (W), P_pelt (W), T_amb1, T_amb2
    c: np.ndarray  # (N+1,) affine remainder (about 0: the rig is affine around the point)


def discrete_model(spec: RigSpec, th: RigTheta, flow_lpm: float, lift_lin: float, dt: float,
                   pump2_duty: float = 0.6) -> LinearModel:
    """x_{k+1} = A x_k + B u_k + c over dt seconds (dt whole seconds of rig_model steps),
    for pump_1 flow ``flow_lpm`` and the Peltier linearised at ``lift_lin`` = T_amb2 - T_cold."""
    n = spec.n_layers
    p1 = max(flow_lpm, 0.0) / spec.flow_max_hot if spec.flow_max_hot > 0 else 0.0  # rig: flow = flow_max * duty
    Ta1, Ta2 = 24.0, 23.0  # linearisation point only: the rig is affine in the ambients
    xb = np.array([50.0] * n + [Ta2 - lift_lin])  # below the KSD301, at the current lift
    off = {"heater": 0.0, "pump_1": p1, "chiller": 0.0, "pump_2": pump2_duty}
    with _rig(spec, th, Ta1, Ta2) as rig:
        f0 = _step1(rig, spec, xb, off)
        F = np.column_stack([_step1(rig, spec, xb + np.eye(n + 1)[j], off) - f0 for j in range(n + 1)])
        bh = (_step1(rig, spec, xb, {**off, "heater": 1.0}) - f0) / rig.p.P_heater
        bp = (_step1(rig, spec, xb, {**off, "chiller": 1.0}) - f0) / rig.p.P_peltier
    with _rig(spec, th, Ta1 + 1.0, Ta2) as rig:
        b1 = _step1(rig, spec, xb, off) - f0
    with _rig(spec, th, Ta1, Ta2 + 1.0) as rig:
        b2 = _step1(rig, spec, xb, off) - f0
    B = np.column_stack([bh, bp, b1, b2])
    c = f0 - F @ xb - B @ np.array([0.0, 0.0, Ta1, Ta2])
    # compose dt Euler steps: A = F^dt, input map = (sum_{i<dt} F^i) B, exactly what dt calls of Rig.step do
    steps = max(int(round(dt)), 1)
    m = n + 1
    M = np.block([[F, np.eye(m)], [np.zeros((m, m)), np.eye(m)]])
    P = np.linalg.matrix_power(M, steps)
    A, S = P[:m, :m], P[:m, m:]
    return LinearModel(A, S @ B, S @ c)


@dataclass(frozen=True)
class LoopCoeffs:
    """pipe_12 + node 2 drive exchanger for one flow (rig_model.Rig.loop):
    T_drive = c_top*T_top + c_a1*T_amb1 + c_a2*T_amb2 (+ c0, about 0). T_drive = the pipe
    inlet temperature T_s2 (= meter_in_2.T_supply, contract v4), what the STM32 gates on."""

    G: float
    T_drive: tuple[float, float, float]
    c0: float


def loop_coeffs(spec: RigSpec, th: RigTheta, flow_lpm: float) -> LoopCoeffs:
    with _rig(spec, th, 24.0, 23.0) as rig:
        def drive(Tt, a1, a2):
            d = rig.loop(max(flow_lpm, 0.0), Tt, a1, a2)
            return d["T_s2"], d["G"]

        base, G = drive(50.0, 24.0, 23.0)
        ct = drive(51.0, 24.0, 23.0)[0] - base
        c1 = drive(50.0, 25.0, 23.0)[0] - base
        c2 = drive(50.0, 24.0, 24.0)[0] - base
    return LoopCoeffs(G, (ct, c1, c2), base - (ct * 50.0 + c1 * 24.0 + c2 * 23.0))


def affine(c: tuple[float, float, float], T_top, T_a1, T_a2):
    return c[0] * T_top + c[1] * T_a1 + c[2] * T_a2


def clamp01(v: Optional[float]) -> float:
    if v is None or not math.isfinite(v):
        return 0.0
    return min(1.0, max(0.0, float(v)))
