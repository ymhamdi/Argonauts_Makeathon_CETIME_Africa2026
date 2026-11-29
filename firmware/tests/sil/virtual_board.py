#!/usr/bin/env python3
"""Virtual boards: site1 and site2 run the FIRMWARE's own C code against the live stack.

    ARGONAUTS_DEV=1 python firmware/tests/sil/virtual_board.py [--sites site1,site2] [--control FILE]

The real boards' place is taken by `fwnode` (firmware/tests/sil/fwnode.c, one process per board):
the STM32's control.c + node_app.c and the ESP32's uart_proto.c + window.c + node_logic.c +
argonauts_sign, unchanged, every byte between the two MCUs through the real UART frame codec.
This script plays what is around the boards:
  * the rig: the same energy-balanced model as the simulator (security/tools/rig_model.py via
    sim_nodes.PlantSim), but its actuators follow the duties the FIRMWARE applies (its modes,
    interlocks, local_fallback thermostat), and its sensors feed the firmware once a second;
  * the network: one MQTT/TLS login per board (its own kid and password from infra/.env, never
    printed), publishing what the firmware signed, and handing it the keeper's setpoint
    messages, which the firmware parses, frames, applies and acks itself.
The twin (site3) stays on the simulator: python scripts/demo.py sim --real site1,site2.

--hil-site1 COM3: site1 is the REAL node 1 instead (hardware in the loop): its STM32 on the
ST-Link virtual COM port gets the rig's values for the sensors it does not read yet ("emu" once
a second; its BME280 and leak sensor stay real) and answers the duties its outputs really have
("hil"), which drive the rig; its real ESP32 signs and publishes over its own WiFi. One rig for
both nodes, so the pipe meters agree. {"lcd_note": {"id": .., "secs": .., "text": ..}} in the
control file shows a note on node 1's LCD; {"leak": {"id": .., "secs": ..}} is the scenario's leak
(while in HIL the board takes its leak input from it, not from its sensor).

--twin: the twin (site3, esp32-03, source "simulated") is published from THIS rig's own twin model
(sim_nodes.Node), so real and twin start from the same state and only {"twin_offset": ..} (the
divergence demo) moves them apart. Then do not run the simulator for site3.

--control FILE (the demo's control file) is re-read every second: {"cut": ["site2"]} takes
that board off the network (nothing published, no setpoint: its firmware falls back after
60 s), {"overclaim": 30} inflates site1's outlet flow sensor, {"stop": [...]} stops.
Dev keys only: security/keys/<kid>.key is read by fwnode itself (never through a pipe).
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import random
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "security"), str(ROOT / "security" / "tools")]
from argosec.envfile import load_env, repo_path  # noqa: E402
from argosec.keys import DEFAULT_KEYS_DIR, private_key_path  # noqa: E402
from fake_device import SeqStore  # noqa: E402
from sim_nodes import Node, PlantSim, dev_mode  # noqa: E402

KID = {"site1": "esp32-01", "site2": "esp32-02"}
ACTUATORS = {"site1": ("heater_1", "pump_1"), "site2": ("chiller_1", "pump_2")}   # main, pump
WINDOW_S = 5


def wsl_path(p: Path) -> str:
    """C:\\x\\y -> /mnt/c/x/y (fwnode runs in WSL on Windows)."""
    s = str(Path(p).resolve())
    if os.name == "nt" and len(s) > 2 and s[1] == ":":
        return "/mnt/" + s[0].lower() + s[2:].replace("\\", "/")
    return s


def fmt(v) -> str:
    return "nan" if v is None or (isinstance(v, float) and v != v) else f"{float(v):.4f}"


class FirmwarePlant(PlantSim):
    """The simulator's rig, its actuators driven by the firmware's applied duties."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        # boot_safe until fwnode says otherwise (duty_boot_safe: heaters 0, pumps 0.3)
        self.fw = {"heater": 0.0, "pump_1": 0.3, "chiller": 0.0, "pump_2": 0.3}

    def _duties(self, rig, role, twin):
        if twin:
            return super()._duties(rig, role, twin)
        return dict(self.fw)


