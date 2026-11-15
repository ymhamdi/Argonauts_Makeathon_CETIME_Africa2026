"""Grey-box RC thermal model shared by the Kalman filter, the MPC and the simulator.

Per layer i of a tank:   C_i dT_i/dt = Q_in,i - Q_out,i - UA_i (T_i - T_amb) + mixing + advection

State  T = [T_hot_1..T_hot_n (top->bottom), T_cold_1..T_cold_m]
Input  u = [P_heater, Q_cold, T_amb_hot, T_amb_cold, d_cold]

* Hot loop (pump_1): water leaves the hot tank at the top, gives Q_drive = Q_cold / COP
  to the chiller, comes back at the bottom. With flow f the layers move up one
  slot (advection, linear in T for a *given* f), and the bottom layer receives
  the return water -> net heat removed from the bottom layer = Q_drive.
* Chiller removes Q_cold from the bottom layer of the cold tank.
* d_cold: unmodelled heat gain of the cold tank (pump_2 branch, whose flow is not
  measured). It is an *unknown* the Kalman filter estimates; never computed from a
  made-up pump_2 flow.

For a fixed flow the model is linear in (T, u) -> linear (time-varying) Kalman
filter; no EKF needed. The MPC uses one linearisation flow over its horizon.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.linalg import expm

from .config import CP_WATER, LPM_TO_M3S, RHO_WATER, SiteConfig

U_NAMES = ("P_heater", "Q_cold", "T_amb_hot", "T_amb_cold", "d_cold")
IU_PH, IU_QC, IU_TAH, IU_TAC, IU_D = range(5)


@dataclass(frozen=True)
class Theta:
    UA_hot: float
    UA_cold: float
    COP: float


@dataclass
class LinearModel:
    A: np.ndarray  # (n, n)
    B: np.ndarray  # (n, 5)

    def discretize(self, dt: float) -> "LinearModel":
        """Exact zero-order-hold discretisation."""
        n, m = self.B.shape
        M = np.zeros((n + m, n + m))
        M[:n, :n] = self.A
        M[:n, n:] = self.B
        E = expm(M * dt)
        return LinearModel(E[:n, :n], E[:n, n:])


def continuous_model(site: SiteConfig, theta: Theta, flow_lpm: float) -> LinearModel:
    th, tc = site.tank_hot, site.tank_cold
    nh, nc = th.n_nodes, tc.n_nodes
    n = nh + nc
    A = np.zeros((n, n))
    B = np.zeros((n, len(U_NAMES)))

    def tank(off: int, cfg, UA: float, amb_col: int) -> None:
        C = cfg.node_capacity
        for i, frac in enumerate(cfg.ua_fractions):
            ua = UA * frac
            A[off + i, off + i] -= ua / C
            B[off + i, amb_col] += ua / C
            for j in (i - 1, i + 1):
                if 0 <= j < cfg.n_nodes and cfg.k_mix > 0:
                    A[off + i, off + i] -= cfg.k_mix / C
                    A[off + i, off + j] += cfg.k_mix / C

    tank(0, th, theta.UA_hot, IU_TAH)
    tank(nh, tc, theta.UA_cold, IU_TAC)

    Ch, Cc = th.node_capacity, tc.node_capacity
    # heater
    B[site.heater.node % nh, IU_PH] += 1.0 / Ch
    # pump_1 advection (upward), bottom layer gets the return stream
    g = RHO_WATER * CP_WATER * max(flow_lpm, 0.0) * LPM_TO_M3S  # W/K
    if g > 0 and nh > 1:
        for i in range(nh - 1):
            A[i, i] -= g / Ch
            A[i, i + 1] += g / Ch
        A[nh - 1, nh - 1] -= g / Ch
        A[nh - 1, 0] += g / Ch
    # drive heat to chiller leaves hot bottom layer; cold leaves cold bottom layer
    B[nh - 1, IU_QC] -= 1.0 / (theta.COP * Ch)
    B[n - 1, IU_QC] -= 1.0 / Cc
    B[n - 1, IU_D] += 1.0 / Cc
    return LinearModel(A, B)


def discrete_model(site: SiteConfig, theta: Theta, flow_lpm: float, dt: float) -> LinearModel:
    return continuous_model(site, theta, flow_lpm).discretize(dt)


def stored_energy_kwh(site: SiteConfig, T: np.ndarray, T_ref_hot: float = 20.0, T_ref_cold: float = 20.0):
    """Thermal stock of each tank relative to a reference temperature (kWh).

    Works on a single state (n,) or a trajectory (..., n). Cold stock is positive
    when the tank is colder than ``T_ref_cold``.
    """
    T = np.asarray(T, dtype=float)
    nh = site.n_hot
    e_hot = site.tank_hot.node_capacity * (T[..., :nh] - T_ref_hot).sum(-1) / 3.6e6
    e_cold = site.tank_cold.node_capacity * (T_ref_cold - T[..., nh:]).sum(-1) / 3.6e6
    return e_hot, e_cold
