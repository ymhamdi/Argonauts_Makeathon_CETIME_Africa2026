#!/usr/bin/env python3
"""Dev mode: the 3 Makeathon nodes, simulated, so everything works without hardware.

    ARGONAUTS_DEV=1 python security/tools/sim_nodes.py                 # every 5 s, forever
    ARGONAUTS_DEV=1 python security/tools/sim_nodes.py --overclaim 30  # site1 over-claims its pipe meter
    ARGONAUTS_DEV=1 python security/tools/sim_nodes.py --twin-offset 4 # twin drifts: divergence alert
    ARGONAUTS_DEV=1 python security/tools/sim_nodes.py --mode local_fallback  # nodes lost the controller
    ARGONAUTS_DEV=1 python security/tools/sim_nodes.py --nodes site2 --control ctl.json  # runtime control

--control FILE (used by scripts/demo.py) is re-read every tick:
    {"overclaim": 30, "twin_offset": 4, "stop": ["site2"]}
overclaim / twin_offset change the running simulation; a node whose site is in "stop"
shuts down cleanly (its seq counter is saved exactly, so a restart continues at +1).

One shared plant model drives all nodes, so the pipe meters agree (about 5 % pipe loss)
and the twin follows the real values within its thresholds. Like the firmware, each
packet is a 5 s window of 1 Hz STM32 samples aggregated per variable (`agg` in
site.json: mean / last / any), then the ESP32's own estimates (chiller Q_drive,
COP_used, Q_cold from the pipe meter on its port). Real nodes put their STM32 control
mode in every heartbeat ({"mode": "remote"} unless --mode says otherwise). Each node is a separate
MQTT/TLS client with its OWN credentials and key, exactly like the boards:

  site1  esp32-01  heater_1, tank_hot_1, pump_1, meter_out_1, ambient_1   source "measured"
  site2  esp32-02  chiller_1, tank_cold_1, pump_2, meter_in_2, ambient_2  source "measured"
  site3  esp32-03  twin_* + meter_in_3, ambient_3 (ESP32-S3 twin)         source "simulated"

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
from pathlib import Path
from typing import Any

SEC = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(SEC), str(Path(__file__).resolve().parent)]
from argosec.envelope import make_body, sign_envelope  # noqa: E402
from argosec.envfile import load_env, repo_path  # noqa: E402
from argosec.keys import DEFAULT_KEYS_DIR, load_signing_key  # noqa: E402
from argosec.siteconfig import (CONTRACT_DIR, CONTROL_MODES, device_machines, iter_machines,  # noqa: E402
                                 load_site, machine_index)
from argosec.window import aggregate, window_estimates  # noqa: E402
from fake_device import SeqStore  # noqa: E402

PERIOD_S = 600.0          # slow "day" of the plant
PIPE_LOSS = 0.05          # heat lost along pipe_12 (site.json expected_loss_pct = 5)
T_RETURN = 44.5
P_HEATER_NOM = 300.0      # heater_1 P_nominal [W]
P_PUMP_NOM = 6.0          # pump P_nominal [W]: P_pump estimated as P_nominal * duty
WINDOW_S = 5              # ESP32: one signed packet per machine per 5 s window
_INDEX: dict | None = None


def example_index() -> dict:
    """machine_index of contract/site.example.json (what plant_values follows by default)."""
    global _INDEX
    if _INDEX is None:
        _INDEX = machine_index(load_site(CONTRACT_DIR / "site.example.json"))
    return _INDEX


def _truthy(v: str | None) -> bool:
    return (v or "").strip().lower() in {"1", "true", "yes", "on"}


def plant_sample(t: float, rng: random.Random, overclaim_pct: float = 0.0,
                 twin_offset: float = 0.0) -> dict[str, dict[str, Any]]:
    """One STM32 frame per node at time t (seconds): what the sensors read, as the frame
    carries it: pump_1.flow_rate is NOT there (shared_sensor = meter_out_1.flow, the one
    flowmeter of the pipe outlet), pump_2.flow_rate neither (no flowmeter), P_pump is
    the STM32's estimate P_nominal * duty (no power sensor on the pumps), and nothing
    the ESP32 computes (chiller Q_drive, COP_used, Q_cold).

    overclaim_pct  site1 reports this much MORE flow on its pipe outlet meter
    twin_offset    degC added to the twin's hot-tank prediction (divergence demo)"""
    n = lambda s: rng.gauss(0.0, s)  # noqa: E731
    w = math.sin(2 * math.pi * t / PERIOD_S)
    flow = 1.2 + 0.05 * w
    duty_h = 0.85 + 0.05 * w                    # heater PWM
    p_heat = P_HEATER_NOM * duty_h
    t_top, t_mid, t_bot = 54.0 + 0.6 * w, 51.0 + 0.55 * w, 48.0 + 0.5 * w
    t_sup1 = t_top - 0.3
    t_sup2 = T_RETURN + (1 - PIPE_LOSS) * (t_sup1 - T_RETURN)
    duty_c = 0.95 + 0.03 * w                    # Peltier PWM
    p_pelt = 60.0 * duty_c
    t_cold = 10.0 + 0.4 * w
    duty_p = 0.6

    def heater(sd):
        return {"P_heater": p_heat + n(2.0 * sd), "duty": duty_h, "cutoff_tripped": False}

    def tank_hot(sd, offset=0.0):
        return {"T_top": t_top + offset + n(0.05 * sd), "T_mid": t_mid + offset + n(0.05 * sd),
                "T_bot": t_bot + n(0.05 * sd)}

    def chiller(sd):
        return {"T_drive": t_sup2 - 0.2 + n(0.05 * sd), "P_peltier": p_pelt + n(0.5 * sd), "duty": duty_c}

    def tank_cold(sd):
        return {"T_cold": t_cold + n(0.05 * sd)}

    def pump():
        return {"P_pump": P_PUMP_NOM * duty_p, "duty": duty_p}   # estimated, no sensor

    def ambient(base, sd):
        return {"T_amb": base + 0.3 * w + n(0.05 * sd)}

    real = {
        "heater_1": heater(1), "tank_hot_1": tank_hot(1), "pump_1": pump(),
        "meter_out_1": {"flow": (flow + n(0.002)) * (1 + overclaim_pct / 100.0),
                        "T_supply": t_sup1 + n(0.02), "T_return": T_RETURN + n(0.02)},
        "ambient_1": ambient(24.0, 1),
        "chiller_1": chiller(1), "tank_cold_1": tank_cold(1), "pump_2": pump(),
        "meter_in_2": {"flow": flow + n(0.002), "T_supply": t_sup2 + n(0.02), "T_return": T_RETURN + n(0.02)},
        "ambient_2": ambient(23.0, 1),
    }
    # digital twin: the model's prediction (noise-free plant + small model error)
    twin = {
        "twin_heater_1": heater(1.5), "twin_tank_hot_1": tank_hot(4, twin_offset),
        "twin_chiller_1": chiller(2), "twin_tank_cold_1": tank_cold(4),
        "meter_in_3": {"flow": flow + n(0.01), "T_supply": t_sup2 + n(0.1), "T_return": T_RETURN + n(0.05)},
        "ambient_3": ambient(23.5, 1),
    }
    return {**real, **twin}


