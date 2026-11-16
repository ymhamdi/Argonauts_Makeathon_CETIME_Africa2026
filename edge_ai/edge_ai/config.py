"""Contract mapping and physical configuration.

This is the ONLY file that knows contract variable names (machine id + variable
name as they appear in telemetry ``values``). Everything else works on the
internal vectors built by :class:`Measurement`.

Names follow contract v3: ``contract/site.example.json`` (``machine_types``) and
``docs/variables.md`` on branch ``mayssam/multi-node``. Remaining conflicts are
listed in README.md, section "Contract v3: remaining gaps", and every proposed
contract change in docs/CONTRACT_CHANGES_PROPOSED.md.

Parameters carry a ``theta_source``: "contract" (from site.example.json), "assumed"
(team decision / placeholder, see ``PARAM_SOURCES``) or "rls" (refined online).
Values marked TODO wait for the hardware owner.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

import numpy as np
from typing import Mapping, Optional, Sequence

RHO_WATER = 1000.0  # kg/m3
CP_WATER = 4186.0  # J/(kg K)
LPM_TO_M3S = 1.0 / 60000.0
# DS18B20 random noise (team decision, A6). The +-0.5 degC accuracy spec is mostly a fixed
# per-probe offset, handled by SiteConfig.probe_offsets (calibration), not by the filter.
DS18B20_SD = 0.1
YF_S201_MIN_LPM = 1.0  # YF-S201 hall flowmeter: readings below this are untrusted (A5)

# Hot-tank layer names. The contract has 3 (T_top/T_mid/T_bot); the rig has 4 DS18B20 in
# the tank. The 4-layer names are a PROPOSAL (docs/CONTRACT_CHANGES_PROPOSED.md).
HOT_LAYER_VARS = {
    3: ("T_top", "T_mid", "T_bot"),
    4: ("T_top", "T_mid_hi", "T_mid_lo", "T_bot"),
}
# Heater share per hot layer, top -> bottom. 3 layers: docs/models.md (70 % top, 30 % mid).
# 4 layers: the 30 % "mid" share split over both middle layers. TODO hardware owner: element position.
HEATER_SPLIT = {3: (0.7, 0.3, 0.0), 4: (0.7, 0.15, 0.15, 0.0)}

# theta_source of every parameter that is NOT read from the contract as-is.
PARAM_SOURCES: dict[str, str] = {
    "chiller_1.COP_nominal": "assumed",  # fixed at 0.7, not estimated on the rig (A1)
    "chiller_1.HX_drive_UA": "assumed",  # 6.5 W/K, docs/models.md simulator value (A3)
    "pipe_12.UA_leg": "assumed",  # 0.19 W/K per leg (A3)
    "tank_hot_1.volume_m3": "assumed",  # TODO hardware owner
    "tank_cold_1.volume_m3": "assumed",  # TODO hardware owner
    "pump_1.duty_curve": "assumed",  # TODO calibrate on rig
    "tank_hot_1.UA_loss": "rls",
    "tank_cold_1.UA_loss": "rls",
}


@dataclass(frozen=True)
class VarRef:
    """A contract variable: ``values[name]`` in telemetry of ``machine``."""

    machine: str
    name: str


@dataclass(frozen=True)
class Bounds:
    lo: float = -math.inf
    hi: float = math.inf


@dataclass(frozen=True)
class TankConfig:
    machine_id: str
    node_vars: tuple[str, ...]  # contract names of the layer sensors, top -> bottom
    volume_m3: float
    UA_loss_prior: float  # W/K, whole tank
    k_mix: float = 2.0  # W/K between neighbouring layers
    safety: Bounds = Bounds()  # heavy soft penalty in the MPC
    use: Bounds = Bounds()  # lighter penalty

    @property
    def n_nodes(self) -> int:
        return len(self.node_vars)

    @property
    def capacity(self) -> float:
        return RHO_WATER * CP_WATER * self.volume_m3

    @property
    def node_capacity(self) -> float:
        return self.capacity / self.n_nodes

    @property
    def ua_fractions(self) -> tuple[float, ...]:
        return tuple(1.0 / self.n_nodes for _ in range(self.n_nodes))


@dataclass(frozen=True)
class HeaterConfig:
    machine_id: str = "heater_1"
    power_var: str = "P_heater"
    duty_var: str = "duty"
    cutoff_var: str = "cutoff_tripped"  # status bit: GPIO after the KSD301
    P_max: float = 300.0  # W, P_nominal
    split: tuple[float, ...] = (0.7, 0.3, 0.0)  # share of P_heater per hot layer, top -> bottom (docs/models.md)


@dataclass(frozen=True)
class ChillerConfig:
    machine_id: str = "chiller_1"
    t_drive_var: str = "T_drive"
    q_drive_var: str = "Q_drive"  # estimated by node 2's ESP32 from meter_in_2
    q_cold_var: str = "Q_cold"  # = COP_used * Q_drive: NEVER used to estimate COP
    cop_used_var: str = "COP_used"
    p_peltier_var: str = "P_peltier"
    duty_var: str = "duty"
    COP_nominal: float = 0.7  # Q_cold / Q_drive. theta_source "assumed": FIXED, not estimated (A1)
    T_drive_min: float = 45.0  # degC
    Q_drive_max: float = 250.0  # W, drive heat the exchanger can take (placeholder)
    drive_dT_nominal: float = 2.5  # K across the drive exchanger (flow target when unmeasured)
    T_drive_offset: float = -0.5  # T_drive ~= T_hot_top + offset: the supply-leg loss (UA_leg) at min_run_flow
    on_duty: float = 0.2  # Peltier duty sent when the MPC runs the chiller (demo plan value)
    P_nominal: float = 60.0  # W, Peltier rated electric power
    UA_drive_prior: float = 6.5  # W/K, HX_drive UA. theta_source "assumed" (A3, proposed contract param)
    # pump_1 keeps circulating at this flow while the chiller is off (MPC policy). With the pump
    # stopped, the heater's heat stays in the top layer and the MPC's flow-linearised model
    # under-predicts T_top (48 h closed loop: 59 degC, the STM32 cut took over). Continuous
    # minimum circulation keeps the model valid and T_drive fresh, for ~0.5 W of pump power plus
    # the pipe's standing loss. Set to 0 to stop the pump: the MPC then adds a no-flow bound.
    pump_idle_flow_lpm: float = 0.15
    # pump_1 flow floor while the chiller runs. Below it the supply-leg loss exceeds
    # T_drive_offset (docs/models.md UA_leg ~0.19 W/K: ~1.8 % of T_top - T_amb at 0.15 L/min,
    # ~7 % at 0.04 L/min) and the chiller drops out on T_drive < T_drive_min.
    min_run_flow_lpm: float = 0.15


@dataclass(frozen=True)
class PumpConfig:
    machine_id: str
    flow: Optional[VarRef]  # None = no flow sensor (pump_2): never fabricated
    power_var: Optional[str] = "P_pump"  # estimated/optional in the contract
    duty_var: str = "duty"
    flow_max_lpm: float = 2.0
    P_nominal: float = 6.0
    # flow = f(duty), piecewise linear through these (duty, L/min) points. Used whenever the
    # flowmeter reads below its range (A5). Placeholder linear curve: TODO calibrate on rig.
    duty_curve: tuple[tuple[float, float], ...] = ((0.0, 0.0), (1.0, 2.0))

    def flow_from_duty(self, duty: float) -> float:
        if not math.isfinite(duty):
            return math.nan
        d, f = zip(*self.duty_curve)
        return float(np.interp(min(max(duty, 0.0), 1.0), d, f))

    def duty_for_flow(self, flow_lpm: float) -> float:
        d, f = zip(*self.duty_curve)
        return float(np.interp(max(flow_lpm, 0.0), f, d))


@dataclass(frozen=True)
class MeterConfig:
    machine_id: str
    flow_var: str = "flow"
    t_supply_var: str = "T_supply"
    t_return_var: str = "T_return"
    rho_kg_per_l: float = 1.0
    c_p: float = CP_WATER
    trusted_min_lpm: float = YF_S201_MIN_LPM  # below this the reading is not used (A5)


@dataclass(frozen=True)
class SiteConfig:
    tank_hot: TankConfig = TankConfig(
        machine_id="tank_hot_1",
        node_vars=HOT_LAYER_VARS[3],  # contract v3 (team decision). make_site(4) once the 4th probe is in the frame
        volume_m3=0.002,  # TODO hardware owner: real stratified-tank volume (placeholder = contract value)
        UA_loss_prior=0.5,
        k_mix=2.0,
        # MPC plans at or below 55 degC (A4). STM32 cuts at 59, KSD301 at 60: never relied on.
        safety=Bounds(5.0, 55.0),
        use=Bounds(-math.inf, math.inf),
    )
    tank_cold: TankConfig = TankConfig(
        machine_id="tank_cold_1",
        node_vars=("T_cold",),
        volume_m3=0.001,  # TODO hardware owner: real cold-tank volume (placeholder = contract value)
        UA_loss_prior=0.3,
        k_mix=0.0,
        safety=Bounds(5.0, 40.0),  # T_min 5
        use=Bounds(-math.inf, 12.0),  # T_cold_nominal 12; the MPC backs off from it (MPCConfig.cold_backoff_K)
    )
    heater: HeaterConfig = HeaterConfig(split=HEATER_SPLIT[3])
    chiller: ChillerConfig = ChillerConfig()
    # pump_1 drives pipe_12; its flow_rate is the SAME sensor as meter_out_1.flow.
    pump_1: PumpConfig = PumpConfig("pump_1", flow=VarRef("meter_out_1", "flow"))
    # pump_2: flow_rate is estimated/optional and null in the contract -> not read at all.
    pump_2: PumpConfig = PumpConfig("pump_2", flow=None)
    meter_out: MeterConfig = MeterConfig("meter_out_1")  # site1 pipe outlet
    meter_in: MeterConfig = MeterConfig("meter_in_2")  # site2 pipe inlet = chiller drive side
    t_amb_hot: VarRef = VarRef("ambient_1", "T_amb")
    t_amb_cold: VarRef = VarRef("ambient_2", "T_amb")
    pipe_loss_frac: float = 0.05  # pipe_12 expected_loss_pct
    pump_2_on_duty: float = 0.05  # pump_2 duty above this = cold load may be drawn
    # pump_2 is the cold DEMAND (A2): not commanded by the MPC; it follows data/demand_pattern.py.
    cold_rls_requires_pump2_off: bool = True  # the pump_2 load is unmeasured
    decision_period_s: float = 300.0  # control.decision_period_s
    hot_plan_max_C: float = 55.0  # hard cap on the MPC's hot-tank upper bound (A4)
    # Per-probe DS18B20 offsets (degC), subtracted from readings: "machine.var" -> offset.
    # Calibration config, all zero for now. TODO hardware owner: ice-bath / reference calibration.
    probe_offsets: Mapping[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.tank_hot.safety.hi > self.hot_plan_max_C:
            raise ValueError(f"hot-tank planning bound {self.tank_hot.safety.hi} > {self.hot_plan_max_C} degC")
        if not self.chiller.T_drive_min < self.hot_plan_max_C:
            raise ValueError("T_drive_min must stay below 55 degC")
        if len(self.heater.split) != self.n_hot:
            raise ValueError(f"heater.split has {len(self.heater.split)} entries for {self.n_hot} hot layers")

    @property
    def n_hot(self) -> int:
        return self.tank_hot.n_nodes

    @property
    def n_cold(self) -> int:
        return self.tank_cold.n_nodes

    @property
    def n_temps(self) -> int:
        return self.n_hot + self.n_cold

    @property
    def temp_names(self) -> tuple[str, ...]:
        return tuple(f"{self.tank_hot.machine_id}.{v}" for v in self.tank_hot.node_vars) + tuple(
            f"{self.tank_cold.machine_id}.{v}" for v in self.tank_cold.node_vars
        )


Telemetry = Mapping[str, Mapping[str, Optional[float]]]
"""``{machine_id: {variable_name: value_or_None}}``: the ``values`` of the latest
window per machine. Missing machine / variable / ``None`` = missing."""


def _get(tel: Telemetry, machine: str, name: Optional[str]) -> float:
    if name is None:
        return math.nan
    v = tel.get(machine, {}).get(name)
    if v is None:
        return math.nan
    if isinstance(v, bool):
        return float(v)
    try:
        return float(v)
    except (TypeError, ValueError):
        return math.nan


def meter_heat_w(flow_lpm: float, T_supply: float, T_return: float, m: MeterConfig) -> float:
    """Q = flow/60 * rho * c_p * (T_supply - T_return), W (contract pipe_meter formula)."""
    return flow_lpm / 60.0 * m.rho_kg_per_l * m.c_p * (T_supply - T_return)


@dataclass
class Measurement:
    """One 5 s window in internal units. ``nan`` = missing."""

    T_hot: Sequence[float]
    T_cold: Sequence[float]
    P_heater: float = math.nan
    heater_duty: float = math.nan
    cutoff_tripped: Optional[bool] = None  # None = unknown
    flow_1: float = math.nan  # L/min, meter_out_1.flow (= pump_1.flow_rate)
    T_supply_1: float = math.nan
    T_return_1: float = math.nan
    flow_2: float = math.nan  # meter_in_2
    T_supply_2: float = math.nan
    T_return_2: float = math.nan
    T_drive: float = math.nan
    Q_drive_signed: float = math.nan  # chiller_1.Q_drive (ESP32 formula)
    Q_cold_signed: float = math.nan  # chiller_1.Q_cold = COP_used * Q_drive (logged only)
    COP_used: float = math.nan
    P_peltier: float = math.nan
    chiller_duty: float = math.nan
    pump_1_duty: float = math.nan
    pump_2_duty: float = math.nan
    P_pump_1: float = math.nan
    P_pump_2: float = math.nan
    T_amb_hot: float = math.nan
    T_amb_cold: float = math.nan
    site: Optional[SiteConfig] = None

    @property
    def _s(self) -> "SiteConfig":
        return self.site or DEFAULT_SITE

    def _flow(self) -> tuple[float, str]:
        """pipe_12 flow (L/min) and its source (A5).

        The YF-S201 reads only from ``trusted_min_lpm`` (1 L/min). Below that (or when the
        reading is missing) the flow comes from pump_1's duty through its calibration curve.
        """
        s = self._s
        if math.isfinite(self.flow_1) and self.flow_1 >= s.meter_out.trusted_min_lpm:
            return self.flow_1, "measured"
        f = s.pump_1.flow_from_duty(self.pump_1_duty)
        if math.isfinite(f):
            return f, "duty_estimate"
        return math.nan, "missing"

    @property
    def flow_1_eff(self) -> float:
        """pipe_12 flow actually used by the estimators and the MPC (L/min)."""
        return self._flow()[0]

    @property
    def flow_1_source(self) -> str:
        """"measured" | "duty_estimate" | "missing"."""
        return self._flow()[1]

    @property
    def Q_out_hot(self) -> float:
        """Heat leaving the hot tank through pipe_12 (W): meter_out_1 temperatures x effective flow."""
        if self.flow_1_eff == 0.0:
            return 0.0
        return meter_heat_w(self.flow_1_eff, self.T_supply_1, self.T_return_1, self._s.meter_out)

    @property
    def Q_drive_source(self) -> str:
        """"esp32" (signed value, flow in range) | "duty_estimate" (recomputed) | "missing"."""
        mi = self._s.meter_in
        if math.isfinite(self.Q_drive_signed) and math.isfinite(self.flow_2) and self.flow_2 >= mi.trusted_min_lpm:
            return "esp32"
        return "duty_estimate" if math.isfinite(self.Q_drive) else "missing"

    @property
    def Q_drive(self) -> float:
        """Drive heat into the chiller (W).

        The ESP32's signed value while meter_in_2 reads in range. Below 1 L/min the ESP32
        multiplied an untrusted flow, so Q_drive is recomputed from meter_in_2's temperatures
        and the duty-estimated flow (same pipe as meter_out_1).
        """
        mi = self._s.meter_in
        if math.isfinite(self.Q_drive_signed) and math.isfinite(self.flow_2) and self.flow_2 >= mi.trusted_min_lpm:
            return self.Q_drive_signed
        f = self.flow_1_eff
        if f == 0.0:
            return 0.0
        return meter_heat_w(f, self.T_supply_2, self.T_return_2, mi)

    @classmethod
    def from_telemetry(cls, site: SiteConfig, tel: Telemetry) -> "Measurement":
        th, tc, h, ch = site.tank_hot, site.tank_cold, site.heater, site.chiller
        mo, mi = site.meter_out, site.meter_in
        cut = tel.get(h.machine_id, {}).get(h.cutoff_var)
        f1 = site.pump_1.flow
        off = site.probe_offsets

        def temp(machine: str, var: str) -> float:
            return _get(tel, machine, var) - off.get(f"{machine}.{var}", 0.0)

        return cls(
            T_hot=[temp(th.machine_id, v) for v in th.node_vars],
            T_cold=[temp(tc.machine_id, v) for v in tc.node_vars],
            P_heater=_get(tel, h.machine_id, h.power_var),
            heater_duty=_get(tel, h.machine_id, h.duty_var),
            cutoff_tripped=None if cut is None else bool(cut),
            flow_1=_get(tel, f1.machine, f1.name) if f1 else math.nan,
            T_supply_1=temp(mo.machine_id, mo.t_supply_var),
            T_return_1=temp(mo.machine_id, mo.t_return_var),
            flow_2=_get(tel, mi.machine_id, mi.flow_var),
            T_supply_2=temp(mi.machine_id, mi.t_supply_var),
            T_return_2=temp(mi.machine_id, mi.t_return_var),
            T_drive=temp(ch.machine_id, ch.t_drive_var),
            Q_drive_signed=_get(tel, ch.machine_id, ch.q_drive_var),
            Q_cold_signed=_get(tel, ch.machine_id, ch.q_cold_var),
            COP_used=_get(tel, ch.machine_id, ch.cop_used_var),
            P_peltier=_get(tel, ch.machine_id, ch.p_peltier_var),
            chiller_duty=_get(tel, ch.machine_id, ch.duty_var),
            pump_1_duty=_get(tel, site.pump_1.machine_id, site.pump_1.duty_var),
            pump_2_duty=_get(tel, site.pump_2.machine_id, site.pump_2.duty_var),
            P_pump_1=_get(tel, site.pump_1.machine_id, site.pump_1.power_var),
            P_pump_2=_get(tel, site.pump_2.machine_id, site.pump_2.power_var),
            T_amb_hot=temp(site.t_amb_hot.machine, site.t_amb_hot.name),
            T_amb_cold=temp(site.t_amb_cold.machine, site.t_amb_cold.name),
            site=site,
        )


@dataclass(frozen=True)
class KalmanConfig:
    """Noise settings. Process noise is a *rate* (variance per second)."""

    q_temp_hot: float = 3e-3  # K^2/s per hot layer
    q_temp_cold: float = 1e-3  # K^2/s
    q_load: float = 2.0  # W^2/s, random walk of the unmodelled cold load d
    r_temp: float = DS18B20_SD**2  # K^2, tank layer sensors (DS18B20)
    r_t_supply: float = DS18B20_SD**2  # meter_out_1.T_supply as an extra view of the top layer
    use_t_supply: bool = True
    estimate_cold_load: bool = True
    P0_temp: float = 4.0
    P0_load: float = 100.0
    T_amb_fallback: float = 25.0  # only until a first T_amb arrives (reported in inputs_held)


@dataclass(frozen=True)
class RLSConfig:
    lam: float = 0.995  # forgetting factor, must be in [0.99, 0.999]
    window_s: float = 300.0  # averaging window of the energy-balance regressions
    P0_UA: float = 1.0
    P0_cop: float = 1.0
    max_trace: float = 1e3
    cop_clip: tuple[float, float] = (0.05, 5.0)
    # A1: COP is FIXED at COP_nominal on the rig (the cold tank is only cooled by the Peltier's
    # few W there). True = also estimate COP from the cold-tank balance (simulator only).
    estimate_cop: bool = False
    ua_clip: tuple[float, float] = (1e-3, 1e3)

    def __post_init__(self) -> None:
        if not 0.99 <= self.lam <= 0.999:
            raise ValueError(f"forgetting factor lam={self.lam} outside [0.99, 0.999]")


@dataclass(frozen=True)
class ThetaPrior:
    UA_hot: float
    UA_cold: float
    COP: float

    @classmethod
    def from_site(cls, site: SiteConfig) -> "ThetaPrior":
        return cls(site.tank_hot.UA_loss_prior, site.tank_cold.UA_loss_prior, site.chiller.COP_nominal)


def make_site(n_hot_layers: int = 3, **kw) -> SiteConfig:
    """SiteConfig with 3 (contract v3, default) or 4 (rig probes, optional) hot-tank layers."""
    if n_hot_layers not in HOT_LAYER_VARS:
        raise ValueError(f"n_hot_layers must be one of {sorted(HOT_LAYER_VARS)}")
    base = SiteConfig()
    return SiteConfig(**{
        "tank_hot": replace(base.tank_hot, node_vars=HOT_LAYER_VARS[n_hot_layers]),
        "heater": replace(base.heater, split=HEATER_SPLIT[n_hot_layers]),
        **kw,
    })


DEFAULT_SITE = SiteConfig()
