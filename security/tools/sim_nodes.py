#!/usr/bin/env python3
"""Dev mode: the 3 Makeathon nodes, simulated, so everything works without hardware.

    ARGONAUTS_DEV=1 python security/tools/sim_nodes.py                 # every 5 s, forever
    ARGONAUTS_DEV=1 python security/tools/sim_nodes.py --overclaim 30  # site1 over-claims its pipe meter
    ARGONAUTS_DEV=1 python security/tools/sim_nodes.py --twin-offset 4 # twin drifts: divergence alert
    ARGONAUTS_DEV=1 python security/tools/sim_nodes.py --setpoints nats  # setpoints from the keeper
    ARGONAUTS_DEV=1 python security/tools/sim_nodes.py --nodes site3 --control ctl.json  # runtime control

One physical rig (rig_model.py: energy-balanced, parameters from site.json) drives all
nodes, so the pipe meters agree (about 5 % pipe loss), the heater's watts add up to
what the hot tank stores, loses and sends, and the twin follows the real values within
its thresholds. Each node has a simulated STM32 with the real control modes:
boot_safe until the first setpoint, remote while setpoints arrive, local_fallback (fixed
schedule) after 60 s without one. Setpoints come from:

  --setpoints builtin  (default) the demo plan, applied inside the simulator every 10 s
                       as if the keeper sent it: no other process needed
  --setpoints nats     each board subscribes to argonauts/<site>/<machine>/setpoint over
                       its own MQTT login, like the ESP32: the setpoint keeper
                       (python -m argogw.keeper) must run, fed by a planner

Like the firmware, each packet is a 5 s window of 1 Hz STM32 samples aggregated per
variable (`agg` in site.json: mean / last / any), then the ESP32's own estimates
(chiller Q_drive, COP_used, Q_cold from the pipe meter on its port). Real nodes put
their STM32's control mode in every heartbeat. Each node is a separate MQTT/TLS client
with its OWN credentials and key, exactly like the boards:

  site1  esp32-01  heater_1, tank_hot_1, pump_1, meter_out_1, ambient_1, teg_1  source "measured"
  site2  esp32-02  chiller_1, tank_cold_1, pump_2, meter_in_2, ambient_2  source "measured"
  site3  esp32-03  twin_* + meter_in_3, ambient_3 (ESP32-S3 twin)         source "simulated"

--control FILE (used by scripts/demo.py) is re-read every tick:
    {"overclaim": 30, "twin_offset": 4, "cut": ["site2"], "stop": ["site1", "site2", "site3"]}
"cut" takes that node off the network (MQTT disconnected, nothing signed) while its
STM32 and the rig keep running: after 60 s without setpoints it is in local_fallback.
"stop" shuts the simulator down cleanly once every simulated site is in it (seq
counters saved exactly, so a restart continues at +1).

Dev keys stand in for hardware here: site1/site2 sign "measured" as the boards will.
Never run this with real deployment keys (it refuses unless ARGONAUTS_DEV=1).
"""
from __future__ import annotations

import argparse
import json
import math
import random
import ssl
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

SEC = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(SEC), str(Path(__file__).resolve().parent)]
from argosec.envelope import make_body, sign_envelope  # noqa: E402
from argosec.envfile import load_env, repo_path  # noqa: E402
from argosec.keys import DEFAULT_KEYS_DIR, load_signing_key  # noqa: E402
from argosec.siteconfig import (CONTRACT_DIR, device_machines, iter_machines, load_site,  # noqa: E402
                                 machine_index)
from argosec.window import aggregate, window_estimates  # noqa: E402
from fake_device import SeqStore  # noqa: E402
from rig_model import (DEMO_PLAN, FALLBACK, TWIN_PUMP_DUTY, Rig, RigParams, Stm32, ambient)  # noqa: E402

WINDOW_S = 5              # ESP32: one signed packet per machine per 5 s window
MAX_CATCH_UP_S = 6 * 3600  # after a longer pause (laptop asleep) the rig skips ahead
REAL = dict(heater="heater_1", tank_hot="tank_hot_1", pump_1="pump_1", chiller="chiller_1",
            tank_cold="tank_cold_1", pump_2="pump_2", meter="meter_out_1")