def _r(v: Any) -> Any:
    return v if v is None or isinstance(v, bool) else round(v, 3)


def plant_values(t: float, rng: random.Random | None = None, overclaim_pct: float = 0.0,
                 twin_offset: float = 0.0, index: dict | None = None) -> dict[str, dict[str, Any]]:
    """Values every machine publishes for the 5 s window ending at t (seconds), as the
    ESP32 signs them: the 1 Hz samples t-4 .. t aggregated per variable (`agg`), rounded
    like the firmware's printf, then the `agg: formula` estimates computed from those
    signed values (so anyone can recompute Q_drive from meter_in_2's packet). The
    variables of each machine's type, in the type's order. Pure (given rng), tested."""
    rng = rng or random.Random(0)
    index = index or example_index()
    samples = [plant_sample(t - (WINDOW_S - 1 - k), rng, overclaim_pct, twin_offset) for k in range(WINDOW_S)]
    out = {m: {k: _r(v) for k, v in aggregate([s[m] for s in samples], index[m]["var_specs"]).items()}
           for m in samples[0]}
    for m in out:
        out[m].update({k: _r(v) for k, v in window_estimates(m, index, out).items()})
    return out


class Node:
    """One simulated board: its own key, seq counter (persisted) and MQTT/TLS login."""

    def __init__(self, kid: str, machines: list[str], site_of: dict, source_of: dict, env: dict, args):
        import paho.mqtt.client as mqtt

        self.kid, self.machines = kid, machines
        # the twin (ESP32-S3 model) has no STM32 and no setpoint path: no control mode
        self.mode: str | None = None if source_of[machines[0]] == "simulated" else args.mode
        self.site_of, self.source_of = site_of, source_of
        self.sk = load_signing_key(kid, args.keys_dir)
        self.seq = SeqStore(Path(args.keys_dir) / f"{kid}.seq")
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
                self.connected.set()
            else:
                self.refused = str(rc)

        self.cli.on_connect = on_connect
        self.cli.on_disconnect = lambda *a, **k: self.connected.clear()
        self.cli.reconnect_delay_set(1, 5)
        self.cli.connect(args.host, args.port, keepalive=30)
        self.cli.loop_start()
        self._wait_connected()

    def _wait_connected(self, timeout: float = 15.0) -> None:
        """Publish only after the broker's CONNACK (and after a reconnect)."""
        if not self.connected.wait(timeout):
            raise SystemExit(f"{self.kid}: MQTT not connected after {timeout:g} s"
                             + (f" (refused: {self.refused})" if self.refused else ""))

    def publish(self, values: dict[str, dict[str, float]], now_ms: int) -> None:
        self._wait_connected()
        for m in self.machines:
            src = self.source_of[m]
            base = f"argonauts/{self.site_of[m]}/{m}"
            env = sign_envelope(make_body(self.kid, m, self.seq.next(), now_ms, values[m], src), self.kid, self.sk)
            self.cli.publish(f"{base}/telemetry", env, qos=1).wait_for_publish(timeout=5)
            hb_values = {"mode": self.mode} if self.mode else {}
            hb = sign_envelope(make_body(self.kid, m, self.seq.next(), now_ms, hb_values, src), self.kid, self.sk)
            self.cli.publish(f"{base}/heartbeat", hb, qos=0)

    def close(self) -> None:
        self.cli.loop_stop()
        self.cli.disconnect()
        self.seq.close()


