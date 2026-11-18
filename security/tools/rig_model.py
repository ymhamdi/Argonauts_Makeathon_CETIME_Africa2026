"""Physical model of the Makeathon rig, for the dev-mode simulator (sim_nodes.py).

Energy-balanced: every watt the heater puts in is stored in the hot tank, lost to the
room through UA_loss, or sent down pipe_12 (what meter_out_1 measures), at every 1 s
step. Parameters come from site.json v4 (P_nominal, volume_m3, UA_loss, flow_max, T_max,
T_clamp, T_drive_min, T_min, c_p, rho); the few the contract does not describe are below.

    site1  heater -> hot tank (4 layers, bottom -> top: T_bot, T_lower, T_upper, T_top;
           return water enters at the bottom, the heater plume rises to the top, the pipe
           draws from the top) -> pump_1 -> meter_out_1
    pipe   supply leg -> site2 -> return leg, each losing UA_LEG * (T - T_amb) (about 5 %
           of the heat sent in total: site.json expected_loss_pct)
    site2  meter_in_2 -> drive heat exchanger (stands in for the absorption chiller's
           generator: the heat it takes from the water is Q_drive, rejected to the room
           through UA_DRIVE) -> return leg
           Peltier: cold side on the cold tank (1 tank, well mixed), hot side on its own
           heatsink + fan, NOT on the drive water. Its real cooling is
           P_peltier * eta(lift) - K_BACK * lift: a few watts, unrelated to the emulated
           Q_cold = COP_nominal * Q_drive the ESP32 signs.

STM32 (per node, docs/uart.md section 5.2): boot_safe (duty_boot_safe of each actuator)
until the first setpoint, remote while setpoints keep coming, local_fallback (the local
thermostat schedule FALLBACK / FALLBACK_BANDS) after setpoint_timeout_s without one. Interlocks win in every mode:
heater 0 from T_clamp (59 degC, released 2 K lower) and while the KSD301 is open, Peltier
0 while T_drive < T_drive_min (released at +1 K) or at T_min. T_drive is the pipe inlet
sensor meter_in_2.T_supply (site.json shared_sensor). The KSD301 itself opens at the
heater's T_max (60 degC) and closes at 50 degC (no software). The MPC keeps the top
below control.T_max_mpc (55 degC), so neither limit is reached in normal operation.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Any, Mapping

# not in site.json: properties of the rig the contract does not need
UA_LEG = 0.19          # W/K, each insulated leg of pipe_12 (supply, return)
UA_DRIVE = 6.5         # W/K, node 2 drive heat exchanger to the room
K_MIX = 2.0            # W/K, conduction/buoyant mixing between two adjacent hot-tank layers
HEATER_TO_TOP = 0.7    # share of the heater power reaching the top layer (rest: the upper layer)
N_LAYERS = 4           # hot tank layers, bottom -> top (site.json v4: T_bot, T_lower, T_upper, T_top)
PELT_ETA0, PELT_ETA_SLOPE = 0.7, 0.02   # Peltier COP at zero lift, per K of lift
K_BACK = 0.2           # W/K, heat leaking back through the Peltier
KSD301_CLOSE = 50.0    # degC, the thermostat closes again (it opens at the heater's T_max)
CLAMP_RELEASE_K = 2.0  # STM32: heater released CLAMP_RELEASE_K below T_clamp
DRIVE_RELEASE_K = 1.0  # STM32: Peltier released at T_drive_min + DRIVE_RELEASE_K
AMB_AMPL, AMB_PERIOD = 0.6, 7200.0      # T_amb drifts +-0.6 K over 2 h
AMBIENT_BASE = {"site1": 24.0, "site2": 23.0, "site3": 23.5}
AMBIENT_PHASE = {"site1": 0.0, "site2": 1800.0, "site3": 3600.0}

# the STM32's local schedule in local_fallback (docs/uart.md section 5.2, as the firmware's
# control.c): a thermostat on the sensors the interlocks already read. Heater 1.0 at
# T_top <= 50 degC, 0 from 53 (inside the MPC's 55, and the pipe inlet stays above the
# Peltier's 45 degC gate); Peltier 0.5 from T_cold >= 12 degC, 0 at 10; pumps 0.6 = 1.2 L/min,
# inside the YF-S201 range: fallback periods stay metered. Chosen over the fixed duties
# (heater 0.6, Peltier 0.25) by docs/runs/2026-11-18/fallback-study.md: the fixed heater ran the
# tank at 57-59 degC on the 59 degC clamp, or let it fall under the Peltier gate, as soon as the
# rig's heat losses differ from the model.
FALLBACK = {"heater": 1.0, "pump": 0.6, "chiller": 0.5}        # the duty while the band is on
FALLBACK_BANDS = {"heater": (50.0, 53.0),                       # on at T_top <= 50, off from 53
                  "chiller": (10.0, 12.0)}                      # off at T_cold <= 10, on from 12
# the plan the demo planner (scripts/demo_planner.py) and --setpoints builtin send:
# hot tank near 54 degC, about 200 W down pipe_12, cold tank near 12 degC
DEMO_PLAN = {"heater_1": 0.72, "pump_1": 0.6, "chiller_1": 0.2, "pump_2": 0.6}
TWIN_PUMP_DUTY = DEMO_PLAN["pump_1"]   # the twin has no pumps: its model assumes this duty


def ambient(site: str, t: float) -> float:
    return AMBIENT_BASE[site] + AMB_AMPL * math.sin(2 * math.pi * (t + AMBIENT_PHASE[site]) / AMB_PERIOD)


def _p(index: Mapping[str, Any], machine: str, name: str) -> float:
    return float(index[machine]["params"][name])


@dataclass(frozen=True)
class RigParams:
    P_heater: float = 300.0      # W
    T_cutoff: float = 60.0       # degC, KSD301 (heater T_max)
    T_clamp: float = 59.0        # degC, STM32 software clamp (heater T_clamp)
    C_hot: float = 2 * 4186.0    # J/K
    UA_hot: float = 0.5          # W/K
    flow_max_1: float = 2.0      # L/min
    flow_max_2: float = 2.0
    P_pump: float = 6.0          # W
    P_peltier: float = 60.0      # W
    T_drive_min: float = 45.0
    C_cold: float = 1 * 4186.0
    UA_cold: float = 0.3
    T_min_cold: float = 5.0
    c_p: float = 4186.0          # J/(kg*K)
    rho: float = 1.0             # kg/L
    UA_leg: float = UA_LEG
    UA_drive: float = UA_DRIVE

    @classmethod
    def from_index(cls, index: Mapping[str, Any], heater="heater_1", tank_hot="tank_hot_1", pump_1="pump_1",
                   chiller="chiller_1", tank_cold="tank_cold_1", pump_2="pump_2", meter="meter_out_1") -> "RigParams":
        """The rig's parameters from site.json (machine_index). The twin passes its own
        machine ids; it has no pumps, so it keeps the real ones' values."""
        p = lambda m, n: _p(index, m, n)  # noqa: E731
        rho, c_p = p(meter, "rho"), p(meter, "c_p")
        return cls(P_heater=p(heater, "P_nominal"), T_cutoff=p(heater, "T_max"), T_clamp=p(heater, "T_clamp"),
                   C_hot=p(tank_hot, "volume_m3") * 1000 * rho * c_p, UA_hot=p(tank_hot, "UA_loss"),
                   flow_max_1=p(pump_1, "flow_max"), flow_max_2=p(pump_2, "flow_max"), P_pump=p(pump_1, "P_nominal"),
                   P_peltier=p(chiller, "P_nominal"), T_drive_min=p(chiller, "T_drive_min"),
                   C_cold=p(tank_cold, "volume_m3") * 1000 * rho * c_p, UA_cold=p(tank_cold, "UA_loss"),
                   T_min_cold=p(tank_cold, "T_min"), c_p=c_p, rho=rho)

    def with_model_error(self) -> "RigParams":
        """The twin's model: its parameter estimates are a little off (RLS not converged)."""
        return replace(self, UA_hot=self.UA_hot * 1.1, UA_drive=self.UA_drive * 0.97, UA_cold=self.UA_cold * 1.1)


