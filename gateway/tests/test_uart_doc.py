"""docs/uart.md (contract v4): a reference codec for the STM32 -> ESP32 telemetry frames,
built from the doc's own field tables. Every example frame decodes to valid readings in
contract order (CRC, `present` bitmask, scales, missing markers), re-encodes to the same
bytes, and the v3 telemetry types (0x10/0x11) are rejected. Also: the 5 s column, the
setpoint/ack frames, Q_cold worked example, control modes and interlock tables."""
import json
import re
import struct
import sys
from pathlib import Path

import pytest

from argosec.siteconfig import (CONTRACT_DIR, CONTROL_MODES, check_heartbeat_values, check_values, load_site,
                                machine_index, site_index)
from argosec.window import window_estimates

ROOT = Path(__file__).resolve().parents[2]
DOC = (ROOT / "docs" / "uart.md").read_text(encoding="utf-8")
DEP = load_site(CONTRACT_DIR / "site.example.json")
IDX = machine_index(DEP)
CTYPE = {"uint8": "B", "uint16": "H", "int16": "h", "uint32": "I"}
MISSING = {"H": 0xFFFF, "h": -0x8000}
TELEMETRY = {0x12: ("Telemetry node 1", "site1"), 0x13: ("Telemetry node 2", "site2")}
V3_TYPES = (0x10, 0x11)
EXAMPLES = {"node1a": 0x12, "node1b": 0x12, "node2a": 0x13, "node2b": 0x13}
SECTIONS = {"setpoint": ("Setpoint (type", 0x20), "ack": ("Setpoint ack", 0x21)}


class FrameError(ValueError):
    pass


def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def _section(title):
    start = DOC.index("### " + title)
    return DOC[start:DOC.index("```", start)]


def table(title):
    """[(field, struct code, scale, maps-to)] of a telemetry table."""
    rows = re.findall(r"^\| \d+ \| `(\w+)` \| `(\w+)` \| ([^|]+) \| [^|]+ \| ([^|]+) \|", _section(title), re.M)
    return [(f, CTYPE[c], s.strip(), target.strip()) for f, c, s, target in rows]


def present_bits(title):
    """machine.variable -> bit of the `present` byte (optional sensors fitted)."""
    row = next((t for f, _, _, t in table(title) if f == "present"), "")
    return {f"{m}.{v}": int(b) for b, m, v in re.findall(r"bit(\d) `(\w+)\.(\w+)`", row)}


def block(kind, name):
    return re.search(rf"```{kind} {name}\n(.*?)\n```", DOC, re.S).group(1)


# ----------------------------------------------------------------------------- reference codec
def decode(frame: bytes) -> dict:
    """A telemetry frame -> {machine: {variable: value}, "heartbeat": {"mode": ...}}, one
    sample as the ESP32 reads it. FrameError on SOF / version / type / length / CRC."""
    if frame[:2] != b"\xA5\x5A" or len(frame) < 8 or frame[2] != 1:
        raise FrameError("bad SOF or version")
    ftype, n = frame[3], frame[5]
    if ftype in V3_TYPES:
        raise FrameError(f"type 0x{ftype:02X} is a v3 telemetry layout: rejected")
    if ftype not in TELEMETRY:
        raise FrameError(f"unknown type 0x{ftype:02X}")
    payload, crc = frame[6:6 + n], frame[6 + n:]
    if len(crc) != 2 or struct.unpack("<H", crc)[0] != crc16(frame[2:6 + n]):
        raise FrameError("bad CRC")
    title = TELEMETRY[ftype][0]
    rows = table(title)
    fmt = "<" + "".join(c for _, c, _, _ in rows)
    if struct.calcsize(fmt) != n:
        raise FrameError("bad length")
    raw = struct.unpack(fmt, payload)
    present = next((r for (f, *_), r in zip(rows, raw) if f == "present"), 0)
    bits = present_bits(title)
    out: dict = {}
    for (field, c, scale, target), r in zip(rows, raw):
        if field == "mode":
            out["heartbeat"] = {"mode": CONTROL_MODES[r]}
            continue
        m = re.match(r"`(\w+)\.(\w+)`", target)
        if field in ("t_ms", "present") or not m:
            continue                                   # frame time, bitmask, reserved flags
        mach, var = m.groups()
        if field == "flags":
            out.setdefault(mach, {})[var] = bool(r & 1)
            continue
        if f"{mach}.{var}" in bits and not present & (1 << bits[f"{mach}.{var}"]):
            continue                                   # optional sensor not fitted: absent
        out.setdefault(mach, {})[var] = None if c in MISSING and r == MISSING[c] else round(r * float(scale), 6)
    return out


