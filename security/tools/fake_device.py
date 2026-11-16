#!/usr/bin/env python3
"""Fake ESP32: publishes signed envelopes over MQTT + TLS, exactly like the firmware.

    python security/tools/fake_device.py --kid esp32-01                 # all its machines, every 5 s
    python security/tools/fake_device.py --kid esp32-02 --interval 1 --count 30
    python security/tools/fake_device.py --kid esp32-01 --attack replay # demo: gateway must reject

Uses the device's private key from security/keys/<kid>.key and its MQTT password
NATS_PASS_<KID> from infra/.env. The sequence counter is kept in
security/keys/<kid>.seq (like NVS on the real board), so restarts are not replays.

--attack modes (each sends one bad message per tick, next to the good ones):
  badsig       body altered after signing
  replay       re-sends the previous envelope
  wrongkey     signed with a random key
  foreign      signs telemetry for a machine owned by another device (NATS denies the
               publish; if it gets through, the gateway rejects it)
  lie-source   signs one packet with the WRONG source ("simulated" from a real node,
               "measured" from the twin): the gateway rejects it (source_mismatch)

For the coordinated 3-node simulation (shared physics, pipe meters, twin) use
security/tools/sim_nodes.py.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import ssl
import sys
import time
from pathlib import Path

import paho.mqtt.client as mqtt
from nacl.signing import SigningKey

SEC = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SEC))
from argosec.envelope import make_body, sign_envelope  # noqa: E402
from argosec.envfile import load_env, repo_path  # noqa: E402
from argosec.keys import DEFAULT_KEYS_DIR, load_signing_key  # noqa: E402
from argosec.siteconfig import (CONTROL_MODES, device_machines, iter_machines, load_site,  # noqa: E402
                                 machine_index, resolve_machine)
from argosec.window import window_estimates  # noqa: E402


class SeqStore:
    """Persistent counter, reserved in blocks like the ESP32 NVS code."""

    BLOCK = 100

    def __init__(self, path: Path):
        self.path = path
        self.seq = int(path.read_text()) if path.exists() else 0
        self.resv = self.seq
        self._reserve()

    def _reserve(self):
        self.resv = self.seq + self.BLOCK
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(str(self.resv))

    def next(self) -> int:
        self.seq += 1
        if self.seq > self.resv:
            self._reserve()
        return self.seq

    def close(self) -> None:
        """Clean shutdown: store the exact last seq, so the next start continues at +1
        (a crash still skips to the next reserved block: never a reused number)."""
        self.path.write_text(str(self.seq))
        self.resv = self.seq


def simulate(machine: dict, t: float) -> dict:
    """Plausible values for every variable of the machine's type (by unit), with slow
    drift + noise. `machine` is resolved (siteconfig.resolve_machine)."""
    p = machine.get("params", {})
    out: dict = {}
    for i, v in enumerate(machine["variables"]):
        wave = math.sin(t / 120 + i)
        name, unit = v["name"], v["unit"]
        if v.get("shared") or v["agg"] == "formula":
            continue  # shared: sent once, by the sensor's machine; formula: computed after (window_estimates)
        if unit == "degC":
            base = (23.0 if name == "T_amb" else
                    10.0 if "cold" in machine["id"] or "cold" in name.lower() else 52.0)
            out[name] = round(base + 2.5 * wave + random.gauss(0, 0.1), 2)
        elif unit == "W":
            nominal = float(p.get("P_nominal", 100))
            out[name] = round(max(0.0, nominal * (0.85 + 0.1 * wave) + random.gauss(0, 1)), 1)
        elif unit == "L/min":
            out[name] = round(float(p.get("flow_max", 2)) * (0.7 + 0.1 * wave), 3)
        elif unit == "bool":
            out[name] = False
        else:  # ratio (duty): inside its declared range
            lo, hi = v.get("range", [0, 1])
            out[name] = round(min(hi, max(lo, 0.6 + 0.2 * wave)), 3)
    return out


def main(argv=None) -> int:
    env = load_env()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--kid", required=True)
    ap.add_argument("--machines", help="comma list (default: all machines site.json gives this kid)")
    ap.add_argument("--site", default=env.get("SITE_JSON", "contract/site.example.json"))
    ap.add_argument("--host", default=env.get("NATS_MQTT_HOST", "localhost"))
    ap.add_argument("--port", type=int, default=int(env.get("NATS_MQTT_PORT", "8883")))
    ap.add_argument("--ca", default=env.get("NATS_CA", "infra/nats/certs/ca.pem"))
    ap.add_argument("--interval", type=float, default=5.0)
    ap.add_argument("--count", type=int, default=0, help="ticks to send (0 = forever)")
    ap.add_argument("--no-heartbeat", action="store_true", help="stop heartbeats (test offline detection)")
    ap.add_argument("--mode", choices=CONTROL_MODES, default="remote",
                    help="control mode in the heartbeats of a real node (the twin sends none)")
    ap.add_argument("--attack", choices=["badsig", "replay", "wrongkey", "foreign", "lie-source"])
    ap.add_argument("--keys-dir", type=Path, default=DEFAULT_KEYS_DIR)
    a = ap.parse_args(argv)

    site = load_site(repo_path(a.site))
    owned = device_machines(site).get(a.kid, [])
    machines = a.machines.split(",") if a.machines else owned
    if not machines:
        print(f"{a.kid} owns no machine in {a.site}", file=sys.stderr)
        return 1
    by_id = {m["id"]: resolve_machine(site, m) for _, m in iter_machines(site)}
    index = machine_index(site)
    site_of = {m["id"]: s["id"] for s, m in iter_machines(site)}
    source_of = {m["id"]: s["source"] for s, m in iter_machines(site)}
    sk = load_signing_key(a.kid, a.keys_dir)
    seq = SeqStore(Path(a.keys_dir) / f"{a.kid}.seq")
    password = env.get("NATS_PASS_" + a.kid.upper().replace("-", "_"))
    if not password:
        print("no MQTT password for this kid in infra/.env (run infra/gen_auth.py)", file=sys.stderr)
        return 1

    cli = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"{a.kid}-fake",
                      protocol=mqtt.MQTTv311, clean_session=True)
    cli.username_pw_set(a.kid, password)
    cli.tls_set(ca_certs=str(repo_path(a.ca)), tls_version=ssl.PROTOCOL_TLS_CLIENT)
    cli.connect(a.host, a.port, keepalive=30)
    cli.loop_start()
    topic = lambda m, kind: f"argonauts/{site_of[m]}/{m}/{kind}"  # noqa: E731

    def send(t: str, payload: bytes, qos=1):
        info = cli.publish(t, payload, qos=qos)
        info.wait_for_publish(timeout=5)

    last_env: bytes | None = None
    tick = 0
    print(f"{a.kid} -> mqtts://{a.host}:{a.port} machines={machines} attack={a.attack or '-'}")
    try:
        while a.count == 0 or tick < a.count:
            now_ms = int(time.time() * 1000)
            window = {m: simulate(by_id[m], now_ms / 1000) for m in dict.fromkeys([*owned, *machines])}
            for m in window:   # ESP32-side estimates (chiller Q_drive/COP_used/Q_cold from its port meter)
                window[m].update({k: None if v is None else round(v, 1)
                                  for k, v in window_estimates(m, index, window).items()})
            for m in machines:
                vals = window[m]
                src = source_of[m]
                env_bytes = sign_envelope(make_body(a.kid, m, seq.next(), now_ms, vals, src), a.kid, sk)
                send(topic(m, "telemetry"), env_bytes)
                if not a.no_heartbeat:
                    hb = {"mode": a.mode} if src == "measured" else {}
                    send(topic(m, "heartbeat"),
                         sign_envelope(make_body(a.kid, m, seq.next(), now_ms, hb, src), a.kid, sk), qos=0)
                if a.attack == "badsig":
                    e = json.loads(env_bytes)
                    e["body"] = e["body"].replace('"values":{', '"values":{"injected":1,', 1)
                    send(topic(m, "telemetry"), json.dumps(e).encode())
                elif a.attack == "replay" and last_env is not None:
                    send(topic(m, "telemetry"), last_env)
                elif a.attack == "wrongkey":
                    rogue = SigningKey.generate()
                    send(topic(m, "telemetry"),
                         sign_envelope(make_body(a.kid, m, seq.next(), now_ms, vals, src), a.kid, rogue))
                elif a.attack == "lie-source":
                    lie = "simulated" if src == "measured" else "measured"
                    send(topic(m, "telemetry"),
                         sign_envelope(make_body(a.kid, m, seq.next(), now_ms, vals, lie), a.kid, sk))
                last_env = env_bytes
            if a.attack == "foreign":
                other = next(mid for mid in by_id if mid not in owned)
                send(topic(other, "telemetry"),
                     sign_envelope(make_body(a.kid, other, seq.next(), now_ms, {"x": 1}, source_of[other]),
                                   a.kid, sk))
            tick += 1
            print(f"tick {tick}: seq={seq.seq}", flush=True)
            if a.count == 0 or tick < a.count:
                time.sleep(a.interval)
    except KeyboardInterrupt:
        pass
    finally:
        cli.loop_stop()
        cli.disconnect()
    return 0


if __name__ == "__main__":
    sys.exit(main())