class Rig:
    """State: hot tank layers (bottom, lower, upper, top), cold tank, KSD301 contact."""

    def __init__(self, params: RigParams, T_hot=(51.4, 51.8, 52.4, 53.8), T_cold=12.0):
        assert len(T_hot) == N_LAYERS
        self.p = params
        self.T = list(T_hot)
        self.T_cold = T_cold
        self.ksd301_open = False
        self.last: dict[str, float] = {}

    def loop(self, flow: float, T_top: float, Ta1: float, Ta2: float) -> dict[str, float]:
        """pipe_12 + node 2 drive exchanger, quasi-static (the water in the pipe has
        little heat capacity next to the tank): temperatures at both meters."""
        p = self.p
        G = flow / 60 * p.rho * p.c_p                     # W/K
        if G <= 0:
            return {"G": 0.0, "T_s1": T_top, "T_s2": Ta2, "T_r2": Ta2, "T_r1": Ta1, "Q_drive": 0.0}
        a = math.exp(-p.UA_leg / G)
        T_s2 = Ta1 + (T_top - Ta1) * a                    # supply leg
        Q_drive = p.UA_drive * (T_s2 - Ta2) / (1 + p.UA_drive / (2 * G))   # exchanger at its mean temperature
        T_r2 = T_s2 - Q_drive / G
        T_r1 = Ta1 + (T_r2 - Ta1) * a                     # return leg
        return {"G": G, "T_s1": T_top, "T_s2": T_s2, "T_r2": T_r2, "T_r1": T_r1, "Q_drive": Q_drive}

    def step(self, t: float, dt: float, duty: Mapping[str, float],
             site_hot: str = "site1", site_cold: str = "site2") -> dict[str, float]:
        """Advance dt seconds with the APPLIED duties {heater, pump_1, chiller, pump_2}.
        Returns the true physical values over the step (energy terms in W)."""
        p = self.p
        Ta1, Ta2 = ambient(site_hot, t), ambient(site_cold, t)
        T = self.T                                    # bottom -> top
        Tt = T[-1]
        if Tt >= p.T_cutoff:
            self.ksd301_open = True
        elif Tt <= KSD301_CLOSE:
            self.ksd301_open = False
        P_heat = 0.0 if self.ksd301_open else p.P_heater * duty["heater"]
        flow = p.flow_max_1 * duty["pump_1"]
        lp = self.loop(flow, Tt, Ta1, Ta2)
        G = lp["G"]
        n = len(T)
        ua, C = p.UA_hot / n, p.C_hot / n
        heat_in = [0.0] * n
        heat_in[-1], heat_in[-2] = HEATER_TO_TOP * P_heat, (1 - HEATER_TO_TOP) * P_heat
        dT = []
        for i in range(n):
            below = lp["T_r1"] if i == 0 else T[i - 1]      # the flow rises: return water enters at the bottom
            q = G * (below - T[i]) - ua * (T[i] - Ta1) + heat_in[i]
            if i > 0:
                q += K_MIX * (T[i - 1] - T[i])
            if i < n - 1:
                q += K_MIX * (T[i + 1] - T[i])
            dT.append(q / C)
        loss = sum(ua * (x - Ta1) for x in T)
        stored = sum(dT) * C
        self.T = [x + d * dt for x, d in zip(T, dT)]

        P_pelt = p.P_peltier * duty["chiller"]
        lift = Ta2 - self.T_cold
        Q_pelt = max(0.0, PELT_ETA0 - PELT_ETA_SLOPE * lift) * P_pelt - K_BACK * lift
        leak = p.UA_cold * (Ta2 - self.T_cold)
        self.T_cold += (leak - Q_pelt) / p.C_cold * dt
        self.last = {
            "T_amb1": Ta1, "T_amb2": Ta2, "P_heater": P_heat, "flow": flow, "P_peltier": P_pelt,
            "Q_sent": G * (lp["T_s1"] - lp["T_r1"]), "Q_recv": G * (lp["T_s2"] - lp["T_r2"]),
            "tank_loss": loss, "tank_stored": stored, "Q_pelt_cooling": Q_pelt, "cold_leak": leak,
            "T_drive": lp["T_s2"] if G > 0 else Ta2,   # = meter_in_2.T_supply (site.json shared_sensor)
            **lp,
        }
        return self.last

    def settle(self, t_end: float, duty: Mapping[str, float], hours: float = 6.0, dt: float = 10.0) -> None:
        """Run the rig for `hours` before t_end at fixed duties: the state it would be in
        had it been running (the simulator starts warm, not from a cold rig)."""
        self.T_cold = ambient("site2", t_end) - 10.0
        t = t_end - hours * 3600
        while t < t_end:
            self.step(t, dt, duty)
            t += dt


