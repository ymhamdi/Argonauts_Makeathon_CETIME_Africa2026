#!/usr/bin/env python3
"""firmware/tools/fake_stm32.py is what the real ESP32 is fed during bring-up, so it is held to
the same references as the firmware:

1. its setpoint parser and ack builder reproduce the docs/uart.md section 5 example frames, and
   the parser survives noise, frames split across reads, other frame types and bad CRCs;
2. 10 simulated minutes per node: every frame decodes with the gateway's reference decoder;
   the C 5 s window (host_window = window.c, what the board signs) gives values the gateway
   accepts (argosec.siteconfig.check_values) that match the simulator's own window
   (sim_nodes.PlantSim.window) to frame resolution, and the heartbeat mode of the frames;
3. the setpoint loop: boot_safe until the first setpoint, remote while setpoints come,
   local_fallback 60 s after the last valid one (or after a shorter frame ttl_s), status 3 for a
   non-actuator or a missing value (timer untouched), status 1 when clipped.

    python firmware/tests/host/check_fake_stm32.py path/to/host_window
"""
from __future__ import annotations

import json
import struct
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [str(ROOT / "firmware" / "tools"), str(HERE)]
import fake_stm32 as fs  # noqa: E402
import check_window as cw  # noqa: E402  (the gateway's reference codec, IDX)
from argosec.siteconfig import check_heartbeat_values, check_values  # noqa: E402

ref = cw.ref
T0 = 1_800_000_000
# frame resolution (docs/uart.md section 3) + print precision; Q_* are recomputed from 0.01 K meter values
TOL = {"P_heater": 0.11, "P_peltier": 0.11, "Q_drive": 2.0, "Q_cold": 2.0}
NOT_IN_FRAME = {"P_pump"}  # optional, estimated, no v4 field (docs/uart.md section 7)
fails: list[str] = []


def check(cond: bool, what: str) -> None:
    if not cond:
        fails.append(what)


def setpoint_frame(sid: int, idx: int, value_raw: int, ttl: int = 60, var: int = 1, seq: int = 0) -> bytes:
    body = bytes([1, 0x20, seq, 8]) + struct.pack("<HBBHH", sid, idx, var, value_raw, ttl)
    return b"\xA5\x5A" + body + struct.pack("<H", ref.crc16(body))


def ack(frame: bytes) -> tuple[int, int, int | None]:
    assert frame[:2] == b"\xA5\x5A" and frame[3] == 0x21 and frame[5] == 5
    assert struct.unpack("<H", frame[-2:])[0] == ref.crc16(frame[2:11])
    sid, status, raw = struct.unpack("<HBH", frame[6:11])
    return sid, status, None if raw == 0xFFFF else raw


def frame_mode(frame: bytes) -> str:
    return ref.decode(frame)["heartbeat"]["mode"]


def doc_vectors() -> None:
    doc_sp, doc_ack = ref.doc_frame("setpoint"), ref.doc_frame("ack")
    check(fs.SetpointReader().feed(doc_sp) == [(7, 2, 1, 7500, 60)], "doc setpoint frame not parsed")
    check(fs.ack_frame(doc_ack[4], 7, 1, 0.6) == doc_ack, "ack_frame does not reproduce the doc ack")
    r = fs.SetpointReader()
    telemetry = ref.doc_frame("node1a")
    bad_crc = bytearray(setpoint_frame(9, 0, 5000))
    bad_crc[-1] ^= 0xFF
    stream = b"\x00\xA5\xA5\x5A" + telemetry + bytes(bad_crc) + doc_sp + setpoint_frame(8, 0, 10000)
    got = []
    for i in range(0, len(stream), 3):  # split in 3-byte reads
        got += r.feed(stream[i:i + 3])
    check(got == [(7, 2, 1, 7500, 60), (8, 0, 1, 10000, 60)], f"noisy stream parsed as {got}")
    check(r.bad >= 2, "telemetry / bad-CRC frames not counted as bad")


