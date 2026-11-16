"""The live stack's rig, as the planner sees it: names from contract v3, physics as in
``security/tools/rig_model.py`` (docs/models.md section 2), parameters from the contract
plus labelled priors (edge_ai/settings/priors.json).

Nothing here imports the simulator: the planner must work on the physical rig too.

State  x = [T_top, T_mid, T_bot, T_cold]  (hot tank top -> bottom, then the cold tank)
Inputs u = [P_heat (W), P_pelt (W), T_amb1, T_amb2]; pump_1 flow is a parameter of the
linear model (fixed per solve / per Kalman step), so the model is linear in (x, u).

Hot loop (rig_model.py:110-158): pump_1 draws from the top layer, pipe_12 supply leg
loses heat to site1's ambient, node 2's drive exchanger gives Q_drive = UA_drive *
(T_drive - T_amb2) to the room (the absorption chiller's generator stand-in), the water
comes back through the return leg into the bottom layer. For a given flow every one of
these temperatures is affine in T_top, so T_drive is affine in T_top.

Cold tank: C_c dT_c/dt = UA_cold_eff (T_amb2 - T_c) - eta(lift) * P_pelt with
lift = T_amb2 - T_c, eta = eta0 - slope * lift (linearised at the current lift) and
UA_cold_eff = UA_cold + K_back. The emulated Q_cold (COP x Q_drive, signed by node 2's
ESP32) is NOT a model input: it cools nothing (rig_model.py:15-18).
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Mapping, Optional

import numpy as np
from scipy.linalg import expm

EDGE_ROOT = Path(__file__).resolve().parents[1]
# haffouz/edge-ai: the stack (contract/, security/) is not on this branch. STACK_ROOT points at a
# checkout of origin/mayssam/multi-node (e.g. `git worktree add --detach ../stack b795ab6`).
# Only change to this file vs origin/mhamdi/edge-ai 5636cbb.
REPO_ROOT = Path(os.environ["STACK_ROOT"]).resolve() if os.environ.get("STACK_ROOT") else EDGE_ROOT.parent
CONFIG_DIR = EDGE_ROOT / "settings"
IX_TOP, IX_MID, IX_BOT, IX_COLD = range(4)
U_PH, U_PP, U_TA1, U_TA2 = range(4)


def default_contract_path() -> Path:
    env = os.environ.get("SITE_JSON")
    p = Path(env) if env else REPO_ROOT / "contract" / "site.example.json"
    return p if p.is_absolute() else REPO_ROOT / p


def load_json(path: Path | str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------- contract
@dataclass(frozen=True)
class RigSpec:
    """Machine roles, variable names and contract parameters (no hand-copied names)."""

    # roles -> machine ids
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
    hot_layers: tuple[str, str, str]  # contract variable names, top -> bottom
    cold_var: str
    # contract parameters
    P_heater: float
    T_max_hot: float
    T_in_min: float
    C_hot: float
    UA_hot: float
    flow_max_hot: float
    P_pump_hot: float
    P_pump_cold: float
    P_peltier: float
    T_drive_min: float
    T_cold_nominal: float
    C_cold: float
    UA_cold: float
    T_min_cold: float
    COP_nominal: float
    rho: float  # kg/L
    c_p: float  # J/(kg K)
    decision_period_s: float
    setpoint_request_stale_s: float
    names: Mapping[str, tuple[str, str]]  # semantic role -> (machine, contract variable)

    @property
    def actuators(self) -> tuple[str, ...]:
        return (self.heater, self.pump_hot, self.chiller, self.pump_cold)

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
        layers = tuple(real[tank_hot]["var_specs"])  # contract order: top, mid, bottom
        if len(layers) != 3:
            raise ValueError(f"contract: hot tank has {len(layers)} layer variables, the planner model needs 3")
        (cold_var,) = tuple(real[tank_cold]["var_specs"])
        p = lambda m, k: float(real[m]["params"][k])  # noqa: E731
        rho, c_p = p(meter_out, "rho"), p(meter_out, "c_p")
        ctl = site["control"]

        def var(m: str, unit: str, kind: str | None = None, has: str = "") -> tuple[str, str]:
            """The one variable of machine m with this unit (and kind / name fragment)."""
            hits = [n for n, s in real[m]["var_specs"].items()
                    if s["unit"] == unit and (kind is None or s["kind"] == kind) and has.lower() in n.lower()]
            if len(hits) != 1:
                raise ValueError(f"contract: {m}: expected one {unit}/{kind}/{has!r} variable, found {hits}")
            return (m, hits[0])

        names = {
            "P_heat": var(heater, "W", "measured"), "cutoff": var(heater, "bool"),
            "flow_out": var(meter_out, "L/min"), "T_supply_out": var(meter_out, "degC", has="supply"),
            "T_return_out": var(meter_out, "degC", has="return"),
            "flow_in": var(meter_in, "L/min"), "T_supply_in": var(meter_in, "degC", has="supply"),
            "T_return_in": var(meter_in, "degC", has="return"),
            "T_drive": var(chiller, "degC", "measured"), "P_pelt": var(chiller, "W", "measured"),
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
            T_in_min=p(tank_hot, "T_in_min"), C_hot=p(tank_hot, "volume_m3") * 1000 * rho * c_p,
            UA_hot=p(tank_hot, "UA_loss"), flow_max_hot=p(pump_hot, "flow_max"),
            P_pump_hot=p(pump_hot, "P_nominal"), P_pump_cold=p(pump_cold, "P_nominal"),
            P_peltier=p(chiller, "P_nominal"), T_drive_min=p(chiller, "T_drive_min"),
            T_cold_nominal=p(chiller, "T_cold_nominal"), C_cold=p(tank_cold, "volume_m3") * 1000 * rho * c_p,
            UA_cold=p(tank_cold, "UA_loss"), T_min_cold=p(tank_cold, "T_min"),
            COP_nominal=p(chiller, "COP_nominal"), rho=rho, c_p=c_p,
            decision_period_s=float(ctl["decision_period_s"]),
            setpoint_request_stale_s=float(ctl["setpoint_request_stale_s"]),
            names=names,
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
        """[T_top, T_mid, T_bot, T_cold] from a window, nan where missing."""
        hot = vals.get(self.tank_hot, {})
        cold = vals.get(self.tank_cold, {})
        f = lambda d, k: float(d[k]) if isinstance(d.get(k), (int, float)) and not isinstance(d.get(k), bool) else math.nan  # noqa: E731
        return np.array([f(hot, n) for n in self.hot_layers] + [f(cold, self.cold_var)])

    def flow_W_per_K(self, flow_lpm: float) -> float:
        """Heat-capacity rate G = rho * c_p * flow (W/K) for a flow in L/min."""
        return max(flow_lpm, 0.0) / 60.0 * self.rho * self.c_p


# ---------------------------------------------------------------------------- parameters
@dataclass(frozen=True)
class RigTheta:
    """Parameters of the planner's model. Contract values + priors, refined by Stage 2."""

    UA_hot: float
    UA_leg: float
    UA_drive: float
    K_mix: float
    heater_to_top: float
    eta0: float
    eta_slope: float
    UA_cold_eff: float  # UA_cold + K_back (only their sum is identifiable from the cold tank)

    @classmethod
    def from_spec(cls, spec: RigSpec, priors: Mapping[str, Any] | None = None, scale: float = 1.0) -> "RigTheta":
        """``scale`` multiplies every *estimated* parameter (wrong-prior runs, e.g. 1.3)."""
        pr = priors if priors is not None else load_json(CONFIG_DIR / "priors.json")
        v = lambda k: float(pr[k]["value"])  # noqa: E731
        return cls(UA_hot=spec.UA_hot * scale, UA_leg=v("UA_leg") * scale, UA_drive=v("UA_drive") * scale,
                   K_mix=v("K_mix"), heater_to_top=v("heater_to_top"), eta0=v("peltier_eta0") * scale,
                   eta_slope=v("peltier_eta_slope"), UA_cold_eff=(spec.UA_cold + v("K_back")) * scale)

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------- loop algebra
@dataclass(frozen=True)
class LoopCoeffs:
    """Affine maps of the hot loop for one flow: T = c_top*T_top + c_a1*T_amb1 + c_a2*T_amb2."""

    G: float
    T_s2: tuple[float, float, float]
    T_r2: tuple[float, float, float]
    T_r1: tuple[float, float, float]
    T_drive: tuple[float, float, float]
    Q_drive: tuple[float, float, float]