def encode(ftype: int, values: dict, seq: int, t_ms: int = 123456) -> bytes:
    """The STM32 side: one sample -> frame (missing or unfitted values = the missing marker)."""
    title = TELEMETRY[ftype][0]
    rows = table(title)
    present = sum(1 << b for ref, b in present_bits(title).items()
                  if ref.split(".")[1] in values.get(ref.split(".")[0], {}))
    raw = []
    for field, c, scale, target in rows:
        m = re.match(r"`(\w+)\.(\w+)`", target)
        if field == "t_ms":
            raw.append(t_ms)
        elif field == "mode":
            raw.append(CONTROL_MODES.index(values["heartbeat"]["mode"]))
        elif field == "present":
            raw.append(present)
        elif field == "flags":
            raw.append(int(bool(m and values.get(m.group(1), {}).get(m.group(2)))))
        else:
            v = values.get(m.group(1), {}).get(m.group(2))
            raw.append(MISSING[c] if v is None else round(v / float(scale)))
    payload = struct.pack("<" + "".join(c for _, c, _, _ in rows), *raw)
    body = bytes([1, ftype, seq, len(payload)]) + payload
    return b"\xA5\x5A" + body + struct.pack("<H", crc16(body))


def doc_frame(name) -> bytes:
    return bytes.fromhex(block("text", name))


# ----------------------------------------------------------------------------- tests
def test_crc_check_value():
    assert crc16(b"123456789") == 0x29B1 and "0x29B1" in DOC


@pytest.mark.parametrize("name", sorted(EXAMPLES))
def test_example_frames_decode_to_the_doc_json_and_valid_readings(name):
    frame = doc_frame(name)
    assert frame[3] == EXAMPLES[name]
    got = decode(frame)
    assert got == json.loads(block("json", name)), name
    for mach, vals in got.items():
        why = check_heartbeat_values(vals) if mach == "heartbeat" else check_values(IDX[mach]["var_specs"], vals)
        assert why is None, (name, mach, why)


@pytest.mark.parametrize("name", sorted(EXAMPLES))
def test_encode_reproduces_every_example_frame(name):
    frame = doc_frame(name)
    assert encode(frame[3], json.loads(block("json", name)), seq=frame[4]) == frame


def test_v3_types_and_bad_crc_are_rejected():
    good = doc_frame("node1a")
    for v3 in V3_TYPES:
        bad = bytearray(good)
        bad[3] = v3
        bad[-2:] = struct.pack("<H", crc16(bytes(bad[2:-2])))     # even with a correct CRC
        with pytest.raises(FrameError, match="v3"):
            decode(bytes(bad))
    with pytest.raises(FrameError, match="CRC"):
        decode(good[:-1] + bytes([good[-1] ^ 0xFF]))
    assert "`10`/`11` (v3 telemetry) are **rejected**" in DOC


def test_present_bitmask_absent_vs_null():
    """Bit clear = sensor not fitted (variable absent); bit set + missing marker = null."""
    v = json.loads(block("json", "node1a"))
    v["pump_1"]["vib_rms"] = None
    del v["teg_1"]
    got = decode(encode(0x12, v, seq=1))
    assert got["pump_1"] == {"duty": 0.6, "vib_rms": None} and "teg_1" not in got
    assert present_bits("Telemetry node 1") == {"pump_1.vib_rms": 0, "teg_1.V_teg": 1}


def test_field_order_follows_the_contract_one_field_per_sensor():
    """Machines in site.json order, variables in their type's order; bool -> flags. A
    variable without a field is shared, optional or computed by the ESP32 (agg formula)."""
    sites = site_index(DEP)
    for title, site in TELEMETRY.values():
        flat = [tuple(m.groups()) for f, _, _, t in table(title)
                if f not in ("flags", "present") and (m := re.match(r"`(\w+)\.(\w+)`", t))]
        order = [(m["id"], v) for m in sites[site]["machines"]
                 for v, spec in IDX[m["id"]]["var_specs"].items() if spec["unit"] != "bool"]
        assert flat == [x for x in order if x in flat], title
        for mach, var in set(order) - set(flat):
            spec = IDX[mach]["var_specs"][var]
            assert spec.get("shared") or spec.get("optional") or spec["agg"] == "formula", (title, mach, var)
        assert not [x for x in flat if IDX[x[0]]["var_specs"][x[1]]["agg"] == "formula"], title
    assert ("chiller_1", "T_drive") not in [tuple(m.groups()) for *_, t in table("Telemetry node 2")
                                            if (m := re.match(r"`(\w+)\.(\w+)`", t))]


def test_one_flow_field_per_physical_flowmeter():
    for title, meter in (("Telemetry node 1", "meter_out_1"), ("Telemetry node 2", "meter_in_2")):
        flows = [t for *_, t in table(title) if re.match(r"`\w+\.(flow|flow_rate)`", t)]
        assert len(flows) == 1 and flows[0].startswith(f"`{meter}.flow`"), (title, flows)


def test_5s_column_is_the_contract_agg():
    for title, _ in TELEMETRY.values():
        rows = re.findall(r"^\| \d+ \| `(\w+)` \| `\w+` \| [^|]+ \| [^|]+ \| ([^|]+) \| ([^|]+) \|$",
                          _section(title), re.M)
        assert len(rows) >= 11, title
        for field, target, agg in rows:
            m = re.match(r"`(\w+)\.(\w+)`", target)
            if field == "mode":
                assert agg.strip() == "last"
            elif field == "flags" and "cutoff_tripped" in target:
                assert agg.strip() == IDX["heater_1"]["var_specs"]["cutoff_tripped"]["agg"] == "any"
            elif m and field != "present":
                assert agg.strip() == IDX[m.group(1)]["var_specs"][m.group(2)]["agg"], (title, field)
            else:
                assert agg.strip() == "–", (title, field)


