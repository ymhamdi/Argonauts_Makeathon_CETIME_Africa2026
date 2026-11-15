"""Contract mapping and physical configuration.

This is the ONLY file that knows contract variable names (machine id + variable
name as they appear in telemetry ``values``). Everything else works on the
internal vectors built by :class:`Measurement`.

Defaults follow the edge-AI task spec. They do NOT match
``contract/site.example.json`` on ``mayssam/trust-layer`` -- see README.md,
section "Contract discrepancies". Change the names here (or build a
``SiteConfig`` from code) once the contract is settled.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Mapping, Optional, Sequence

RHO_WATER = 1000.0  # kg/m3
CP_WATER = 4186.0  # J/(kg K)
LPM_TO_M3S = 1.0 / 60000.0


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
    UA_loss_prior: float  # W/K, whole tank (datasheet / physical guess)
    k_mix: float = 1.0  # W/K, conduction/mixing between neighbouring layers
    # "safety" bounds: heavy soft penalty in MPC. "use" bounds: lighter penalty.
    safety: Bounds = Bounds()
    use: Bounds = Bounds()

    @property
    def n_nodes(self) -> int:
        return len(self.node_vars)

    @property
    def capacity(self) -> float:
        """Total heat capacity C (J/K)."""
        return RHO_WATER * CP_WATER * self.volume_m3

    @property
    def node_capacity(self) -> float:
        return self.capacity / self.n_nodes

    @property
    def ua_fractions(self) -> tuple[float, ...]:
        """Share of UA_loss per layer (equal surface split)."""
        return tuple(1.0 / self.n_nodes for _ in range(self.n_nodes))


@dataclass(frozen=True)
class HeaterConfig:
    machine_id: str = "heater_1"
    power_var: str = "P_heater"
    P_max: float = 300.0  # W
    node: int = -1  # tank_hot_1 layer the element heats (-1 = bottom)


@dataclass(frozen=True)
class ChillerConfig:
    machine_id: str = "chiller_1"
    t_drive_var: str = "T_drive"
    q_cold_var: str = "Q_cold"
    COP_prior: float = 0.7  # Q_cold / Q_drive (absorption convention)
    T_drive_min: float = 45.0  # degC
    Q_cold_max: float = 40.0  # W
    drive_dT_nominal: float = 5.0  # K drop across the drive heat exchanger (flow target)
    T_drive_offset: float = 0.0  # T_drive ~= T_hot_top + offset (pipe loss, <= 0)
    el_per_w_cold: float = 0.0  # parasitic electric W per W of cold (0 = ideal absorption)


@dataclass(frozen=True)
class PumpConfig:
    machine_id: str
    power_var: Optional[str]
    flow_var: Optional[str]  # None = no flow sensor (pump_2): never fabricated
    flow_max_lpm: float = 2.0
    P_nominal: float = 6.0  # W at flow_max (used only to *estimate* pump cost)


@dataclass(frozen=True)
class SiteConfig:
    tank_hot: TankConfig = TankConfig(
        machine_id="tank_hot_1",
        node_vars=("T_top", "T_mid", "T_bot"),
        volume_m3=0.002,
        UA_loss_prior=1.0,
        k_mix=5.0,
        safety=Bounds(5.0, 58.0),  # rig hardware thermostat cuts at 60 degC
        use=Bounds(-math.inf, math.inf),
    )
    tank_cold: TankConfig = TankConfig(
        machine_id="tank_cold_1",
        node_vars=("T_cold",),
        volume_m3=0.001,
        UA_loss_prior=0.5,
        k_mix=0.0,
        safety=Bounds(5.0, 40.0),
        use=Bounds(-math.inf, 12.0),
    )
    heater: HeaterConfig = HeaterConfig()
    chiller: ChillerConfig = ChillerConfig()
    # pump_1: hot loop tank_hot_1 -> chiller_1 drive side -> back to tank bottom.
    pump_1: PumpConfig = PumpConfig("pump_1", power_var="P_pump", flow_var="flow_rate")
    # pump_2: ASSUMED cold-side distribution pump drawing cold from tank_cold_1.
    pump_2: PumpConfig = PumpConfig("pump_2", power_var="P_pump", flow_var=None)
    pump_2_on_threshold_w: float = 0.5  # P_pump above this = pump_2 running
    # Interlock + ambient sensors. Machine ids are placeholders (not in any contract file).
    cutoff: VarRef = VarRef("heater_1", "cutoff_tripped")
    t_amb_hot: VarRef = VarRef("node1", "T_amb")
    t_amb_cold: VarRef = VarRef("node2", "T_amb")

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
"""``{machine_id: {variable_name: value_or_None}}`` -- the ``values`` of the latest
telemetry envelope per machine. Missing machine / variable / ``None`` = missing."""


def _get(tel: Telemetry, machine: str, name: Optional[str]) -> float:
    if name is None:
        return math.nan
    v = tel.get(machine, {}).get(name)
    if v is None or isinstance(v, bool):
        return float(v) if isinstance(v, bool) else math.nan
    try:
        return float(v)
    except (TypeError, ValueError):
        return math.nan


@dataclass
class Measurement:
    """One time step of measurements in internal units. ``nan`` = missing."""

    T_hot: Sequence[float]  # degC, top -> bottom
    T_cold: Sequence[float]  # degC, top -> bottom
    T_drive: float = math.nan  # degC
    Q_cold: float = math.nan  # W
    P_heater: float = math.nan  # W
    flow_1_lpm: float = math.nan  # L/min
    P_pump_1: float = math.nan  # W
    P_pump_2: float = math.nan  # W
    T_amb_hot: float = math.nan  # degC
    T_amb_cold: float = math.nan  # degC
    cutoff_tripped: Optional[bool] = None  # None = unknown

    @classmethod
    def from_telemetry(cls, site: SiteConfig, tel: Telemetry) -> "Measurement":
        th, tc = site.tank_hot, site.tank_cold
        cut = tel.get(site.cutoff.machine, {}).get(site.cutoff.name)
        return cls(
            T_hot=[_get(tel, th.machine_id, v) for v in th.node_vars],
            T_cold=[_get(tel, tc.machine_id, v) for v in tc.node_vars],
            T_drive=_get(tel, site.chiller.machine_id, site.chiller.t_drive_var),
            Q_cold=_get(tel, site.chiller.machine_id, site.chiller.q_cold_var),
            P_heater=_get(tel, site.heater.machine_id, site.heater.power_var),
            flow_1_lpm=_get(tel, site.pump_1.machine_id, site.pump_1.flow_var),
            P_pump_1=_get(tel, site.pump_1.machine_id, site.pump_1.power_var),
            P_pump_2=_get(tel, site.pump_2.machine_id, site.pump_2.power_var),
            T_amb_hot=_get(tel, site.t_amb_hot.machine, site.t_amb_hot.name),
            T_amb_cold=_get(tel, site.t_amb_cold.machine, site.t_amb_cold.name),
            cutoff_tripped=None if cut is None else bool(cut),
        )


@dataclass(frozen=True)
class KalmanConfig:
    """Noise settings. Process noise is a *rate* (variance per second)."""

    # Hot tank: larger q because the bottom heater causes buoyancy mixing the linear RC
    # model does not capture (tuned on sim.SyntheticRig; re-tune on rig data).
    q_temp_hot: float = 3e-3  # K^2/s per layer
    q_temp_cold: float = 1e-4  # K^2/s per layer
    q_load: float = 0.5  # W^2/s random walk of the unmodelled cold load d
    r_temp: float = 0.1**2  # K^2, layer sensors
    r_t_drive: float = 0.3**2  # K^2, T_drive as an extra measurement of the hot top layer
    use_t_drive: bool = True
    estimate_cold_load: bool = True  # augment state with d (pump_2 branch, unmeasured)
    P0_temp: float = 4.0
    P0_load: float = 25.0
    T_amb_fallback: float = 25.0  # used only until a first T_amb arrives (flagged)


@dataclass(frozen=True)
class RLSConfig:
    lam: float = 0.995  # forgetting factor, must be in [0.99, 0.999]
    window_s: float = 60.0  # averaging window for the energy-balance regressions
    P0_UA: float = 1.0  # prior variance of UA (W/K)^2
    P0_inv_cop: float = 1.0  # prior variance of 1/COP
    max_trace: float = 1e3  # covariance cap (windup guard when not excited)
    cop_clip: tuple[float, float] = (0.05, 5.0)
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
        return cls(site.tank_hot.UA_loss_prior, site.tank_cold.UA_loss_prior, site.chiller.COP_prior)


DEFAULT_SITE = SiteConfig()