class Stm32:
    """Control mode + actuator duties of one node's STM32 (docs/uart.md section 5.2)."""

    def __init__(self, actuators: Mapping[str, Mapping[str, Any]], timeout_s: float = 60.0):
        """actuators: machine -> {"type": heater|pump|chiller, "boot": duty_boot_safe}"""
        self.actuators = dict(actuators)
        self.timeout_s = timeout_s
        self.mode = "boot_safe"
        self.setpoints: dict[str, float] = {}
        self.last_valid: float | None = None
        self.ttl_s = timeout_s
        # engaged at power-on until a valid reading releases them (firmware control.c ctl_init:
        # the heater needs T_top <= T_clamp - CLAMP_RELEASE_K, the Peltier T_drive >= 46 and T_cold >= 6)
        self.heater_inhibit = True
        self.chiller_inhibit = True
        self.band_on = {"heater": True, "chiller": True}    # local_fallback thermostat bands (control.c fb_on)

    def setpoint(self, machine: str, value: Any, t: float, ttl_s: float | None = None) -> tuple[int, float | None]:
        """A setpoint frame: returns the ack (status, applied): 0 applied, 1 clipped,
        3 unknown machine/var. The timer restarts on every valid setpoint."""
        if machine not in self.actuators or isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not math.isfinite(value):
            return 3, None
        v = min(1.0, max(0.0, float(value)))
        self.setpoints[machine] = v
        self.last_valid = t
        # the frame's ttl_s may shorten the timeout, never lengthen it (as the firmware's control.c)
        self.ttl_s = min(float(ttl_s), self.timeout_s) if ttl_s else self.timeout_s
        self.mode = "remote"
        return (0 if v == value else 1), v

    def update(self, t: float) -> str:
        if self.mode == "remote" and self.last_valid is not None and t - self.last_valid >= self.ttl_s:
            self.mode = "local_fallback"
        return self.mode

    def commanded(self, machine: str) -> float:
        a = self.actuators[machine]
        if self.mode == "local_fallback":
            return FALLBACK[a["type"]]
        if self.mode == "remote" and machine in self.setpoints:
            return self.setpoints[machine]
        return float(a["boot"])

    def applied(self, machine: str, T_top: float | None = None, T_clamp: float = 59.0, ksd301_open: bool = False,
                T_drive: float | None = None, T_drive_min: float = 45.0, T_cold: float | None = None,
                T_min: float = 5.0) -> float:
        """The duty after the interlocks (they win in every mode). Heater: 0 from T_clamp
        (heater param, below the KSD301 cutoff T_max), released CLAMP_RELEASE_K lower, and
        while the KSD301 is open. Peltier: 0 while T_drive < T_drive_min (T_drive =
        meter_in_2.T_supply) or at T_min, released at T_drive_min + DRIVE_RELEASE_K.
        A missing (None / non-finite) reading of a sensor an interlock needs engages it, as the
        firmware does (control.c update_interlock): heater without T_top, Peltier without T_drive
        or T_cold. The interlock stays engaged until a valid reading releases it."""
        ok = lambda v: v is not None and math.isfinite(v)  # noqa: E731
        d = self.commanded(machine)
        kind = self.actuators[machine]["type"]
        # the local_fallback thermostat band (hysteresis), updated whatever the mode like the
        # firmware; a missing reading keeps it (the interlock below holds 0 anyway)
        if kind == "heater" and T_top is not None and math.isfinite(T_top):
            lo, hi = FALLBACK_BANDS["heater"]
            self.band_on["heater"] = True if T_top <= lo else False if T_top >= hi else self.band_on["heater"]
        if kind == "chiller" and T_cold is not None and math.isfinite(T_cold):
            lo, hi = FALLBACK_BANDS["chiller"]
            self.band_on["chiller"] = True if T_cold >= hi else False if T_cold <= lo else self.band_on["chiller"]
        if self.mode == "local_fallback" and kind in self.band_on and not self.band_on[kind]:
            d = 0.0
        if kind == "heater":
            if not ok(T_top) or T_top >= T_clamp:
                self.heater_inhibit = True
            elif T_top <= T_clamp - CLAMP_RELEASE_K:
                self.heater_inhibit = False
            if self.heater_inhibit or ksd301_open:
                return 0.0
        if kind == "chiller":
            if not ok(T_drive) or not ok(T_cold) or T_drive < T_drive_min or T_cold <= T_min:
                self.chiller_inhibit = True
            elif T_drive >= T_drive_min + DRIVE_RELEASE_K and T_cold >= T_min + 1:
                self.chiller_inhibit = False
            if self.chiller_inhibit:
                return 0.0
        return d