TWIN = dict(REAL, heater="twin_heater_1", tank_hot="twin_tank_hot_1", chiller="twin_chiller_1",
            tank_cold="twin_tank_cold_1", meter="meter_in_3")
_INDEX: dict | None = None


def example_index() -> dict:
    """machine_index of contract/site.example.json (what the simulator follows by default)."""
    global _INDEX
    if _INDEX is None:
        _INDEX = machine_index(load_site(CONTRACT_DIR / "site.example.json"))
    return _INDEX


def _truthy(v: str | None) -> bool:
    return (v or "").strip().lower() in {"1", "true", "yes", "on"}


def _r(v: Any) -> Any:
    return v if v is None or isinstance(v, bool) else round(v, 3)


class PlantSim:
    """The rig + its twin model + one simulated STM32 per board, at 1 Hz.

    `window(t)` advances the physics to t (whole seconds) and returns what every machine
    signs for the 5 s window ending at t. Thread-safe: setpoints arrive from the MQTT
    threads. `plan` (machine -> duty) = built-in keep-alive every `keepalive_s` (real
    machines and, mirrored like the keeper does, their twins); None = setpoints only
    through `setpoint()`. `energy` holds the TRUE integrals in J (tests)."""

    def __init__(self, index: dict | None = None, rng: random.Random | None = None, t0: float | None = None, *,
                 plan: dict[str, float] | None = None, overclaim_pct: float = 0.0, twin_offset: float = 0.0,
                 warm: bool = True, keepalive_s: float = 10.0, timeout_s: float = 60.0):
        self.index = index or example_index()
        self.rng = rng or random.Random(0)
        self.t = int(time.time() if t0 is None else t0)
        self.plan = dict(plan) if plan else None
        self.overclaim_pct, self.twin_offset = overclaim_pct, twin_offset
        self.keepalive_s = keepalive_s          # site.json control (10 s / 60 s)
        self.rig = Rig(RigParams.from_index(self.index, **REAL))
        self.twin = Rig(RigParams.from_index(self.index, **TWIN).with_model_error())
        acts: dict[str, dict] = {}
        self.board_of: dict[str, str] = {}
        for m, info in self.index.items():
            if "duty" in info["variables"]:
                self.board_of[m] = info["device"]
                acts.setdefault(info["device"], {})[m] = {"type": info["type"],
                                                          "boot": info["params"].get("duty_boot_safe", 0.0)}
        self.stm = {dev: Stm32(a, timeout_s) for dev, a in acts.items()}
        self.twins_of: dict[str, list[str]] = {}
        for m, info in self.index.items():
            if info.get("twin_of"):
                self.twins_of.setdefault(info["twin_of"], []).append(m)
        if warm:   # as if the rig had been running on the plan for hours
            p = self.plan or DEMO_PLAN
            duty = {"heater": p["heater_1"], "pump_1": p["pump_1"], "chiller": p["chiller_1"], "pump_2": p["pump_2"]}
            self.rig.settle(self.t, duty)
            self.twin.settle(self.t, {**duty, "pump_1": TWIN_PUMP_DUTY, "pump_2": TWIN_PUMP_DUTY})
        self.samples: deque = deque(maxlen=WINDOW_S)
        self.lock = threading.RLock()
        self.energy: dict[str, float] = {}
        self.duty: dict[str, float] = {}
        self.max_T_hot = max(self.rig.T)
        self._last_plan: float | None = None
        # the duties the real boards APPLY, as the twin's inputs when no plan reaches it
        # (local_fallback: each board runs its own thermostat, the keeper mirrors nothing).
        # "internal": this process simulates the boards too (their rig's duties); "network": the
        # boards are elsewhere (demo.py sim --real ...), their signed duties arrive over MQTT.
        self.twin_input = "internal"
        self.real_duty: dict[str, tuple[float, float]] = {}   # twin machine -> (duty, t)

    # ------------------------------------------------------------------ setpoints
    def setpoint(self, machine: str, value: Any, t: float, ttl_s: float | None = None) -> tuple[int, float | None]:
        """One setpoint frame to the STM32 of the machine's board: (ack status, applied)."""
        with self.lock:
            dev = self.board_of.get(machine)
            return self.stm[dev].setpoint(machine, value, t, ttl_s) if dev else (3, None)

    def observe_real_duty(self, machine: str, duty: Any, t: float) -> None:
        """A real actuator's applied duty (from its signed telemetry): the input its twins use
        while they get no setpoint (local_fallback)."""
        if isinstance(duty, (int, float)) and not isinstance(duty, bool) and math.isfinite(duty):
            with self.lock:
                for tw in self.twins_of.get(machine, ()):
                    self.real_duty[tw] = (float(duty), float(t))

    def modes(self) -> dict[str, str]:
        """board -> STM32 control mode."""
        return {dev: s.mode for dev, s in self.stm.items()}

    def _feed_plan(self, t: float) -> None:
        if self.plan and (self._last_plan is None or t - self._last_plan >= self.keepalive_s):
            self._last_plan = t
            for m, v in self.plan.items():
                for target in (m, *self.twins_of.get(m, ())):
                    self.setpoint(target, v, t)

    # ------------------------------------------------------------------ physics
    def _dev(self, role: dict, key: str) -> str:
        return self.index[role[key]]["device"]

    def _duties(self, rig: Rig, role: dict, twin: bool) -> dict[str, float]:
        p = rig.p
        hot, cold = self.stm[self._dev(role, "heater")], self.stm[self._dev(role, "chiller")]
        d = {"heater": hot.applied(role["heater"], T_top=rig.T[-1], T_clamp=p.T_clamp, ksd301_open=rig.ksd301_open),
             "chiller": cold.applied(role["chiller"], T_drive=rig.last.get("T_drive"), T_drive_min=p.T_drive_min,
                                     T_cold=rig.T_cold, T_min=p.T_min_cold)}
        if twin and hot.mode == "local_fallback":
            # no plan reaches the twin: like the boards' own thermostats, it would switch at other
            # moments on its own predicted temperatures (false divergences); it takes the duty the
            # board actually applies instead, from its signed telemetry, when it is fresh (15 s)
            for k in ("heater", "chiller"):
                seen = self.real_duty.get(role[k])
                if seen and self.t - seen[1] <= 15:
                    d[k] = seen[0]
        if twin:   # no pumps on the twin: its model assumes the duty for the mode it predicts
            pump = {"remote": TWIN_PUMP_DUTY, "local_fallback": FALLBACK["pump"]}.get(
                hot.mode, float(self.index["pump_1"]["params"]["duty_boot_safe"]))
            d["pump_1"] = d["pump_2"] = pump
        else:
            d["pump_1"] = self.stm[self._dev(role, "pump_1")].applied(role["pump_1"])
            d["pump_2"] = self.stm[self._dev(role, "pump_2")].applied(role["pump_2"])
        return d

    def _step(self, t: int) -> None:
        self._feed_plan(t)
        for s in self.stm.values():
            s.update(t)
        d = self._duties(self.rig, REAL, twin=False)
        if self.twin_input == "internal":          # the boards are simulated here: their duties directly
            self.observe_real_duty(REAL["heater"], d["heater"], t)
            self.observe_real_duty(REAL["chiller"], d["chiller"], t)
        td = self._duties(self.twin, TWIN, twin=True)
        ph = self.rig.step(t, 1.0, d)
        tw = self.twin.step(t, 1.0, td)
        e = self.energy
        for k in ("P_heater", "tank_stored", "tank_loss", "Q_sent", "Q_recv", "Q_drive", "P_peltier",
                  "Q_pelt_cooling", "cold_leak"):
            e[k] = e.get(k, 0.0) + ph[k]
        self.max_T_hot = max(self.max_T_hot, *self.rig.T)
        self.duty = {REAL["heater"]: d["heater"], REAL["pump_1"]: d["pump_1"], REAL["chiller"]: d["chiller"],
                     REAL["pump_2"]: d["pump_2"], TWIN["heater"]: td["heater"], TWIN["chiller"]: td["chiller"]}
        self.samples.append(self._frame(t, ph, tw, d, td))

    def _power(self, machine: str, true_w: float, sd: float) -> float:
        """A power variable as the STM32 sends it: its estimate P_nominal * duty (exact) when
        site.json says `estimated` (the default for P_peltier), a noisy sensor reading
        (INA226) when an instance switches it to `measured`."""
        if self.index[machine]["var_specs"]["P_peltier"]["kind"] == "estimated":
            return true_w
        return max(0.0, true_w + self.rng.gauss(0, sd))

    def _frame(self, t: int, ph: dict, tw: dict, d: dict, td: dict) -> dict[str, dict[str, Any]]:
        """One STM32 frame per board at t: what the sensors read (site.json v4). Not there:
        pump_1.flow_rate (shared_sensor = meter_out_1.flow, the one flowmeter of the pipe
        outlet), chiller_1.T_drive (shared_sensor = meter_in_2.T_supply, the pipe inlet
        probe), pump_2.flow_rate (no flowmeter), and nothing the ESP32 computes. P_pump is
        the STM32's estimate P_nominal * duty; P_peltier too unless switched to measured.
        pump_1.vib_rms (ADXL345) and teg_1.V_teg are optional, logged only: stand-in laws."""
        g = self.rng.gauss
        T = lambda v, sd=0.03: v + g(0.0, sd)  # noqa: E731 - DS18B20-class noise
        rig, twn = self.rig, self.twin
        Pp = rig.p.P_pump
        over = 1 + self.overclaim_pct / 100.0
        off = self.twin_offset
        Tb, Tl, Tu, Tt = rig.T
        wb, wl, wu, wt = twn.T
        return {
            "heater_1": {"P_heater": max(0.0, ph["P_heater"] + g(0, 1.0)), "duty": d["heater"],
                         "cutoff_tripped": rig.ksd301_open},
            "tank_hot_1": {"T_top": T(Tt), "T_upper": T(Tu), "T_lower": T(Tl), "T_bot": T(Tb)},
            "pump_1": {"P_pump": Pp * d["pump_1"], "duty": d["pump_1"],
                       "vib_rms": max(0.0, 0.15 + 2.0 * d["pump_1"] + g(0, 0.05))},
            "meter_out_1": {"flow": (ph["flow"] + g(0, 0.01)) * over, "T_supply": T(ph["T_s1"]),
                            "T_return": T(ph["T_r1"])},
            "ambient_1": {"T_amb": T(ph["T_amb1"])},
            "teg_1": {"V_teg": max(0.0, 0.025 * (Tt - ph["T_amb1"]) + g(0, 0.005))},
            "chiller_1": {"P_peltier": self._power("chiller_1", ph["P_peltier"], 0.3), "duty": d["chiller"]},
            "tank_cold_1": {"T_cold": T(rig.T_cold)},
            "pump_2": {"P_pump": Pp * d["pump_2"], "duty": d["pump_2"]},
            "meter_in_2": {"flow": ph["flow"] + g(0, 0.01), "T_supply": T(ph["T_s2"]), "T_return": T(ph["T_r2"])},
            "ambient_2": {"T_amb": T(ph["T_amb2"])},
            # digital twin: the model's prediction (its own parameters, little noise)
            "twin_heater_1": {"P_heater": tw["P_heater"] + g(0, 0.2), "duty": td["heater"],
                              "cutoff_tripped": twn.ksd301_open},
            "twin_tank_hot_1": {"T_top": T(wt + off, 0.01), "T_upper": T(wu + off, 0.01),
                                "T_lower": T(wl, 0.01), "T_bot": T(wb, 0.01)},
            "twin_chiller_1": {"P_peltier": self._power("twin_chiller_1", tw["P_peltier"], 0.1),
                               "duty": td["chiller"]},
            "twin_tank_cold_1": {"T_cold": T(twn.T_cold, 0.01)},
            "meter_in_3": {"flow": tw["flow"] + g(0, 0.005), "T_supply": T(tw["T_s2"], 0.01),
                           "T_return": T(tw["T_r2"], 0.01)},
            "ambient_3": {"T_amb": T(ambient("site3", t))},
        }

    def advance(self, t: float) -> None:
        with self.lock:
            t = int(t)
            if t - self.t > MAX_CATCH_UP_S:
                self.t = t - MAX_CATCH_UP_S
            while self.t < t:
                self.t += 1
                self._step(self.t)

    def window(self, t: float) -> dict[str, dict[str, Any]]:
        """Values every machine signs for the 5 s window ending at t: the 1 Hz samples
        aggregated per variable (`agg`), rounded like the firmware's printf, then the
        `agg: formula` estimates computed from those signed values (so anyone can
        recompute Q_drive from meter_in_2's packet). The variables of each machine's
        type, in the type's order."""
        with self.lock:
            self.advance(t if self.samples else max(t, self.t + 1))
            samples = list(self.samples)
            out = {m: {k: _r(v) for k, v in aggregate([s[m] for s in samples], self.index[m]["var_specs"]).items()}
                   for m in samples[-1]}
            for m in out:
                out[m].update({k: _r(v) for k, v in window_estimates(m, self.index, out).items()})
            return out


