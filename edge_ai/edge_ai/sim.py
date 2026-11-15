"""Synthetic rig for validating the stack before real data exists.

The "truth" plant uses the same RC structure as the estimators but with its own
(true, unknown-to-the-estimator) parameters, optional UA drift, a pump_2 cold
load nobody measures, a hardware cutoff at 60 degC, sensor noise and dropouts.
It emits telemetry keyed by the *contract* names from ``SiteConfig`` so the
adapter in ``config.Measurement`` is exercised too.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from .config import CP_WATER, LPM_TO_M3S, RHO_WATER, SiteConfig
from .thermal import IU_D, IU_PH, IU_QC, IU_TAC, IU_TAH, Theta, discrete_model


@dataclass
class TruthParams:
    UA_hot: float = 1.4
    UA_cold: float = 0.35
    COP: float = 0.6
    UA_hot_drift_per_day: float = 0.0  # W/K per day (e.g. insulation getting wet)
    pump2_load_w: float = 15.0  # heat gain of the cold tank while pump_2 runs
    pump2_power_w: float = 4.0
    pump2_hours: tuple[float, float] = (13.0, 18.0)  # daily on-window (local hours)
    T_amb_mean: float = 25.0
    T_amb_amp: float = 4.0  # daily sine amplitude
    cutoff_on: float = 60.0
    cutoff_off: float = 55.0
    noise_T: float = 0.1
    noise_P: float = 2.0
    noise_flow: float = 0.02
    p_dropout: float = 0.02  # per-variable missing probability


@dataclass
class Command:
    P_heater: float = 0.0  # W
    Q_cold: float = 0.0  # W cold requested
    flow_1_lpm: float = 0.0


class SyntheticRig:
    def __init__(self, site: SiteConfig, truth: TruthParams = TruthParams(), T0=None, t0: float = 0.0, seed: int = 0):
        self.site, self.p = site, truth
        self.rng = np.random.default_rng(seed)
        self.t = t0
        self.T = np.array(T0 if T0 is not None else [40.0] * site.n_hot + [15.0] * site.n_cold, float)
        self.cutoff = False
        self.applied = Command()
        self.q_cold_actual = 0.0
        self._cache: dict = {}

    # ---------------------------------------------------------------- exogenous
    def hour(self, t: Optional[float] = None) -> float:
        return ((self.t if t is None else t) / 3600.0) % 24.0

    def T_amb(self, t: Optional[float] = None) -> float:
        h = self.hour(t)
        return self.p.T_amb_mean + self.p.T_amb_amp * math.sin(2 * math.pi * (h - 9.0) / 24.0)

    def pump2_on(self, t: Optional[float] = None) -> bool:
        a, b = self.p.pump2_hours
        return a <= self.hour(t) < b

    def UA_hot_true(self) -> float:
        return self.p.UA_hot + self.p.UA_hot_drift_per_day * self.t / 86400.0

    # ---------------------------------------------------------------- dynamics
    def step(self, cmd: Command, dt: float) -> dict:
        s, p = self.site, self.p
        ch = s.chiller
        T_top = self.T[0]
        # hardware thermostat on the heater (hysteresis)
        if T_top >= p.cutoff_on:
            self.cutoff = True
        elif T_top <= p.cutoff_off:
            self.cutoff = False
        P_h = 0.0 if self.cutoff else float(np.clip(cmd.P_heater, 0.0, s.heater.P_max))
        flow = float(np.clip(cmd.flow_1_lpm, 0.0, s.pump_1.flow_max_lpm))
        # chiller physics: needs drive temperature and drive-side flow
        q_drive_max = RHO_WATER * CP_WATER * flow * LPM_TO_M3S * ch.drive_dT_nominal
        q_cold = float(np.clip(cmd.Q_cold, 0.0, min(ch.Q_cold_max, p.COP * q_drive_max)))
        if T_top + ch.T_drive_offset < ch.T_drive_min:
            q_cold = 0.0
        d = p.pump2_load_w if self.pump2_on() else 0.0
        theta = Theta(self.UA_hot_true(), p.UA_cold, p.COP)
        key = (round(flow, 4), round(theta.UA_hot, 4), dt)
        dm = self._cache.get(key)
        if dm is None:
            dm = self._cache[key] = discrete_model(s, theta, flow, dt)
        u = np.zeros(5)
        u[IU_PH], u[IU_QC], u[IU_TAH], u[IU_TAC], u[IU_D] = P_h, q_cold, self.T_amb(), self.T_amb(), d
        self.T = dm.A @ self.T + dm.B @ u
        self._buoyancy_mix()
        self.t += dt
        self.applied = Command(P_h, q_cold, flow)
        self.q_cold_actual = q_cold
        return self.telemetry()

    def _buoyancy_mix(self) -> None:
        """Energy-conserving inversion removal (hot water under colder water rises).

        This is the nonlinearity the linear estimator does NOT model: it shows up as
        model mismatch, which is what real data will look like."""
        nh = self.site.n_hot
        T = self.T[:nh]
        changed = True
        while changed:
            changed = False
            for i in range(nh - 1):
                if T[i + 1] > T[i] + 1e-9:
                    j = i + 1
                    while j + 1 < nh and T[j + 1] > T[i]:
                        j += 1
                    T[i : j + 1] = T[i : j + 1].mean()
                    changed = True
        self.T[:nh] = T

    # ---------------------------------------------------------------- sensors
    def _n(self, v: float, sd: float) -> Optional[float]:
        if self.rng.random() < self.p.p_dropout:
            return None
        return float(v + self.rng.normal(0.0, sd))

    def telemetry(self) -> dict:
        s, p, a = self.site, self.p, self.applied
        nh = s.n_hot
        tel: dict = {m: {} for m in (s.tank_hot.machine_id, s.tank_cold.machine_id, s.heater.machine_id,
                                     s.chiller.machine_id, s.pump_1.machine_id, s.pump_2.machine_id,
                                     s.t_amb_hot.machine, s.t_amb_cold.machine, s.cutoff.machine)}
        for i, v in enumerate(s.tank_hot.node_vars):
            tel[s.tank_hot.machine_id][v] = self._n(self.T[i], p.noise_T)
        for i, v in enumerate(s.tank_cold.node_vars):
            tel[s.tank_cold.machine_id][v] = self._n(self.T[nh + i], p.noise_T)
        tel[s.heater.machine_id][s.heater.power_var] = self._n(a.P_heater, p.noise_P)
        tel[s.chiller.machine_id][s.chiller.t_drive_var] = self._n(self.T[0] + s.chiller.T_drive_offset, p.noise_T)
        tel[s.chiller.machine_id][s.chiller.q_cold_var] = self._n(a.Q_cold, p.noise_P * 0.5)
        tel[s.pump_1.machine_id][s.pump_1.flow_var] = self._n(a.flow_1_lpm, p.noise_flow)
        tel[s.pump_1.machine_id][s.pump_1.power_var] = None  # P_pump_1: null/estimated in the contract
        tel[s.pump_2.machine_id][s.pump_2.power_var] = self._n(p.pump2_power_w if self.pump2_on() else 0.0, 0.1)
        tel[s.t_amb_hot.machine][s.t_amb_hot.name] = self._n(self.T_amb(), p.noise_T)
        tel[s.t_amb_cold.machine][s.t_amb_cold.name] = self._n(self.T_amb(), p.noise_T)
        tel[s.cutoff.machine][s.cutoff.name] = self.cutoff  # digital bit: never dropped here
        return tel


@dataclass
class ThermostatPolicy:
    """Rule-based baseline used to generate data and as an MPC comparison."""

    hot_on: float = 50.0
    hot_off: float = 56.0
    cold_on: float = 11.0
    cold_off: float = 8.0
    _heat: bool = False
    _cool: bool = False

    def __call__(self, site: SiteConfig, T: np.ndarray) -> Command:
        nh = site.n_hot
        if T[0] < self.hot_on:
            self._heat = True
        elif T[0] > self.hot_off:
            self._heat = False
        Tc = float(np.mean(T[nh:]))
        if Tc > self.cold_on:
            self._cool = True
        elif Tc < self.cold_off:
            self._cool = False
        cool = self._cool and T[0] >= site.chiller.T_drive_min
        return Command(
            P_heater=site.heater.P_max if self._heat else 0.0,
            Q_cold=site.chiller.Q_cold_max if cool else 0.0,
            flow_1_lpm=site.pump_1.flow_max_lpm if cool else 0.0,
        )


def generate_dataset(site: SiteConfig, days: float, dt: float = 60.0, truth: TruthParams = TruthParams(),
                     seed: int = 0, t0: float = 0.0):
    """Run the thermostat baseline on the truth rig. Returns (t [N], T_true [N, n_temps], d_true [N])."""
    rig = SyntheticRig(site, truth, t0=t0, seed=seed)
    pol = ThermostatPolicy()
    n = int(days * 86400 / dt)
    ts = np.empty(n)
    Ts = np.empty((n, site.n_temps))
    ds = np.empty(n)
    for k in range(n):
        rig.step(pol(site, rig.T), dt)
        ts[k], Ts[k] = rig.t, rig.T
        ds[k] = truth.pump2_load_w if rig.pump2_on() else 0.0
    return ts, Ts, ds