def loop_coeffs(spec: RigSpec, th: RigTheta, flow_lpm: float) -> LoopCoeffs:
    G = spec.flow_W_per_K(flow_lpm)
    if G <= 0:  # no flow: no advection; the drive side sits at its room temperature
        z = (0.0, 0.0, 0.0)
        return LoopCoeffs(0.0, (0.0, 0.0, 1.0), (0.0, 0.0, 1.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0), z)
    a = math.exp(-th.UA_leg / G)
    b = th.UA_drive / (1.0 + th.UA_drive / (2.0 * G)) / G  # Q_drive / G per K of (T_s2 - T_amb2)
    s2 = np.array([a, 1.0 - a, 0.0])
    amb2 = np.array([0.0, 0.0, 1.0])
    amb1 = np.array([0.0, 1.0, 0.0])
    r2 = (1.0 - b) * s2 + b * amb2
    r1 = a * r2 + (1.0 - a) * amb1
    drive = 0.5 * (s2 + r2)
    q = G * (s2 - r2)
    t = lambda v: tuple(float(x) for x in v)  # noqa: E731
    return LoopCoeffs(G, t(s2), t(r2), t(r1), t(drive), t(q))


def affine(c: tuple[float, float, float], T_top, T_a1, T_a2):
    return c[0] * T_top + c[1] * T_a1 + c[2] * T_a2