class Node:
    """One simulated board: its own key, seq counter (persisted) and MQTT/TLS login."""

    def __init__(self, kid: str, machines: list[str], site_of: dict, source_of: dict, env: dict, args,
                 plant: PlantSim | None = None):
        import paho.mqtt.client as mqtt

        self.kid, self.machines = kid, machines
        self.site = site_of[machines[0]]
        self.real = source_of[machines[0]] != "simulated"   # the twin has no STM32: no mode
        self.site_of, self.source_of = site_of, source_of
        self.plant = plant
        self.subscribe = getattr(args, "setpoints", "builtin") == "nats" and plant is not None
        self.actuators = [m for m in machines if plant is not None and m in plant.board_of]
        # the twin board, when the real boards are elsewhere: the verified telemetry of the real
        # actuators it mirrors (their applied duty: the twin's input in local_fallback)
        self.watch = ([(site_of[plant.index[m]["twin_of"]], plant.index[m]["twin_of"]) for m in self.actuators
                       if plant.index[m].get("twin_of")]
                      if plant is not None and not self.real and plant.twin_input == "network" else [])
        self.sk = load_signing_key(kid, args.keys_dir)
        self.seq = SeqStore(Path(args.keys_dir) / f"{kid}.seq")
        self.cut = False
        self.setpoints_rx = 0
        password = env.get("NATS_PASS_" + kid.upper().replace("-", "_"))
        if not password:
            raise SystemExit(f"no MQTT password for {kid} in infra/.env (run infra/gen_auth.py)")
        self.cli = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"{kid}-sim",
                               protocol=mqtt.MQTTv311, clean_session=True)
        self.cli.username_pw_set(kid, password)
        self.cli.tls_set(ca_certs=str(repo_path(args.ca)), tls_version=ssl.PROTOCOL_TLS_CLIENT)
        self.connected = threading.Event()
        self.refused: str | None = None

        def on_connect(cli, ud, flags, rc, props=None):
            if rc == 0:
                if self.subscribe:     # clean session: subscribe again after every (re)connect
                    for m in self.actuators:
                        cli.subscribe(f"argonauts/{self.site}/{m}/setpoint", qos=0)
                    for site, m in self.watch:
                        cli.subscribe(f"argonauts/{site}/{m}/verified", qos=0)
                self.connected.set()
            else:
                self.refused = str(rc)

        self.cli.on_connect = on_connect
        self.cli.on_message = lambda cli, ud, msg: (self.on_verified(msg.topic, msg.payload)
                                                    if msg.topic.endswith("/verified")
                                                    else self.on_setpoint(msg.topic, msg.payload))
        self.cli.on_disconnect = lambda *a, **k: self.connected.clear()
        self.cli.reconnect_delay_set(1, 5)
        self.cli.connect(args.host, args.port, keepalive=30)
        self.cli.loop_start()
        self._wait_connected()

    def on_setpoint(self, topic: str, payload: bytes) -> None:
        """What the ESP32 does with argonauts/<site>/<machine>/setpoint: a setpoint frame
        to its STM32 (docs/uart.md section 5), which acks it."""
        machine = topic.split("/")[2] if topic.count("/") >= 3 else ""
        try:
            d = json.loads(payload)
        except ValueError:
            return
        if not isinstance(d, dict) or d.get("machine", machine) != machine or d.get("var", "duty") != "duty":
            return
        self.plant.setpoint(machine, d.get("value"), getattr(self, "clock", time.time)(), d.get("ttl_s"))
        self.setpoints_rx += 1

    def on_verified(self, topic: str, payload: bytes) -> None:
        """A real actuator's verified telemetry: its applied duty, signed by the board."""
        try:
            msg = json.loads(payload)
            body = json.loads(msg["body"])
            self.plant.observe_real_duty(body["machine"], body["values"].get("duty"), body["ts"] / 1000)
        except (ValueError, KeyError, TypeError, AttributeError):
            return

    def _wait_connected(self, timeout: float = 15.0) -> None:
        """Publish only after the broker's CONNACK (and after a reconnect)."""
        if not self.connected.wait(timeout):
            raise SystemExit(f"{self.kid}: MQTT not connected after {timeout:g} s"
                             + (f" (refused: {self.refused})" if self.refused else ""))

    @property
    def mode(self) -> str | None:
        if not self.real or self.plant is None or self.kid not in self.plant.stm:
            return None
        return self.plant.stm[self.kid].mode

    def set_cut(self, cut: bool) -> None:
        """Network cut: the ESP32 loses the broker (nothing signed meanwhile, no
        setpoints); its STM32 keeps running the rig."""
        if cut and not self.cut:
            self.cut = True
            self.cli.disconnect()
            self.cli.loop_stop()
        elif not cut and self.cut:
            self.cli.reconnect()
            self.cli.loop_start()
            self._wait_connected()
            self.cut = False

    def publish(self, values: dict[str, dict[str, float]], now_ms: int) -> None:
        if self.cut:
            return
        self._wait_connected()
        mode = self.mode
        for m in self.machines:
            src = self.source_of[m]
            base = f"argonauts/{self.site_of[m]}/{m}"
            # the heartbeat (the mode) before the telemetry, like the firmware: the gateway knows a
            # board is in local_fallback before it compares that window's duty with the twin
            hb_values = {"mode": mode} if mode else {}
            hb = sign_envelope(make_body(self.kid, m, self.seq.next(), now_ms, hb_values, src), self.kid, self.sk)
            self.cli.publish(f"{base}/heartbeat", hb, qos=0)
            env = sign_envelope(make_body(self.kid, m, self.seq.next(), now_ms, values[m], src), self.kid, self.sk)
            self.cli.publish(f"{base}/telemetry", env, qos=1).wait_for_publish(timeout=5)

    def close(self) -> None:
        if not self.cut:
            self.cli.loop_stop()
            self.cli.disconnect()
        self.seq.close()


