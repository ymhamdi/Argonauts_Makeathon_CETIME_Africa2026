"""Simulation twin of the rig (contract v3 topology) for end-to-end tests.

Uses the SAME RC model as Stage 1 (``thermal.py``) with KNOWN true parameters from
``TWIN_TRUTH`` (one dict), plus the pipe and drive exchanger of docs/models.md:

  heater (HeaterConfig.split) -> tank_hot_1 (3 or 4 layers) -> pipe_12 supply leg -> chiller_1
  drive exchanger (Q_drive) -> return leg -> tank_hot_1 bottom.   chiller: Q_cold = COP * Q_drive
  cools tank_cold_1; pump_2 draws the cold DEMAND from it, following data/demand_pattern.py
  (unmeasured: flow_rate always null). The pattern's heat demand is drawn from the hot top
  layer only if ``TwinConfig.apply_heat_demand`` (off by default: the rig has no hot-demand path).

Flowmeters (YF-S201) read from 1 L/min only: below that the twin reports a garbage value
(true x U(0, 1.5)), like a hall sensor that barely turns. pump_1's true flow follows
``TwinConfig.pump_curve`` (default: the same placeholder curve as the config).

Synthetic assumption (flagged in README): in the twin the emulated absorption chiller
REALLY cools the cold tank by COP * Q_drive. On the rig only the Peltier's few watts
do (docs/variables.md); the cold side there needs its own model.

Interlocks as in docs/models.md: KSD301 opens at 60 degC and closes at 50 degC (sets
``cutoff_tripped``); the STM32 holds the heater at 0 from 59 degC until 57 degC;
Peltier/chiller off below T_drive_min or at T_min. Trips can be injected.

Telemetry is keyed by contract names (``SiteConfig``) with DS18B20-like noise and
dropouts, every 5 s window like the ESP32 sends it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Callable, Optional

import numpy as np

from .config import DS18B20_SD, YF_S201_MIN_LPM, Measurement, SiteConfig, meter_heat_w
from .data.demand_pattern import DemandConfig, DemandPattern
from .thermal import (IU_DC, IU_DH, IU_PH, IU_QD, IU_TAC, IU_TAH, IU_TRET, N_U, Theta, discrete_model, drive_heat,
                      flow_for_drive_heat, loop_conductance)

# ---- the ONE place with the twin's "true" parameters --------------------------------
TWIN_TRUTH: dict = {
    "UA_hot": 0.5,  # W/K
    "UA_cold": 0.3,  # W/K
    "COP": 0.7,  # Q_cold / Q_drive
    "UA_leg": 0.19,  # W/K per pipe leg (docs/models.md: ~5 % loss)
    "UA_drive": 6.5,  # W/K drive exchanger (docs/models.md)
    "T_amb_mean": (24.0, 23.0),  # site1, site2
    "T_amb_amp": (1.5, 1.5),  # daily sine amplitude
}


@dataclass
class TwinConfig:
    truth: dict = field(default_factory=lambda: dict(TWIN_TRUTH))
    sd_T: float = DS18B20_SD  # temperature sensor noise (configurable)
    sd_flow: float = 0.02  # L/min
    sd_P: float = 2.0  # W
    p_dropout: float = 0.01  # per-variable missing probability (not for status bits)
    demand: DemandConfig = DemandConfig()  # pump_2 cold load (+ optional heat demand)
    apply_heat_demand: bool = False
    pump_curve: Optional[tuple[tuple[float, float], ...]] = None  # true pump_1 duty->flow; None = config curve
    flowmeter_min_lpm: float = YF_S201_MIN_LPM
    cop_used: float = 0.7  # COP_used the ESP32 signs (contract prior)
    trips: tuple[tuple[float, float], ...] = ()  # forced KSD301-open windows (t0, t1) in s
    ua_hot_change: Optional[tuple[float, float]] = None  # (t, factor): fouling / insulation loss
    ua_cold_change: Optional[tuple[float, float]] = None
    cold_load_fn: Optional[Callable[[float], float]] = None  # overrides the demand pattern's cold load (W)
    seed: int = 0


@dataclass
class Duties:
    heater: float = 0.0
    pump_1: float = 0.0
    chiller: float = 0.0
    pump_2: Optional[float] = None  # None = twin's own pump_2 schedule (demand side)


class Twin:
    def __init__(self, site: SiteConfig, cfg: TwinConfig = TwinConfig(), T0=None, t0: float = 0.0):
        self.site, self.cfg, self.tr = site, cfg, cfg.truth
        self.rng = np.random.default_rng(cfg.seed)
        self.t = t0
        if T0 is None:
            T0 = list(np.linspace(45.0, 42.0, site.n_hot)) + [14.0] * site.n_cold
        self.T = np.array(T0, float)
        if self.T.shape != (site.n_temps,):
            raise ValueError(f"T0 needs {site.n_temps} temperatures")
        self.demand = DemandPattern(cfg.demand)
        self.d_hot = 0.0
        self.T_drive = float(self.T_amb(1))
        self.ksd_open = False
        self.stm32_hold = False
        self.flow = 0.0
        self.P_heater = 0.0
        self.Q_drive = 0.0
        self.T_ret1 = self.T[site.n_hot - 1]
        self.T_ret2 = self.T_drive
        self.d_cold = 0.0
        self.duties = Duties()
        self.pump2_duty = 0.0
        self.chiller_on = False
        self._cache: dict = {}

    # ---------------------------------------------------------------- truth
    def theta_true(self, t: Optional[float] = None) -> Theta:
        t = self.t if t is None else t
        ua_h, ua_c = self.tr["UA_hot"], self.tr["UA_cold"]
        if self.cfg.ua_hot_change and t >= self.cfg.ua_hot_change[0]:
            ua_h *= self.cfg.ua_hot_change[1]
        if self.cfg.ua_cold_change and t >= self.cfg.ua_cold_change[0]:
            ua_c *= self.cfg.ua_cold_change[1]
        return Theta(ua_h, ua_c, self.tr["COP"])

    def hour(self, t: Optional[float] = None) -> float:
        return ((self.t if t is None else t) / 3600.0) % 24.0

    def T_amb(self, site_idx: int, t: Optional[float] = None) -> float:
        h = self.hour(t)
        return self.tr["T_amb_mean"][site_idx] + self.tr["T_amb_amp"][site_idx] * math.sin(2 * math.pi * (h - 9.0) / 24.0)

    def _pump2(self, t: float) -> tuple[float, float]:
        """(duty, cold load W) of the demand side: pump_2 emulates the scripted cold demand."""
        full = self.cfg.demand.cold_w_at_full_duty
        load = (max(0.0, float(self.cfg.cold_load_fn(t))) if self.cfg.cold_load_fn is not None
                else float(self.demand.cold_w(t)))
        duty = min(load / full, 1.0)
        return duty, duty * full

    def true_flow(self, duty: float) -> float:
        curve = self.cfg.pump_curve or self.site.pump_1.duty_curve
        d, f = zip(*curve)
        return float(np.interp(float(np.clip(duty, 0, 1)), d, f))

    def _tripped_forced(self) -> bool:
        return any(a <= self.t < b for a, b in self.cfg.trips)

    # ---------------------------------------------------------------- dynamics
    def step(self, d: Duties, dt: float) -> dict:
        s, tr = self.site, self.tr
        nh = s.n_hot
        Ta1, Ta2 = self.T_amb(0), self.T_amb(1)
        T_top = self.T[0]
        # KSD301 (hardware) + forced trips; STM32 hold at T_max - 1
        if T_top >= 60.0:
            self._ksd_phys = True
        elif T_top <= 50.0:
            self._ksd_phys = False
        self.ksd_open = self._ksd_phys or self._tripped_forced()
        if T_top >= 59.0:
            self.stm32_hold = True
        elif T_top <= 57.0:
            self.stm32_hold = False
        heater_ok = not (self.ksd_open or self.stm32_hold)
        duty_h = float(np.clip(d.heater, 0, 1)) if heater_ok else 0.0
        self.P_heater = s.heater.P_max * duty_h

        self.flow = self.true_flow(d.pump_1)
        g = loop_conductance(self.flow)
        if g > 0:
            self.T_drive = Ta1 + (T_top - Ta1) * math.exp(-tr["UA_leg"] / g)
        else:
            self.T_drive += (Ta2 - self.T_drive) * (1 - math.exp(-dt / 600.0))  # stagnant pipe cools
        Tc = self.T[nh]
        self.chiller_on = (d.chiller > 0 and g > 0 and self.T_drive >= s.chiller.T_drive_min
                           and Tc > s.tank_cold.safety.lo)
        self.Q_drive = drive_heat(g, self.T_drive, Ta2, tr["UA_drive"]) if self.chiller_on else 0.0
        self.T_ret2 = self.T_drive - self.Q_drive / g if g > 0 else self.T_drive
        self.T_ret1 = Ta1 + (self.T_ret2 - Ta1) * math.exp(-tr["UA_leg"] / g) if g > 0 else self.T[nh - 1]

        if d.pump_2 is None:
            self.pump2_duty, self.d_cold = self._pump2(self.t)
        else:
            self.pump2_duty = float(np.clip(d.pump_2, 0, 1))
            self.d_cold = self.cfg.demand.cold_w_at_full_duty * self.pump2_duty
        self.d_hot = float(self.demand.heat_w(self.t)) if self.cfg.apply_heat_demand else 0.0
        th = self.theta_true()
        key = (round(self.flow, 5), th.UA_hot, th.UA_cold, dt)
        dm = self._cache.get(key)
        if dm is None:
            if len(self._cache) > 4096:
                self._cache.clear()
            dm = self._cache[key] = discrete_model(s, th, self.flow, dt, loop="return")
        u = np.zeros(N_U)
        u[IU_PH], u[IU_TRET], u[IU_QD], u[IU_TAH], u[IU_TAC], u[IU_DC], u[IU_DH] = (
            self.P_heater, self.T_ret1, self.Q_drive, Ta1, Ta2, self.d_cold, self.d_hot)
        self.T = dm.A @ self.T + dm.B @ u
        self.t += dt
        self.duties = replace(d, heater=duty_h)
        return self.telemetry()

    _ksd_phys = False

    # ---------------------------------------------------------------- sensors
    def _n(self, v: float, sd: float) -> Optional[float]:
        if self.rng.random() < self.cfg.p_dropout:
            return None
        return float(v + self.rng.normal(0.0, sd))

    def _flowmeter(self, true_lpm: float) -> Optional[float]:
        """YF-S201: noisy in range, garbage below ``flowmeter_min_lpm``."""
        if true_lpm < self.cfg.flowmeter_min_lpm:
            if self.rng.random() < self.cfg.p_dropout:
                return None
            return float(true_lpm * self.rng.uniform(0.0, 1.5))
        return self._n(true_lpm, self.cfg.sd_flow)

    def telemetry(self) -> dict:
        s, c, d = self.site, self.cfg, self.duties
        nh = s.n_hot
        Ta1, Ta2 = self.T_amb(0), self.T_amb(1)
        mo, mi = s.meter_out, s.meter_in
        flow_meas_1 = self._flowmeter(self.flow)
        flow_meas_2 = self._flowmeter(self.flow)  # a different physical flowmeter
        Ts1, Tr1 = self._n(self.T[0], c.sd_T), self._n(self.T_ret1, c.sd_T)
        Ts2, Tr2 = self._n(self.T_drive, c.sd_T), self._n(self.T_ret2, c.sd_T)
        # node 2's ESP32 formula: Q_drive from meter_in_2's own window values; null if any is missing
        q_drive = (None if None in (flow_meas_2, Ts2, Tr2)
                   else meter_heat_w(flow_meas_2, Ts2, Tr2, mi))
        tel: dict = {
            s.heater.machine_id: {s.heater.power_var: self._n(self.P_heater, c.sd_P),
                                  s.heater.duty_var: d.heater, s.heater.cutoff_var: self.ksd_open},
            s.tank_hot.machine_id: {v: self._n(self.T[i], c.sd_T) for i, v in enumerate(s.tank_hot.node_vars)},
            s.tank_cold.machine_id: {v: self._n(self.T[nh + i], c.sd_T) for i, v in enumerate(s.tank_cold.node_vars)},
            s.pump_1.machine_id: {s.pump_1.duty_var: d.pump_1, s.pump_1.power_var: s.pump_1.P_nominal * d.pump_1},
            s.pump_2.machine_id: {s.pump_2.duty_var: self.pump2_duty, "flow_rate": None,
                                  s.pump_2.power_var: s.pump_2.P_nominal * self.pump2_duty},
            mo.machine_id: {mo.flow_var: flow_meas_1, mo.t_supply_var: Ts1, mo.t_return_var: Tr1},
            mi.machine_id: {mi.flow_var: flow_meas_2, mi.t_supply_var: Ts2, mi.t_return_var: Tr2},
            s.chiller.machine_id: {
                s.chiller.t_drive_var: self._n(self.T_drive, c.sd_T),
                s.chiller.p_peltier_var: 60.0 * d.chiller if self.chiller_on else 0.0,
                s.chiller.duty_var: d.chiller if self.chiller_on else 0.0,
                s.chiller.q_drive_var: q_drive,
                s.chiller.cop_used_var: c.cop_used,
                s.chiller.q_cold_var: None if q_drive is None else c.cop_used * q_drive,
            },
            s.t_amb_hot.machine: {s.t_amb_hot.name: self._n(Ta1, c.sd_T)},
            s.t_amb_cold.machine: {s.t_amb_cold.name: self._n(Ta2, c.sd_T)},
        }
        return tel


@dataclass
class RuleController:
    """Thermostat-style baseline with some excitation (used to generate data)."""

    hot_on: float = 49.0
    hot_off: float = 54.0  # stays under the 55 degC cap the MPC must respect (A4)
    cold_on: float = 11.0
    cold_off: float = 7.0
    pump_on_duty: float = 0.6
    pump_idle_duty: float = 0.0
    seed: int = 0
    _heat: bool = False
    _cool: bool = False
    _duty_h: float = 1.0
    _next_change: float = 0.0

    def __call__(self, site: SiteConfig, T: np.ndarray, t: float) -> Duties:
        if not hasattr(self, "_rng"):
            self._rng = np.random.default_rng(self.seed)
        if t >= self._next_change:  # hourly random heater duty: excitation for the RLS
            self._duty_h = float(self._rng.uniform(0.4, 1.0))
            self._next_change = t + 3600.0
        if T[0] < self.hot_on:
            self._heat = True
        elif T[0] > self.hot_off:
            self._heat = False
        Tc = float(np.mean(T[site.n_hot:site.n_temps]))
        if Tc > self.cold_on:
            self._cool = True
        elif Tc < self.cold_off:
            self._cool = False
        cool = self._cool and T[0] + site.chiller.T_drive_offset >= site.chiller.T_drive_min
        return Duties(
            heater=self._duty_h if self._heat else 0.0,
            pump_1=self.pump_on_duty if cool else self.pump_idle_duty,  # 0.6 -> 1.2 L/min, in YF-S201 range
            chiller=site.chiller.on_duty if cool else 0.0,
        )


def generate_dataset(site: SiteConfig, days: float, dt: float = 60.0, cfg: TwinConfig = TwinConfig(), t0: float = 0.0):
    """Rule-controlled twin, truth only. Returns (t [N], T_true [N, n_temps], d_cold_true [N])."""
    tw = Twin(site, replace(cfg, p_dropout=0.0), t0=t0)
    ctl = RuleController(seed=cfg.seed)
    n = int(days * 86400 / dt)
    ts, Ts, ds = np.empty(n), np.empty((n, site.n_temps)), np.empty(n)
    for k in range(n):
        tw.step(ctl(site, tw.T, tw.t), dt)
        ts[k], Ts[k], ds[k] = tw.t, tw.T, tw.d_cold
    return ts, Ts, ds