class Board:
    """One fwnode process + its MQTT/TLS login."""

    def __init__(self, site: str, args, env: dict):
        import paho.mqtt.client as mqtt

        self.site, self.kid = site, KID[site]
        self.main, self.pump = ACTUATORS[site]
        cmd = args.fwnode.split() + [self.kid]
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1,
                                     encoding="utf-8")
        self.lines: queue.Queue = queue.Queue()
        self.wlock = threading.Lock()
        threading.Thread(target=self._read, daemon=True).start()
        self.send(f"K {wsl_path(private_key_path(self.kid, args.keys_dir))}")
        k = self.expect("K", "X")
        if not k.startswith("K "):
            raise SystemExit(f"{self.kid}: fwnode could not load its dev key ({k})")
        self.pubkey = k.split()[1]
        self.seq = SeqStore(Path(args.keys_dir) / f"{self.kid}.seq")
        self.cut = False
        self.acks: list[str] = []
        self.mode = None
        password = env.get("NATS_PASS_" + self.kid.upper().replace("-", "_"))
        if not password:
            raise SystemExit(f"no MQTT password for {self.kid} in infra/.env")
        self.cli = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"{self.kid}-fw",
                               protocol=mqtt.MQTTv311, clean_session=True)
        self.cli.username_pw_set(self.kid, password)
        self.cli.tls_set(ca_certs=str(repo_path(args.ca)), tls_version=ssl.PROTOCOL_TLS_CLIENT)
        self.connected = threading.Event()

        def on_connect(cli, ud, flags, rc, props=None):
            if rc == 0:
                for m in (self.main, self.pump):
                    cli.subscribe(f"argonauts/{self.site}/{m}/setpoint", qos=0)
                self.connected.set()

        self.cli.on_connect = on_connect
        self.cli.on_disconnect = lambda *a, **k: self.connected.clear()
        self.cli.on_message = self._on_setpoint
        self.cli.reconnect_delay_set(1, 5)
        self.cli.connect(args.host, args.port, keepalive=30)
        self.cli.loop_start()
        if not self.connected.wait(15):
            raise SystemExit(f"{self.kid}: MQTT not connected")

    # ------------------------------------------------------------------ fwnode pipe
    def _read(self):
        for line in self.proc.stdout:
            line = line.rstrip("\n")
            if line.startswith(("A ", "R ")):                  # asynchronous: setpoint results
                self.acks.append(line)
                print(f"{self.site} firmware {'ack' if line[0] == 'A' else 'REFUSED'}: {line[2:]}", flush=True)
            elif line.startswith("X "):
                print(f"{self.site} firmware: {line[2:]}", flush=True)
            else:
                self.lines.put(line)

    def send(self, line: str) -> None:
        with self.wlock:
            self.proc.stdin.write(line + "\n")
            self.proc.stdin.flush()

    def expect(self, *prefixes: str, timeout: float = 10.0) -> str:
        while True:
            line = self.lines.get(timeout=timeout)
            if line.startswith(prefixes):
                return line

    def _on_setpoint(self, cli, ud, msg) -> None:
        """What the ESP32 does with argonauts/<site>/<machine>/setpoint: hand it to node_logic."""
        if self.cut:
            return
        machine = msg.topic.split("/")[2] if msg.topic.count("/") >= 3 else "?"
        payload = msg.payload.decode("utf-8", "replace").replace("\n", " ")
        self.send(f"J {machine} {payload}")

    # ------------------------------------------------------------------ 1 Hz and 5 s
    def sample(self, now_ms: int, s: dict) -> dict:
        """One 1 Hz sensor sample in, the firmware's applied duties out."""
        if self.site == "site1":
            h, t, mo = s["heater_1"], s["tank_hot_1"], s["meter_out_1"]
            vals = [h["P_heater"], 1.0 if h["cutoff_tripped"] else 0.0, t["T_top"], t["T_upper"], t["T_lower"],
                    t["T_bot"], mo["flow"], mo["T_supply"], mo["T_return"], s["ambient_1"]["T_amb"],
                    s["pump_1"]["vib_rms"], s["teg_1"]["V_teg"]]
        else:
            mi = s["meter_in_2"]
            vals = [s["tank_cold_1"]["T_cold"], mi["flow"], mi["T_supply"], mi["T_return"], s["ambient_2"]["T_amb"]]
        self.send(f"S {now_ms} " + " ".join(fmt(v) for v in vals))
        _, main, pump, mode = self.expect("D").split()
        self.mode = mode
        return {"main": float(main), "pump": float(pump)}

    def window(self, now_ms: int) -> tuple[int, str]:
        """Close the 5 s window: the firmware signs, this publishes what it signed."""
        first = self.seq.seq + 1
        self.send(f"W {now_ms} {first}")
        packets = []
        while True:
            line = self.expect("P", "E")
            if line.startswith("E"):
                _, n, gate = line.split()
                break
            _, topic, env = line.split(" ", 2)
            packets.append((topic, env))
        for _ in range(int(n)):                                # the seqs the firmware used, persisted
            self.seq.next()
        if not self.cut:
            for topic, env in packets:
                self.cli.publish(topic, env, qos=1 if topic.endswith("/telemetry") else 0)
        return len(packets), gate

    def set_cut(self, cut: bool) -> None:
        if cut and not self.cut:
            self.cut = True
            self.cli.disconnect()
            self.cli.loop_stop()
        elif not cut and self.cut:
            self.cli.reconnect()
            self.cli.loop_start()
            self.connected.wait(15)
            self.cut = False

    def close(self) -> None:
        if not self.cut:
            self.cli.loop_stop()
            self.cli.disconnect()
        self.seq.close()
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            self.proc.kill()