class Simulator:
    """Runs the nodes; overclaim_pct / twin_offset may be changed while running (demos)."""

    def __init__(self, args, env: dict):
        dep = load_site(repo_path(args.site))
        self.index = machine_index(dep)
        plan = DEMO_PLAN if getattr(args, "setpoints", "builtin") == "builtin" else None
        self.rng = random.Random(args.seed)
        ctl = dep["control"]
        self.plant = PlantSim(self.index, self.rng, plan=plan, keepalive_s=float(ctl["setpoint_keepalive_s"]),
                              timeout_s=float(ctl["setpoint_timeout_s"]))
        site_of = {m["id"]: s["id"] for s, m in iter_machines(dep)}
        source_of = {m["id"]: s["source"] for s, m in iter_machines(dep)}
        kid_site = {m["device"]: s["id"] for s, m in iter_machines(dep)}
        wanted = set(args.nodes.split(",")) if args.nodes else set(kid_site.values())
        if wanted and all(source_of_site == "simulated" for s, source_of_site in
                          ((s["id"], s["source"]) for s in dep["sites"]) if s in wanted):
            self.plant.twin_input = "network"      # only the twin here: the boards' duties come over MQTT
        self.nodes = [Node(kid, ms, site_of, source_of, env, args, self.plant)
                      for kid, ms in sorted(device_machines(dep).items()) if kid_site[kid] in wanted]
        self.interval = args.interval
        self.count = args.count
        self.overclaim_pct = args.overclaim
        self.twin_offset = args.twin_offset
        self.ticks = 0
        self.control = Path(args.control) if getattr(args, "control", None) else None
        self.sites = sorted(wanted)

    def apply_control(self) -> bool:
        """Re-read --control; returns True if every simulated site was told to stop."""
        control = getattr(self, "control", None)
        if control is None:
            return False
        try:
            ctl = json.loads(control.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        self.overclaim_pct = float(ctl.get("overclaim", self.overclaim_pct) or 0)
        self.twin_offset = float(ctl.get("twin_offset", self.twin_offset) or 0)
        cut = set(ctl.get("cut") or ())
        for node in self.nodes:
            if hasattr(node, "set_cut") and (node.site in cut) != node.cut:
                print(f"{node.site} ({node.kid}): network {'CUT' if node.site in cut else 'back'}", flush=True)
                node.set_cut(node.site in cut)
        stop = set(ctl.get("stop") or ())
        sites = getattr(self, "sites", [])
        return bool(sites) and set(sites) <= stop

    def run(self, stop: threading.Event | None = None, count: int | None = None) -> None:
        """Publish every `interval` s until `stop` is set or `count` ticks (0 = forever;
        default: --count)."""
        stop = stop or threading.Event()
        count = self.count if count is None else count
        last_modes: dict = {}
        try:
            while not stop.is_set() and (count == 0 or self.ticks < count):
                if self.apply_control():
                    print(f"stop requested for {', '.join(self.sites)}: clean shutdown", flush=True)
                    break
                now = time.time()
                self.plant.overclaim_pct, self.plant.twin_offset = self.overclaim_pct, self.twin_offset
                vals = self.plant.window(now)
                for node in self.nodes:
                    node.publish(vals, int(now * 1000))
                self.ticks += 1
                modes = {n.kid: n.mode for n in self.nodes if getattr(n, "mode", None)}
                print(f"tick {self.ticks}: {len(self.nodes)} nodes"
                      + (f"  OVERCLAIM +{self.overclaim_pct:g} %" if self.overclaim_pct else "")
                      + (f"  twin offset {self.twin_offset:+g} degC" if self.twin_offset else "")
                      + ("  modes " + ", ".join(f"{k} {v}" for k, v in modes.items()) if modes != last_modes else ""),
                      flush=True)
                last_modes = modes
                if count == 0 or self.ticks < count:
                    stop.wait(max(0.0, self.interval - (time.time() - now)))
        finally:
            for node in self.nodes:
                node.close()


def parser(env: dict) -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--site", default=env.get("SITE_JSON", "contract/site.example.json"))
    ap.add_argument("--nodes", help="comma list of sites to simulate (default: all)")
    ap.add_argument("--interval", type=float, default=5.0, help="seconds between packets (default 5)")
    ap.add_argument("--count", type=int, default=0, help="ticks to send (0 = forever)")
    ap.add_argument("--overclaim", type=float, default=0.0, metavar="PCT",
                    help="site1 reports PCT %% more flow on its pipe outlet meter (settlement mismatch demo)")
    ap.add_argument("--twin-offset", type=float, default=0.0, metavar="DEGC",
                    help="bias of the twin's hot-tank temperature (divergence demo)")
    ap.add_argument("--setpoints", choices=("builtin", "nats"), default="builtin",
                    help="builtin: the demo plan inside the simulator; nats: from the setpoint keeper")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--control", help="JSON file re-read every tick (overclaim, twin_offset, cut, stop)")
    ap.add_argument("--host", default=env.get("NATS_MQTT_HOST", "localhost"))
    ap.add_argument("--port", type=int, default=int(env.get("NATS_MQTT_PORT", "8883")))
    ap.add_argument("--ca", default=env.get("NATS_CA", "infra/nats/certs/ca.pem"))
    ap.add_argument("--keys-dir", type=Path, default=DEFAULT_KEYS_DIR)
    return ap


def dev_mode(env: dict) -> bool:
    import os
    return _truthy(os.environ.get("ARGONAUTS_DEV")) or _truthy(env.get("ARGONAUTS_DEV"))


def main(argv=None) -> int:
    import faulthandler
    try:
        faulthandler.enable()      # a native crash still leaves a traceback in the log
    except (OSError, ValueError, AttributeError):   # no real stderr (captured): skip
        pass
    env = load_env()
    args = parser(env).parse_args(argv)
    if not dev_mode(env):
        print("refusing to run: simulated nodes are for dev mode only (set ARGONAUTS_DEV=1)", file=sys.stderr)
        return 2
    sim = Simulator(args, env)
    print(f"simulating {', '.join(n.kid for n in sim.nodes)} -> mqtts://{args.host}:{args.port} every "
          f"{args.interval:g} s, setpoints {args.setpoints}")
    try:
        sim.run()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
