"""Stage 1 -- Kalman filter for the physical state x_t.

x = [T_hot (n_hot layers), T_cold (n_cold layers), d_cold?]

The RC model is linear in the state for a given (measured) pump_1 flow, so this is a
linear time-varying KF -- an EKF is not needed. ``d_cold`` (optional, on by default)
is a random-walk estimate of the cold tank's unmodelled heat gain (pump_2 branch).

Missing measurements (``nan``) are dropped row-by-row; missing *inputs* are held at
their last valid value and reported in ``KalmanStep.inputs_held``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from .config import KalmanConfig, Measurement, SiteConfig
from .thermal import IU_D, IU_PH, IU_QC, IU_TAC, IU_TAH, Theta, discrete_model


@dataclass
class KalmanStep:
    x: np.ndarray  # posterior state
    P: np.ndarray  # posterior covariance
    innovation: np.ndarray  # y - H x_prior, full measurement vector (nan where missing)
    S_diag: np.ndarray  # innovation variance per measurement row (nan where missing)
    nis: float  # normalised innovation squared over used rows (chi2, dof = n_used)
    n_used: int
    inputs_held: tuple[str, ...] = ()

    @property
    def normalized_innovation(self) -> np.ndarray:
        return self.innovation / np.sqrt(self.S_diag)


class TankKalmanFilter:
    def __init__(self, site: SiteConfig, theta: Theta, cfg: KalmanConfig = KalmanConfig(), x0=None):
        self.site, self.cfg, self.theta = site, cfg, theta
        self.nT = site.n_temps
        self.has_d = cfg.estimate_cold_load
        self.n = self.nT + (1 if self.has_d else 0)
        self.x = np.full(self.n, np.nan) if x0 is None else np.asarray(x0, float).copy()
        if x0 is not None and len(self.x) == self.nT and self.has_d:
            self.x = np.append(self.x, 0.0)
        self.P = np.diag([cfg.P0_temp] * self.nT + ([cfg.P0_load] if self.has_d else []))
        # measurement rows: every temperature layer, then (optionally) T_drive
        rows = [np.eye(self.n)[i] for i in range(self.nT)]
        r = [cfg.r_temp] * self.nT
        if cfg.use_t_drive:
            rows.append(np.eye(self.n)[0])
            r.append(cfg.r_t_drive)
        self.H = np.array(rows)
        self.R = np.diag(r)
        self.n_meas = len(rows)
        self._last_inputs: dict[str, float] = {}
        self.initialized = x0 is not None

    # ------------------------------------------------------------------ helpers
    def _y(self, m: Measurement) -> np.ndarray:
        y = list(m.T_hot) + list(m.T_cold)
        if self.cfg.use_t_drive:
            y.append(m.T_drive - self.site.chiller.T_drive_offset)
        return np.asarray(y, float)

    def _input(self, name: str, value: float, fallback: float, held: list[str]) -> float:
        if not math.isnan(value):
            self._last_inputs[name] = value
            return value
        held.append(name)
        return self._last_inputs.get(name, fallback)

    def _initialize(self, y: np.ndarray) -> bool:
        temps = y[: self.nT]
        if np.all(np.isnan(temps)):
            return False
        fill = np.nanmean(temps)
        self.x[: self.nT] = np.where(np.isnan(temps), fill, temps)
        if self.has_d:
            self.x[-1] = 0.0
        self.initialized = True
        return True

    # ------------------------------------------------------------------ API
    def set_theta(self, theta: Theta) -> None:
        self.theta = theta

    def step(self, m: Measurement, dt: float) -> KalmanStep:
        """Predict over ``dt`` seconds with the inputs of ``m``, then correct with ``m``."""
        y = self._y(m)
        if not self.initialized and not self._initialize(y):
            nanv = np.full(self.n_meas, np.nan)
            return KalmanStep(self.x.copy(), self.P.copy(), nanv, nanv, math.nan, 0, ("all",))

        held: list[str] = []
        cfg = self.cfg
        u = np.zeros(5)
        u[IU_PH] = self._input("P_heater", m.P_heater, 0.0, held)
        u[IU_QC] = self._input("Q_cold", m.Q_cold, 0.0, held)
        u[IU_TAH] = self._input("T_amb_hot", m.T_amb_hot, cfg.T_amb_fallback, held)
        u[IU_TAC] = self._input("T_amb_cold", m.T_amb_cold, cfg.T_amb_fallback, held)
        flow = self._input("flow_1", m.flow_1_lpm, 0.0, held)
        if m.cutoff_tripped:
            u[IU_PH] = 0.0  # interlock: heater element is electrically off

        # ---- predict
        dm = discrete_model(self.site, self.theta, flow, dt)
        if self.has_d:
            F = np.zeros((self.n, self.n))
            F[: self.nT, : self.nT] = dm.A
            F[: self.nT, -1] = dm.B[:, IU_D]
            F[-1, -1] = 1.0
            Bu = np.vstack([dm.B, np.zeros((1, 5))])
            Bu[:, IU_D] = 0.0
        else:
            F, Bu = dm.A, dm.B.copy()
            Bu[:, IU_D] = 0.0
        q = [cfg.q_temp_hot] * self.site.n_hot + [cfg.q_temp_cold] * self.site.n_cold
        Q = np.diag([qi * dt for qi in q] + ([cfg.q_load * dt] if self.has_d else []))
        x_prior = F @ self.x + Bu @ u
        P_prior = F @ self.P @ F.T + Q

        # ---- correct (only rows with a valid measurement)
        innov = y - self.H @ x_prior
        S_full = self.H @ P_prior @ self.H.T + self.R
        ok = ~np.isnan(y)
        S_diag = np.where(ok, np.diag(S_full), np.nan)
        if ok.any():
            H, R = self.H[ok], self.R[np.ix_(ok, ok)]
            S = H @ P_prior @ H.T + R
            K = np.linalg.solve(S, H @ P_prior).T
            nu = innov[ok]
            self.x = x_prior + K @ nu
            IKH = np.eye(self.n) - K @ H
            self.P = IKH @ P_prior @ IKH.T + K @ R @ K.T  # Joseph form
            nis = float(nu @ np.linalg.solve(S, nu))
        else:
            self.x, self.P, nis = x_prior, P_prior, math.nan
        self.P = 0.5 * (self.P + self.P.T)
        return KalmanStep(self.x.copy(), self.P.copy(), np.where(ok, innov, np.nan), S_diag, nis, int(ok.sum()), tuple(held))

    @property
    def temps(self) -> np.ndarray:
        return self.x[: self.nT].copy()

    @property
    def cold_load(self) -> float:
        return float(self.x[-1]) if self.has_d else math.nan
