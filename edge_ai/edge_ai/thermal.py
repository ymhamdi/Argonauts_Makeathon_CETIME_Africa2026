"""Grey-box RC thermal model shared by the Kalman filter, the MPC and the twin.

Per layer i of a tank:   C_i dT_i/dt = Q_in,i - Q_out,i - UA_i (T_i - T_amb) + mixing + advection

State  T = [T_top, T_mid, T_bot, T_cold]   (any number of layers per tank)
Input  u = [P_heater, T_return, Q_out, Q_drive, T_amb_hot, T_amb_cold, d_hot, d_cold]

Hot tank (contract v3 / docs/models.md topology)
* heater: ``HeaterConfig.split`` of P_heater per layer (70 % top, 30 % mid).
* pipe_12 draws from the TOP at flow f and the return enters the BOTTOM. Water moves
  up one layer (advection, linear in T for a given f).
* Two ways to close the loop (``loop``):
  - ``"return"``: the return temperature is a measured input (meter_out_1.T_return).
    Used by the Kalman filter and the twin.
  - ``"heat"``: a heat draw Q_out is the input, return = T_top - Q_out / (m c_p).
    Used by the MPC, where Q_out is a decision.
* d_hot: heat demand drawn from the top layer (W, >= 0), 0 unless a demand is modelled.

Cold tank
* chiller: COP * Q_drive removed from the bottom layer (emulated absorption chiller).
* d_cold: unmodelled heat gain (W) = cold demand drawn through pump_2, whose flow is
  not measured. The Kalman filter estimates it; it is never computed from a made-up flow.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy.linalg import expm

from .config import CP_WATER, LPM_TO_M3S, RHO_WATER, SiteConfig

U_NAMES = ("P_heater", "T_return", "Q_out", "Q_drive", "T_amb_hot", "T_amb_cold", "d_hot", "d_cold")
IU_PH, IU_TRET, IU_QOUT, IU_QD, IU_TAH, IU_TAC, IU_DH, IU_DC = range(len(U_NAMES))
N_U = len(U_NAMES)


@dataclass(frozen=True)
class Theta:
    UA_hot: float
    UA_cold: float
    COP: float


@dataclass
class LinearModel:
    A: np.ndarray  # (n, n)
    B: np.ndarray  # (n, N_U)

    def discretize(self, dt: float) -> "LinearModel":
        """Exact zero-order-hold discretisation."""
        n, m = self.B.shape
        M = np.zeros((n + m, n + m))
        M[:n, :n] = self.A
        M[:n, n:] = self.B
        E = expm(M * dt)
        return LinearModel(E[:n, :n], E[:n, n:])


def loop_conductance(flow_lpm: float) -> float:
    """m_dot * c_p of pipe_12 (W/K)."""
    return RHO_WATER * CP_WATER * max(flow_lpm, 0.0) * LPM_TO_M3S


def continuous_model(site: SiteConfig, theta: Theta, flow_lpm: float, loop: str = "return") -> LinearModel:
    if loop not in ("return", "heat"):
        raise ValueError(loop)
    th, tc = site.tank_hot, site.tank_cold
    nh, nc = th.n_nodes, tc.n_nodes
    n = nh + nc
    A = np.zeros((n, n))
    B = np.zeros((n, N_U))

    def tank(off: int, cfg, UA: float, amb_col: int) -> None:
        C = cfg.node_capacity
        for i, frac in enumerate(cfg.ua_fractions):
            A[off + i, off + i] -= UA * frac / C
            B[off + i, amb_col] += UA * frac / C
            for j in (i - 1, i + 1):
                if 0 <= j < cfg.n_nodes and cfg.k_mix > 0:
                    A[off + i, off + i] -= cfg.k_mix / C
                    A[off + i, off + j] += cfg.k_mix / C

    tank(0, th, theta.UA_hot, IU_TAH)
    tank(nh, tc, theta.UA_cold, IU_TAC)
    Ch, Cc = th.node_capacity, tc.node_capacity

    split = np.zeros(nh)
    s = np.asarray(site.heater.split, float)[:nh]
    split[: len(s)] = s
    split = split / split.sum() if split.sum() > 0 else np.eye(nh)[0]
    B[:nh, IU_PH] = split / Ch
    B[0, IU_DH] -= 1.0 / Ch

    g = loop_conductance(flow_lpm)
    if g > 0:
        for i in range(nh - 1):  # layer i receives water from layer i+1 (below)
            A[i, i] -= g / Ch
            A[i, i + 1] += g / Ch
        b = nh - 1
        A[b, b] -= g / Ch
        if loop == "return":
            B[b, IU_TRET] += g / Ch
        else:  # return = T_top - Q_out / g
            A[b, 0] += g / Ch
            B[b, IU_QOUT] -= 1.0 / Ch
    elif loop == "heat":
        B[nh - 1, IU_QOUT] -= 1.0 / Ch  # no flow: the draw is still accounted for

    B[n - 1, IU_QD] -= theta.COP / Cc
    B[n - 1, IU_DC] += 1.0 / Cc
    return LinearModel(A, B)


def discrete_model(site: SiteConfig, theta: Theta, flow_lpm: float, dt: float, loop: str = "return") -> LinearModel:
    return continuous_model(site, theta, flow_lpm, loop).discretize(dt)


def stored_energy_kwh(site: SiteConfig, T: np.ndarray, T_ref_hot: float = 20.0, T_ref_cold: float = 20.0):
    """Thermal stock of each tank relative to a reference temperature (kWh).

    Works on a single state (n,) or a trajectory (..., n). Cold stock is positive
    when the tank is colder than ``T_ref_cold``.
    """
    T = np.asarray(T, dtype=float)
    nh = site.n_hot
    e_hot = site.tank_hot.node_capacity * (T[..., :nh] - T_ref_hot).sum(-1) / 3.6e6
    e_cold = site.tank_cold.node_capacity * (T_ref_cold - T[..., nh : site.n_temps]).sum(-1) / 3.6e6
    return e_hot, e_cold


def drive_heat(g: float, T_drive: float, T_sink: float, UA_drive: float) -> float:
    """Drive-exchanger heat (W) at loop conductance g (W/K): g dT (1 - exp(-UA/g))."""
    if g <= 0 or T_drive <= T_sink:
        return 0.0
    return g * (T_drive - T_sink) * (1.0 - math.exp(-UA_drive / g))


def flow_for_drive_heat(Q_target: float, T_drive: float, T_sink: float, UA_drive: float, flow_max: float) -> float:
    """Pump_1 flow (L/min) that makes the drive exchanger take ``Q_target`` W (bisection)."""
    if Q_target <= 0 or T_drive <= T_sink:
        return 0.0
    if drive_heat(loop_conductance(flow_max), T_drive, T_sink, UA_drive) <= Q_target:
        return flow_max
    lo, hi = 0.0, flow_max
    for _ in range(50):
        mid = 0.5 * (lo + hi)
        if drive_heat(loop_conductance(mid), T_drive, T_sink, UA_drive) < Q_target:
            lo = mid
        else:
            hi = mid
    return hi