class Alarm:
    """The leak alarm on the laptop's speakers (sound/yalatif.mp3, Windows MCI: no dependency).
    start() plays it (looped, at most `max_s` seconds), stop() ends it. Elsewhere: silent."""

    def __init__(self, path: Path, max_s: float = 30.0):
        self.path, self.max_s = Path(path), max_s
        self.stop_evt = threading.Event()
        self.thread: threading.Thread | None = None

    @staticmethod
    def _mci(cmd: str) -> str:
        import ctypes
        buf = ctypes.create_unicode_buffer(128)
        ctypes.windll.winmm.mciSendStringW(cmd, buf, len(buf), None)
        return buf.value

    def start(self) -> None:
        if os.name != "nt" or not self.path.exists() or (self.thread and self.thread.is_alive()):
            return
        self.stop_evt.clear()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self) -> None:
        self._mci(f'open "{self.path}" type mpegvideo alias argo_alarm')
        t_end = time.time() + self.max_s
        try:
            while not self.stop_evt.is_set() and time.time() < t_end:
                if self._mci("status argo_alarm mode") != "playing":   # (re)start: loops a short file
                    self._mci("play argo_alarm from 0")
                self.stop_evt.wait(0.2)
        finally:
            self._mci("stop argo_alarm")
            self._mci("close argo_alarm")

    def stop(self) -> None:
        self.stop_evt.set()
        if self.thread:
            self.thread.join(2)


