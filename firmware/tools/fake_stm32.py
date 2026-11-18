#!/usr/bin/env python3
"""A fake STM32 on the PC: bring up a REAL ESP32 node before the STM32 firmware exists.

Every second it takes the stack's simulator (security/tools/sim_nodes.py PlantSim, one rig with
the simulated STM32 control modes and interlocks) and sends that second's sample of the node as
a real v4 telemetry frame (0x12 node 1 / 0x13 node 2), encoded with the gateway's reference codec
of docs/uart.md. Setpoint frames (0x20) coming back from the ESP32 are applied to the simulated
STM32 and answered with an ack frame (0x21). Wiring: a 3.3 V USB-serial adapter, adapter TX ->
ESP32 GPIO16, adapter RX <- ESP32 GPIO17, common ground.

    python firmware/tools/fake_stm32.py --site site1 --port COM7          # 115200 8N1, real time
    python firmware/tools/fake_stm32.py --site site2 --stdout --seconds 60 --fast --demo-plan
        # no hardware: frames in hex on stdout, one line per frame ("--" every 5 s), the input
        # format of firmware/tests/host/host_window

Without --demo-plan the simulated STM32 starts in boot_safe and goes to remote only when the
ESP32 forwards setpoints (keeper running). Never run it on an ESP32 wired to a real STM32, and
do not run `demo.py sim` for the same site at the same time (two sources of the same machines).
"""
from __future__ import annotations

import argparse
import random
import struct
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "security"), str(ROOT / "security" / "tools"), str(ROOT / "gateway" / "tests")]
import test_uart_doc as ref  # noqa: E402  (the gateway's reference codec of docs/uart.md)
from rig_model import DEMO_PLAN  # noqa: E402
from sim_nodes import PlantSim  # noqa: E402

# docs/uart.md section 5.1: the machine list of each node, machine_idx = position
NODE = {"site1": ("esp32-01", 0x12, ["heater_1", "tank_hot_1", "pump_1", "meter_out_1", "ambient_1", "teg_1"]),
        "site2": ("esp32-02", 0x13, ["chiller_1", "tank_cold_1", "pump_2", "meter_in_2", "ambient_2"])}


def ack_frame(seq: int, setpoint_id: int, status: int, applied: float | None) -> bytes:
    raw = 0xFFFF if applied is None else max(0, min(10000, round(applied * 10000)))
    body = bytes([1, 0x21, seq & 0xFF, 5]) + struct.pack("<HBH", setpoint_id, status, raw)
    return b"\xA5\x5A" + body + struct.pack("<H", ref.crc16(body))


class SetpointReader:
    """Minimal streaming parser for the ESP32 -> STM32 direction (setpoint frames only)."""

    def __init__(self):
        self.buf = bytearray()
        self.bad = 0

    def feed(self, data: bytes) -> list[tuple[int, int, int, int, int]]:
        self.buf += data
        out = []
        while True:
            i = self.buf.find(b"\xA5\x5A")
            if i < 0:
                del self.buf[:max(0, len(self.buf) - 1)]
                return out
            del self.buf[:i]
            if len(self.buf) < 6:
                return out
            n = self.buf[5]
            if self.buf[2] != 1 or self.buf[3] != 0x20 or n != 8:
                self.bad += 1
                del self.buf[:1]
                continue
            if len(self.buf) < 6 + n + 2:
                return out
            frame = bytes(self.buf[:6 + n + 2])
            if struct.unpack("<H", frame[-2:])[0] != ref.crc16(frame[2:6 + n]):
                self.bad += 1
                del self.buf[:1]
                continue
            del self.buf[:6 + n + 2]
            out.append(struct.unpack("<HBBHH", frame[6:6 + n]))  # setpoint_id, machine_idx, var, value, ttl_s


class FakeStm32:
    """One node's STM32, played by the simulator: tick() -> the second's telemetry frame,
    on_rx(bytes from the ESP32) -> ack frames. No I/O here (tested in firmware/tests/host)."""

    def __init__(self, site: str, t0: int, seed: int | None = None, demo_plan: bool = False):
        self.kid, self.ftype, self.machines = NODE[site]
        self.t = t0
        self.plant = PlantSim(None, random.Random(seed), t0, plan=DEMO_PLAN if demo_plan else None, warm=True)
        self.reader = SetpointReader()
        self.seq = 0
        self.t_ms = 0
        self.log: list[str] = []

    @property
    def mode(self) -> str:
        return self.plant.stm[self.kid].mode

    def _next_seq(self) -> int:
        s, self.seq = self.seq, (self.seq + 1) & 0xFF
        return s

    def tick(self) -> bytes:
        self.t += 1
        self.t_ms = (self.t_ms + 1000) & 0xFFFFFFFF
        self.plant.advance(self.t)
        sample = self.plant.samples[-1]
        values = {m: sample[m] for m in self.machines if m in sample}
        values["heartbeat"] = {"mode": self.mode}
        return ref.encode(self.ftype, values, seq=self._next_seq(), t_ms=self.t_ms)

    def on_rx(self, data: bytes) -> list[bytes]:
        acks = []
        for sid, idx, var, value, ttl in self.reader.feed(data):
            machine = self.machines[idx] if idx < len(self.machines) else None
            bad = var != 1 or machine is None or value == 0xFFFF  # like control.c: status 3, timer untouched
            status, applied = (3, None) if bad else self.plant.setpoint(machine, value / 10000.0, self.t, ttl)
            acks.append(ack_frame(self._next_seq(), sid, status, applied))
            self.log.append(f"setpoint {machine} = {value / 10000:.4f} (id {sid}) -> ack {status}")
        return acks


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--site", choices=sorted(NODE), required=True)
    ap.add_argument("--port", help="serial port of the USB-serial adapter (COMx, /dev/ttyUSB0)")
    ap.add_argument("--stdout", action="store_true", help="print frames in hex instead (no hardware)")
    ap.add_argument("--seconds", type=int, default=0, help="stop after this many seconds (0 = forever)")
    ap.add_argument("--fast", action="store_true", help="with --stdout: do not wait 1 s between frames")
    ap.add_argument("--demo-plan", action="store_true",
                    help="feed the simulator's demo plan as built-in setpoints (no ESP32 / keeper needed)")
    ap.add_argument("--seed", type=int, default=None)
    a = ap.parse_args()
    if not a.port and not a.stdout:
        ap.error("--port or --stdout")
    stm = FakeStm32(a.site, int(time.time()), a.seed, a.demo_plan)
    ser = None
    if a.port:
        import serial  # pyserial (in the ESP-IDF Python env, or pip install pyserial)
        ser = serial.Serial(a.port, 115200, timeout=0)
    t0, n = time.monotonic(), 0
    while not a.seconds or n < a.seconds:
        frame = stm.tick()
        n += 1
        if ser:
            ser.write(frame)
            for ack in stm.on_rx(ser.read(4096)):
                ser.write(ack)
            for line in stm.log:
                print(line, flush=True)
            stm.log.clear()
            if n % 10 == 0:
                print(f"{n} frames sent, mode {stm.mode}, bad frames in {stm.reader.bad}", flush=True)
        else:
            print(frame.hex(), flush=True)
            if n % 5 == 0:
                print("--", flush=True)
        if ser or not a.fast:
            time.sleep(max(0.0, t0 + n - time.monotonic()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