# ---------------------------------------------------------------------------- linear model
@dataclass
class LinearModel:
    A: np.ndarray  # (4, 4)
    B: np.ndarray  # (4, 4) columns: P_heat, P_pelt, T_amb1, T_amb2

    def discretize(self, dt: float) -> "LinearModel":
        n, m = self.B.shape
        M = np.zeros((n + m, n + m))
        M[:n, :n], M[:n, n:] = self.A, self.B
        E = expm(M * dt)
        return LinearModel(E[:n, :n], E[:n, n:])


def continuous_model(spec: RigSpec, th: RigTheta, flow_lpm: float, lift_lin: float) -> LinearModel:
    """dx/dt = A x + B u for a fixed pump_1 flow, Peltier efficiency linearised at ``lift_lin``."""
    A = np.zeros((4, 4))
    B = np.zeros((4, 4))
    C3 = spec.C_hot / 3.0
    ua = th.UA_hot / 3.0
    K = th.K_mix
    lc = loop_coeffs(spec, th, flow_lpm)
    G = lc.G
    t, m, b, c = IX_TOP, IX_MID, IX_BOT, IX_COLD
    # top: G (T_mid - T_top) - K (T_top - T_mid) - ua (T_top - Ta1) + f_top P
    A[t, t] += -G - K - ua
    A[t, m] += G + K
    B[t, U_TA1] += ua
    B[t, U_PH] += th.heater_to_top
    # mid: G (T_bot - T_mid) + K (T_top - T_mid) - K (T_mid - T_bot) - ua (T_mid - Ta1) + f_mid P
    A[m, m] += -G - 2 * K - ua
    A[m, b] += G + K
    A[m, t] += K
    B[m, U_TA1] += ua
    B[m, U_PH] += 1.0 - th.heater_to_top
    # bottom: G (T_r1 - T_bot) + K (T_mid - T_bot) - ua (T_bot - Ta1); T_r1 affine in T_top
    A[b, b] += -G - K - ua
    A[b, m] += K
    A[b, t] += G * lc.T_r1[0]
    B[b, U_TA1] += ua + G * lc.T_r1[1]
    B[b, U_TA2] += G * lc.T_r1[2]
    A[:3] /= C3
    B[:3] /= C3
    # cold tank: UA_eff (Ta2 - Tc) - eta(lift) P_pelt
    eta = max(0.0, th.eta0 - th.eta_slope * lift_lin)
    A[c, c] = -th.UA_cold_eff / spec.C_cold
    B[c, U_TA2] = th.UA_cold_eff / spec.C_cold
    B[c, U_PP] = -eta / spec.C_cold
    return LinearModel(A, B)


def discrete_model(spec: RigSpec, th: RigTheta, flow_lpm: float, lift_lin: float, dt: float) -> LinearModel:
    return continuous_model(spec, th, flow_lpm, lift_lin).discretize(dt)


def with_theta(th: RigTheta, **kw) -> RigTheta:
    return replace(th, **kw)


def clamp01(v: Optional[float]) -> float:
    if v is None or not math.isfinite(v):
        return 0.0
    return min(1.0, max(0.0, float(v)))