def test_setpoint_and_ack_frames():
    for name, (title, ftype) in SECTIONS.items():
        frame = doc_frame(name)
        n = frame[5]
        assert frame[:2] == b"\xA5\x5A" and frame[3] == ftype
        assert struct.unpack("<H", frame[6 + n:])[0] == crc16(frame[2:6 + n])
        rows = re.findall(r"^\| \d+ \| `(\w+)` \| `(\w+)` \| ([^|]+) \| [^|]+ \| [^|]+ \|$", _section(title), re.M)
        vals = struct.unpack("<" + "".join(CTYPE[c] for _, c, _ in rows), frame[6:6 + n])
        got = {f: (v if s.strip() in ("1", "–") else round(v * float(s), 6)) for (f, _, s), v in zip(rows, vals)}
        assert got == json.loads(block("json", name)), name
    assert json.loads(block("json", "setpoint"))["ttl_s"] == DEP["control"]["setpoint_timeout_s"] == 60


def test_q_cold_worked_example_is_what_the_esp32_computes():
    window = json.loads(block("json", "node2a"))
    est = window_estimates("chiller_1", IDX, window)
    signed = json.loads(re.search(r"signed as\n`(\{.*?\})`", DOC).group(1))
    assert signed == {**window["chiller_1"], **{k: round(v, 1) for k, v in est.items()}}


def test_control_modes_schedules_and_interlocks_match_the_contract():
    rows = re.findall(r"^\| `(\d)` \| `(\w+)` \| [^|]+ \| ([^|]+) \|$", DOC, re.M)
    assert [(int(c), m) for c, m, _ in rows] == list(enumerate(CONTROL_MODES))
    acts = dict((m, a) for _, m, a in rows)
    p = IDX
    assert (f"heater {p['heater_1']['params']['duty_boot_safe']}, pumps {p['pump_1']['params']['duty_boot_safe']}, "
            f"Peltier {p['chiller_1']['params']['duty_boot_safe']}") in acts["boot_safe"]
    assert "heater 1.0 at T_top ≤ 50 °C, 0 from 53 °C; pumps 0.6; Peltier 0.5 from T_cold ≥ 12 °C, 0 at 10 °C" \
        in acts["local_fallback"]
    sys.path.insert(0, str(ROOT / "security" / "tools"))
    from rig_model import FALLBACK, FALLBACK_BANDS               # the simulated STM32 runs the same schedule
    assert FALLBACK == {"heater": 1.0, "pump": 0.6, "chiller": 0.5}
    assert FALLBACK_BANDS == {"heater": (50.0, 53.0), "chiller": (10.0, 12.0)}
    fw = (ROOT / "firmware" / "stm32" / "node" / "app" / "control.c").read_text(encoding="utf-8")
    for s in ("fallback_duty[CTL_MAIN] = 1.0", "fb_lo = 50.0", "fb_hi = 53.0",      # and so does the firmware
              "fallback_duty[CTL_MAIN] = 0.5", "fb_lo = 10.0", "fb_hi = 12.0", "fallback_duty[CTL_PUMP] = 0.6"):
        assert s in fw, s
    h, ch, tc = p["heater_1"]["params"], p["chiller_1"]["params"], p["tank_cold_1"]["params"]
    for s in (f"≥ **{h['T_clamp']:g} °C** (`T_clamp`) | ≤ **{h['T_clamp'] - 2:g} °C**",
              f"< **{ch['T_drive_min']:g} °C** (`T_drive_min`) | ≥ **{ch['T_drive_min'] + 1:g} °C**",
              f"≤ **{tc['T_min']:g} °C** (`T_min`) | ≥ **{tc['T_min'] + 1:g} °C**",
              "| `boot_safe` (`duty_boot_safe`) | 0 | 0.3 | 0 |",
              "| `local_fallback` (local thermostat) | 1.0 at `T_top` ≤ 50 °C, 0 from 53 °C | 0.6 | 0.5 from `T_cold` ≥ 12 °C, 0 at 10 °C |"):
        assert s in DOC, s
    c = DEP["control"]
    assert f"every {c['setpoint_keepalive_s']} s" in DOC and f"**{c['setpoint_timeout_s']} s**" in DOC


def test_link_and_section_7_decided():
    for s in ("**115200 baud, 8N1**", "USART1: PA9 = TX, PA10 = RX", "UART2: GPIO16 = RX, GPIO17 = TX",
              "common ground", "no level shifter", "one telemetry frame per second"):
        assert s in DOC, s
    assert "## 7. Decided (2026-11-15, decided by Mayssam, Haffouz to confirm on hardware)" in DOC
    assert "to confirm with Haffouz**" not in DOC and "PROPOSAL" not in DOC
