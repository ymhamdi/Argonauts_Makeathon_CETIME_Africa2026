"""Stage 1: Kalman filter for the physical state x_t.

x = [T_hot layers (top->bottom), T_cold layers, d_cold?]

Inputs (contract v3): P_heater, pipe_12 flow (meter_out_1.flow = pump_1.flow_rate, or
the pump_1 duty estimate below the YF-S201's 1 L/min, see ``Measurement.flow_1_eff``),
meter_out_1.T_return, chiller_1.Q_drive, ambient_1/2.T_amb. For a given flow the RC
model is linear in the state, so this is a linear time-varying KF; no EKF needed.

Measurements: every tank layer (DS18B20) plus, while water flows, meter_out_1.T_supply
as a second view of the top layer (the pipe draws from the top).

Missing measurements (``nan``) are dropped row by row; missing *inputs* are held at
their last valid value and listed in ``KalmanStep.inputs_held``. Q_cold (signed by the
ESP32 as COP_used * Q_drive) is never used: the filter applies its own COP estimate.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .config import KalmanConfig, Measurement, SiteConfig
from .thermal import IU_DC, IU_PH, IU_QD, IU_TAC, IU_TAH, IU_TRET, N_U, Theta, discrete_model

MIN_FLOW_FOR_SUPPLY_LPM = 0.1


@dataclass
class KalmanStep:
    x: np.ndarray
    P: np.ndarray
    innovation: np.ndarray  # y - H x_prior over all measurement rows (nan where missing)
    S_diag: np.ndarray
    nis: float  # normalised innovation squared over the used rows (chi2, dof = n_used)
    n_used: int
    inputs_held: tuple[str, ...] = ()
    flow_source: str = "missing"  # "measured" | "duty_estimate" | "missing" (A5)

    @property
    def normalized_innovation(self) -> np.ndarray:
        return self.innovation / np.sqrt(self.S_diag)


class TankKalmanFilter:
    def __init__(self, site: SiteConfig, theta: Theta, cfg: KalmanConfig = KalmanConfig(), x0=None):
        self.site, self.cfg, self.theta = site, cfg, theta
        self.nT = site.n_temps
        self.has_d = cfg.estimate_cold_load
        self.n = self.nT + (1 if self.has_d else 0)
        self.x = np.full(self.n, np.nan)
        self.P = np.diag([cfg.P0_temp] * self.nT + ([cfg.P0_load] if self.has_d else []))
        rows = [np.eye(self.n)[i] for i in range(self.nT)]
        r = [cfg.r_temp] * self.nT
        if cfg.use_t_supply:
            rows.append(np.eye(self.n)[0])
            r.append(cfg.r_t_supply)
        self.H = np.array(rows)
        self.R = np.diag(r)
        self.n_meas = len(rows)
        self._last_inputs: dict[str, float] = {}
        self.initialized = False
        if x0 is not None:
            x0 = np.asarray(x0, float)
            self.x[: len(x0)] = x0
            if self.has_d and len(x0) == self.nT:
                self.x[-1] = 0.0
            self.initialized = True

    # ------------------------------------------------------------------ helpers
    def _y(self, m: Measurement) -> np.ndarray:
        y = list(m.T_hot) + list(m.T_cold)
        if self.cfg.use_t_supply:
            flowing = math.isfinite(m.flow_1_eff) and m.flow_1_eff >= MIN_FLOW_FOR_SUPPLY_LPM
            y.append(m.T_supply_1 if flowing else math.nan)
        return np.asarray(y, float)

    def _input(self, name: str, value: float, fallback: float, held: list[str]) -> float:
        if math.isfinite(value):
            self._last_inputs[name] = value
            return value
        held.append(name)
        return self._last_inputs.get(name, fallback)

    def _initialize(self, y: np.ndarray) -> bool:
        temps = y[: self.nT]
        if np.all(np.isnan(temps)):
            return False
        nh = self.site.n_hot
        for sl in (slice(0, nh), slice(nh, self.nT)):
            part = temps[sl]
            fill = np.nanmean(part) if np.any(np.isfinite(part)) else np.nanmean(temps)
            self.x[sl] = np.where(np.isnan(part), fill, part)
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
        nh = self.site.n_hot
        u = np.zeros(N_U)
        u[IU_PH] = self._input("P_heater", m.P_heater, 0.0, held)
        if m.cutoff_tripped:
            u[IU_PH] = 0.0  # KSD301 open: the heater is electrically off
        u[IU_TRET] = self._input("T_return_1", m.T_return_1, float(self.x[nh - 1]), held)
        u[IU_QD] = self._input("Q_drive", m.Q_drive, 0.0, held)
        u[IU_TAH] = self._input("T_amb_hot", m.T_amb_hot, cfg.T_amb_fallback, held)
        u[IU_TAC] = self._input("T_amb_cold", m.T_amb_cold, cfg.T_amb_fallback, held)
        flow = self._input("flow_1", m.flow_1_eff, 0.0, held)

        # ---- predict
        dm = discrete_model(self.site, self.theta, flow, dt, loop="return")
        Bu = dm.B.copy()
        Bu[:, IU_DC] = 0.0
        if self.has_d:
            F = np.zeros((self.n, self.n))
            F[: self.nT, : self.nT] = dm.A
            F[: self.nT, -1] = dm.B[:, IU_DC]
            F[-1, -1] = 1.0
            Bu = np.vstack([Bu, np.zeros((1, N_U))])
        else:
            F = dm.A
        q = [cfg.q_temp_hot] * nh + [cfg.q_temp_cold] * self.site.n_cold
        Q = np.diag([qi * dt for qi in q] + ([cfg.q_load * dt] if self.has_d else []))
        x_prior = F @ self.x + Bu @ u
        P_prior = F @ self.P @ F.T + Q

        # ---- correct (rows with a valid measurement only)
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
        return KalmanStep(self.x.copy(), self.P.copy(), np.where(ok, innov, np.nan), S_diag, nis,
                          int(ok.sum()), tuple(held), m.flow_1_source)

    @property
    def temps(self) -> np.ndarray:
        return self.x[: self.nT].copy()

    @property
    def cold_load(self) -> float:
        return float(self.x[-1]) if self.has_d else math.nan