def windows(exe: str, site: str) -> None:
    stm = fs.FakeStm32(site, T0, seed=3, demo_plan=True)
    lines, sim_w, modes = [], [], []
    for i in range(1, 601):
        frame = stm.tick()
        try:
            ref.decode(frame)
        except ref.FrameError as e:
            fails.append(f"{site} frame {i} rejected by the reference decoder: {e}")
        lines.append(frame.hex())
        if i % 5 == 0:
            lines.append("--")
            sim_w.append(stm.plant.window(stm.t))
            modes.append(stm.mode)
    out = subprocess.run([exe], input="\n".join(lines) + "\n", capture_output=True, text=True,
                         check=True).stdout.splitlines()
    check(len(out) == len(sim_w) == 120, f"{site}: {len(out)} windows rendered, 120 expected")
    worst: dict[str, float] = {}
    for k, (row, sw, mode) in enumerate(zip(out, sim_w, modes)):
        signed = json.loads(row)
        check(signed.get("heartbeat") == {"mode": mode}, f"{site} window {k}: heartbeat {signed.get('heartbeat')}")
        for mach, vals in signed.items():
            why = check_heartbeat_values(vals) if mach == "heartbeat" else check_values(cw.IDX[mach]["var_specs"], vals)
            check(not why, f"{site} window {k}: gateway rejects {mach}: {why}")
            if mach == "heartbeat":
                continue
            check(set(sw[mach]) - set(vals) <= NOT_IN_FRAME, f"{site} {mach}: missing {set(sw[mach]) - set(vals)}")
            for var, v in vals.items():
                s = sw[mach].get(var)
                if isinstance(v, (bool, type(None))) or isinstance(s, (bool, type(None))):
                    check(v == s, f"{site} window {k} {mach}.{var}: {v!r} vs simulator {s!r}")
                    continue
                d = abs(v - s)
                worst[f"{mach}.{var}"] = max(worst.get(f"{mach}.{var}", 0.0), d)
                check(d <= TOL.get(var, 0.011), f"{site} window {k} {mach}.{var}: {v} vs simulator {s}")
    print(f"  {site} largest |board - simulator|: " + ", ".join(f"{k} {v:.3g}" for k, v in sorted(worst.items(), key=lambda kv: -kv[1])[:4]))


def setpoint_loop() -> None:
    stm = fs.FakeStm32("site1", T0, seed=5, demo_plan=False)
    for _ in range(5):
        check(frame_mode(stm.tick()) == "boot_safe", "not boot_safe before the first setpoint")
    acks = [ack(a) for a in stm.on_rx(setpoint_frame(1, 0, 7200) + setpoint_frame(2, 2, 6000))]
    check(acks == [(1, 0, 7200), (2, 0, 6000)], f"setpoint acks {acks}")
    check(frame_mode(stm.tick()) == "remote", "not remote after a valid setpoint")
    check(stm.plant.samples[-1]["heater_1"]["duty"] == 0.72, "heater duty not applied")
    for k in range(6):  # keep-alive every 10 s, like the keeper
        for _ in range(10):
            check(frame_mode(stm.tick()) == "remote", "fell out of remote during keep-alives")
        stm.on_rx(setpoint_frame(10 + k, 0, 7200))
    acks = [ack(a) for a in stm.on_rx(setpoint_frame(30, 1, 5000) + setpoint_frame(31, 0, 0xFFFF)
                                       + setpoint_frame(32, 0, 5000, var=2) + setpoint_frame(33, 9, 5000))]
    check(acks == [(30, 3, None), (31, 3, None), (32, 3, None), (33, 3, None)], f"status-3 acks {acks}")
    modes = [frame_mode(stm.tick()) for _ in range(61)]  # status-3 frames do not restart the timer
    check(modes[58] == "remote" and modes[-1] == "local_fallback",
          f"fallback timing: mode at +59 s {modes[58]}, +61 s {modes[-1]}")
    for _ in range(3):
        stm.tick()
    # local_fallback = the thermostat of docs/uart.md 5.2 (rig_model.FALLBACK / FALLBACK_BANDS, as control.c)
    from rig_model import FALLBACK, FALLBACK_BANDS
    duty, t_top = stm.plant.samples[-1]["heater_1"]["duty"], stm.plant.samples[-1]["tank_hot_1"]["T_top"]
    lo, hi = FALLBACK_BANDS["heater"]
    check(duty in (0.0, FALLBACK["heater"]) and not (t_top >= hi + 0.5 and duty) and not (t_top <= lo - 0.5 and not duty),
          f"local_fallback heater duty {duty} at T_top {t_top:.2f} is not the thermostat's")
    sid, status, raw = ack(stm.on_rx(setpoint_frame(40, 0, 10000, ttl=20))[0])
    check(status in (0, 1) and frame_mode(stm.tick()) == "remote", "no return to remote")
    modes = [frame_mode(stm.tick()) for _ in range(21)]
    check(modes[17] == "remote" and modes[-1] == "local_fallback", "frame ttl_s 20 not honoured")


def section(name: str, fn, *args) -> None:
    before = len(fails)
    fn(*args)
    new = fails[before:]
    print(f"{'PASS' if not new else 'FAIL'} {name}" + (f" ({len(new)} failures)" if new else ""))
    for f in new[:5]:
        print("   ", f)


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    exe = str(Path(sys.argv[1]).resolve())
    section("doc frames and noisy stream", doc_vectors)
    for site in ("site1", "site2"):
        section(f"{site} frames -> C window -> gateway checks, vs the simulator", windows, exe, site)
    section("setpoint loop: modes, fallback at 60 s, status 3, ttl_s", setpoint_loop)
    print("check_fake_stm32:", "OK" if not fails else f"{len(fails)} failures")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