class Simulator:
    """Runs the nodes; overclaim_pct / twin_offset may be changed while running (demos)."""

    def __init__(self, args, env: dict):
        dep = load_site(repo_path(args.site))
        self.index = machine_index(dep)
        site_of = {m["id"]: s["id"] for s, m in iter_machines(dep)}
        source_of = {m["id"]: s["source"] for s, m in iter_machines(dep)}
        kid_site = {m["device"]: s["id"] for s, m in iter_machines(dep)}
        wanted = set(args.nodes.split(",")) if args.nodes else set(kid_site.values())
        self.nodes = [Node(kid, ms, site_of, source_of, env, args)
                      for kid, ms in sorted(device_machines(dep).items()) if kid_site[kid] in wanted]
        self.interval = args.interval
        self.count = args.count
        self.overclaim_pct = args.overclaim
        self.twin_offset = args.twin_offset
        self.rng = random.Random(args.seed)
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
        stop = set(ctl.get("stop") or ())
        sites = getattr(self, "sites", [])
        return bool(sites) and set(sites) <= stop

    def run(self, stop: threading.Event | None = None, count: int | None = None) -> None:
        """Publish every `interval` s until `stop` is set or `count` ticks (0 = forever;
        default: --count)."""
        stop = stop or threading.Event()
        count = self.count if count is None else count
        try:
            while not stop.is_set() and (count == 0 or self.ticks < count):
                if self.apply_control():
                    print(f"stop requested for {', '.join(self.sites)}: clean shutdown", flush=True)
                    break
                now = time.time()
                vals = plant_values(now, self.rng, self.overclaim_pct, self.twin_offset,
                                    getattr(self, "index", None))
                for node in self.nodes:
                    node.publish(vals, int(now * 1000))
                self.ticks += 1
                print(f"tick {self.ticks}: {len(self.nodes)} nodes"
                      + (f"  OVERCLAIM +{self.overclaim_pct:g} %" if self.overclaim_pct else "")
                      + (f"  twin offset {self.twin_offset:+g} degC" if self.twin_offset else ""), flush=True)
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
                    help="bias of the twin's heater temperature (divergence demo)")
    ap.add_argument("--mode", choices=CONTROL_MODES, default="remote",
                    help="STM32 control mode the real nodes report in their heartbeats (default remote)")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--control", help="JSON file re-read every tick (overclaim, twin_offset, stop)")
    ap.add_argument("--host", default=env.get("NATS_MQTT_HOST", "localhost"))
    ap.add_argument("--port", type=int, default=int(env.get("NATS_MQTT_PORT", "8883")))
    ap.add_argument("--ca", default=env.get("NATS_CA", "infra/nats/certs/ca.pem"))
    ap.add_argument("--keys-dir", type=Path, default=DEFAULT_KEYS_DIR)
    return ap


def dev_mode(env: dict) -> bool:
    import os
    return _truthy(os.environ.get("ARGONAUTS_DEV")) or _truthy(env.get("ARGONAUTS_DEV"))


def main(argv=None) -> int:
    env = load_env()
    args = parser(env).parse_args(argv)
    if not dev_mode(env):
        print("refusing to run: simulated nodes are for dev mode only (set ARGONAUTS_DEV=1)", file=sys.stderr)
        return 2
    sim = Simulator(args, env)
    print(f"simulating {', '.join(n.kid for n in sim.nodes)} -> mqtts://{args.host}:{args.port} every {args.interval:g} s")
    try:
        sim.run()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