class HilBoard:
    """site1 = the real node 1 (STM32 + ESP32), its STM32 driven over its ST-Link port."""

    def __init__(self, port: str):
        import serial

        self.site, self.kid = "site1", KID["site1"]
        self.ser = serial.Serial(port, 115200, timeout=0.2)
        self.wlock = threading.Lock()
        self.duty = {"main": 0.0, "pump": 0.3}      # boot_safe until the board answers
        self.mode = None
        self.last_hil = 0.0
        self.cut = False
        self.note_id = None
        self.leak_id = None
        self.leak_v, self.safe = 0.0, False
        self.alarm = Alarm(ROOT / "sound" / "yalatif.mp3")
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._proof_flashes, daemon=True).start()
        threading.Thread(target=self._ask_lcd, daemon=True).start()

    def _proof_flashes(self):
        """The green LED flashes once per node-1 window the gateway VERIFIED, three times per
        node-1 period anchored on Hedera: the proof chain, visible on the board itself."""
        try:
            sys.path.insert(0, str(ROOT / "scripts"))
            import demolib as L
            obs = L.Observer(subjects=("argonauts.site1.*.verified", "argonauts.site1.proof.status"))
        except Exception as e:  # noqa: BLE001 - no NATS: the LED just shows the state
            print(f"site1 LED flashes off (NATS observer: {e})", flush=True)
            return
        seen_ts, anchored = set(), set()
        while True:
            time.sleep(0.3)
            with obs.cv:
                msgs, obs.msgs[:] = list(obs.msgs), []
            for _, subj, d in msgs:
                if not isinstance(d, dict):
                    continue
                if subj.endswith(".verified"):
                    b = L.body(d)
                    ts = b.get("ts") if b else None
                    if ts and ts not in seen_ts:       # one flash per window (6 machines share its ts)
                        seen_ts.add(ts)
                        self.send("pulse 1")
                elif d.get("kind") == "batch" and d.get("state") == "anchored" and d.get("batch") not in anchored:
                    anchored.add(d.get("batch"))
                    self.send("pulse 3")
            if len(seen_ts) > 500:
                seen_ts.clear()

    def _leak_event(self, phase: str) -> None:
        """The board's real SAFE state -> the dashboard (events.jsonl: an alert raised / cleared)."""
        ev = {"ts": int(time.time() * 1000), "kind": "leak", "phase": phase, "site": "site1",
              "machine": "tank_hot_1", "detail": "bac anti-fuite du nœud 1" + (" : arrêt de sécurité" if phase == "raised" else "")}
        try:
            d = ROOT / "gateway" / "data" / "demo"
            d.mkdir(parents=True, exist_ok=True)
            with (d / "events.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(ev, ensure_ascii=False, separators=(",", ":")) + "\n")
        except OSError:
            pass

    def _read(self):
        buf = b""
        while True:
            try:
                buf += self.ser.read(512)
            except Exception:  # noqa: BLE001 - port gone (board unplugged / reflashed): keep trying
                time.sleep(0.5)
                continue
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                line = raw.decode("utf-8", "replace").strip()
                if line.startswith("hil "):
                    try:
                        _, h, pmp, mode = line.split()
                        self.duty = {"main": float(h), "pump": float(pmp)}
                        self.mode, self.last_hil = mode, time.time()
                    except ValueError:
                        pass
                elif line.startswith("lcd: "):              # what node 1's screen shows: logged when it changes
                    if line != getattr(self, "last_lcd", None):
                        self.last_lcd = line
                        print(f"site1 {line}", flush=True)
                elif line.startswith("["):                  # the 1 Hz status line: log the leak sensor when it moves
                    i = line.find(" leak=")
                    if i >= 0:
                        try:
                            v = float(line[i + 6:].split("V", 1)[0])
                        except ValueError:
                            continue
                        if abs(v - self.leak_v) >= 0.1 or ("SAFE" in line) != self.safe:
                            if ("SAFE" in line) != self.safe:
                                self._leak_event("raised" if "SAFE" in line else "cleared")
                                (self.alarm.start if "SAFE" in line else self.alarm.stop)()
                            self.leak_v, self.safe = v, "SAFE" in line
                            print(f"site1 STM32: leak sensor {v:.2f} V" + ("  SAFE: all outputs off" if self.safe else ""),
                                  flush=True)
                elif line and not line.startswith("emu"):
                    print(f"site1 STM32: {line}", flush=True)

    def send(self, line: str) -> None:
        with self.wlock:
            try:
                self.ser.write((line + "\n").encode("ascii", "replace"))
            except Exception:  # noqa: BLE001
                pass

    def sample(self, now_ms: int, s: dict) -> dict:
        h, t, mo = s["heater_1"], s["tank_hot_1"], s["meter_out_1"]
        flow = max(0.0, mo["flow"]) if mo["flow"] is not None else None   # sensor noise around 0: a meter never reads < 0
        vals = [h["P_heater"], 1.0 if h["cutoff_tripped"] else 0.0, t["T_top"], t["T_upper"], t["T_lower"],
                t["T_bot"], flow, mo["T_supply"], mo["T_return"], s["pump_1"]["vib_rms"], s["teg_1"]["V_teg"]]
        self.send("emu " + " ".join(fmt(v) for v in vals))
        return dict(self.duty)

    def _ask_lcd(self):
        while True:
            time.sleep(2)
            self.send("lcd")

    def note(self, ctl: dict) -> None:
        lk = ctl.get("leak")
        if isinstance(lk, dict) and lk.get("id") != self.leak_id:
            self.leak_id = lk.get("id")
            self.send(f"leak {int(lk.get('secs', 20))}")
            print(f"site1: scenario leak for {int(lk.get('secs', 20))} s", flush=True)
        n = ctl.get("lcd_note")
        if isinstance(n, dict) and n.get("id") != self.note_id:
            self.note_id = n.get("id")
            text = str(n.get("text", ""))[:16]
            self.send(f"note {int(n.get('secs', 6))} {text}")

    def window(self, now_ms: int) -> tuple[int, str]:
        return 0, "real ESP32"                      # it signs and publishes by itself

    def set_cut(self, cut: bool) -> None:
        if cut != self.cut:
            print("site1 is the real board: cut its network by unplugging the ESP32 (or the hotspot)", flush=True)
        self.cut = cut

    def close(self) -> None:
        self.alarm.stop()
        try:
            self.ser.close()
        except Exception:  # noqa: BLE001
            pass


def main(argv=None) -> int:
    env = load_env()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sites", default="site1,site2")
    ap.add_argument("--seconds", type=int, default=0, help="run time (0 = until stopped)")
    ap.add_argument("--control", help="the demo's control file (cut, overclaim, stop), re-read every second")
    default_fw = (f"wsl -e {wsl_path(ROOT / 'firmware' / 'tests' / 'sil' / 'build' / 'fwnode')}" if os.name == "nt"
                  else str(ROOT / "firmware" / "tests" / "sil" / "build" / "fwnode"))
    ap.add_argument("--fwnode", default=default_fw, help=f"command that runs fwnode (default: {default_fw})")
    ap.add_argument("--host", default=env.get("NATS_MQTT_HOST", "localhost"))
    ap.add_argument("--port", type=int, default=int(env.get("NATS_MQTT_PORT", "8883")))
    ap.add_argument("--ca", default=env.get("NATS_CA", "infra/nats/certs/ca.pem"))
    ap.add_argument("--keys-dir", type=Path, default=DEFAULT_KEYS_DIR)
    ap.add_argument("--hil-site1", metavar="PORT", help="site1 = the real node 1, its STM32 on this port (HIL)")
    ap.add_argument("--twin", action="store_true", help="also publish the twin (site3) from this rig")
    a = ap.parse_args(argv)
    if not dev_mode(env):
        print("refusing to run: dev keys only (set ARGONAUTS_DEV=1)", file=sys.stderr)
        return 2
    sites = [s for s in a.sites.split(",") if s in KID]
    if a.hil_site1 and "site1" not in sites:
        sites.insert(0, "site1")
    plant = FirmwarePlant(rng=random.Random(), plan=None)
    boards = [HilBoard(a.hil_site1) if (s == "site1" and a.hil_site1) else Board(s, a, env) for s in sites]
    twin = None
    if a.twin:
        from argosec.siteconfig import device_machines, iter_machines, load_site
        dep = load_site(repo_path(env.get("SITE_JSON", "contract/site.example.json")))
        site_of = {m["id"]: s["id"] for s, m in iter_machines(dep)}
        source_of = {m["id"]: s["source"] for s, m in iter_machines(dep)}
        a.setpoints = "nats"                        # the keeper's mirrored setpoints reach the twin
        twin = Node("esp32-03", device_machines(dep)["esp32-03"], site_of, source_of, env, a, plant)
        print("twin site3 (esp32-03, simulated) from this rig", flush=True)
    print(f"boards {', '.join(f'{b.site} ({b.kid}, ' + ('REAL node, HIL on ' + a.hil_site1 if isinstance(b, HilBoard) else f'firmware C, pubkey {b.pubkey[:16]}...') + ')' for b in boards)}"
          f" -> mqtts://{a.host}:{a.port}", flush=True)
    t_end = time.time() + a.seconds if a.seconds else None
    last_modes: dict = {}
    ctl: dict = {}
    if a.control:   # a note / leak left in the control file by an earlier run is history: never replay it
        try:
            old = json.loads(Path(a.control).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            old = {}
        for b in boards:
            if isinstance(b, HilBoard):
                b.leak_id = (old.get("leak") or {}).get("id")
                b.note_id = (old.get("lcd_note") or {}).get("id")
    try:
        while t_end is None or time.time() < t_end:
            if a.control:
                try:            # a read caught mid-write (Windows) keeps the last values, never resets them
                    ctl = json.loads(Path(a.control).read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    pass
            if set(sites) <= set(ctl.get("stop") or ()):
                print("stop requested: clean shutdown", flush=True)
                break
            plant.overclaim_pct = float(ctl.get("overclaim") or 0)
            plant.twin_offset = float(ctl.get("twin_offset") or 0)
            for b in boards:
                if isinstance(b, HilBoard):
                    b.note(ctl)
                cut = b.site in set(ctl.get("cut") or ())
                if cut != b.cut:
                    print(f"{b.site} ({b.kid}): network {'CUT' if cut else 'back'}", flush=True)
                    b.set_cut(cut)
            now = int(time.time())
            while plant.t < now:                               # 1 Hz: physics, then each firmware
                plant.advance(plant.t + 1)
                sample = plant.samples[-1]
                ms = plant.t * 1000
                for b in boards:
                    d = b.sample(ms, sample)
                    if b.site == "site1":
                        plant.fw.update(heater=d["main"], pump_1=d["pump"])
                    else:
                        plant.fw.update(chiller=d["main"], pump_2=d["pump"])
                if plant.t % WINDOW_S == 0:
                    out = [f"{b.site} {b.window(ms)[0]} packets" for b in boards]
                    if twin is not None:
                        twin.publish(plant.window(plant.t), ms)
                        out.append("site3 twin")
                    modes = {b.site: b.mode for b in boards}
                    T = plant.rig.T
                    print(f"{time.strftime('%H:%M:%S', time.localtime(plant.t))} " + ", ".join(out)
                          + f" | T_top {T[-1]:.1f} T_cold {plant.rig.T_cold:.1f} | heater {plant.fw['heater']:.2f}"
                          f" peltier {plant.fw['chiller']:.2f}"
                          + (f" | modes {modes}" if modes != last_modes else ""), flush=True)
                    last_modes = modes
            time.sleep(max(0.0, plant.t + 1 - time.time()))
    except KeyboardInterrupt:
        pass
    finally:
        for b in boards:
            b.close()
        if twin is not None:
            twin.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
