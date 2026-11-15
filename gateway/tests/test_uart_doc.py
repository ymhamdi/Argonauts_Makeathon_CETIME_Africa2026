"""docs/uart.md (proposal): the example frames decode with the field tables, the CRCs
are right, and the telemetry field order follows docs/variables.md / site.json."""
import json
import re
import struct
from pathlib import Path

from argosec.siteconfig import CONTRACT_DIR, check_values, load_site, machine_index, site_index

DOC = (Path(__file__).resolve().parents[2] / "docs" / "uart.md").read_text(encoding="utf-8")
DEP = load_site(CONTRACT_DIR / "site.example.json")
CTYPE = {"uint8": "B", "uint16": "H", "int16": "h", "uint32": "I"}
MISSING = {"H": 0xFFFF, "h": -0x8000}
FRAMES = {"node1": 0x10, "node2": 0x11, "setpoint": 0x20, "ack": 0x21}
SECTIONS = {"node1": "Telemetry node 1", "node2": "Telemetry node 2", "setpoint": "Setpoint (type",
            "ack": "Setpoint ack"}


def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def table(name):
    start = DOC.index("### " + SECTIONS[name])
    end = DOC.index("```", start)
    rows = re.findall(r"^\| \d+ \| `(\w+)` \| `(\w+)` \| ([^|]+) \| [^|]+ \| ([^|]+) \|", DOC[start:end], re.M)
    return [(f, CTYPE[t], s.strip(), target.strip()) for f, t, s, target in rows]


def block(kind, name):
    return re.search(rf"```{kind} {name}\n(.*?)\n```", DOC, re.S).group(1)


def decode(name):
    frame = bytes.fromhex(block("text", name))
    assert frame[:2] == b"\xA5\x5A" and frame[2] == 1 and frame[3] == FRAMES[name]
    n = frame[5]
    payload, crc = frame[6:6 + n], frame[6 + n:]
    assert len(crc) == 2 and struct.unpack("<H", crc)[0] == crc16(frame[2:6 + n]), name
    rows = table(name)
    fmt = "<" + "".join(c for _, c, _, _ in rows)
    assert struct.calcsize(fmt) == n, name
    return rows, struct.unpack(fmt, payload)


def scaled(raw, c, scale):
    if c in MISSING and raw == MISSING[c]:
        return None
    if scale in ("1", "–", "bit0"):
        return raw
    return round(raw * float(scale), 6)


def test_crc_check_value():
    assert crc16(b"123456789") == 0x29B1 and "0x29B1" in DOC


def test_telemetry_frames_decode_to_valid_readings_in_contract_order():
    idx, sites = machine_index(DEP), site_index(DEP)
    for name, site in (("node1", "site1"), ("node2", "site2")):
        rows, raw = decode(name)
        got: dict = {}
        for (field, c, scale, target), r in zip(rows, raw):
            m = re.match(r"`(\w+)\.(\w+)`", target)
            if not m:
                continue                        # t_ms, reserved flags
            mach, var = m.groups()
            assert var == field or (scale == "bit0" and field == "flags"), (name, field, target)
            got.setdefault(mach, {})[var] = bool(r & 1) if scale == "bit0" else scaled(r, c, scale)
        assert got == json.loads(block("json", name)), name
        # field order = machines in site.json order, variables in their type's order
        # (bool variables are bits of `flags`, which comes first; one field per physical
        # sensor: a shared variable has no field of its own, an optional one may have none)
        order = [(m["id"], v) for m in sites[site]["machines"]
                 for v, spec in idx[m["id"]]["var_specs"].items() if spec["unit"] != "bool"]
        flat = [(mm, v) for (f, _, _, t) in rows if f != "flags" and (mm_v := re.match(r"`(\w+)\.(\w+)`", t))
                for mm, v in [mm_v.groups()]]
        assert flat == [x for x in order if x in flat], name
        for mach, var in set(order) - set(flat):
            spec = idx[mach]["var_specs"][var]
            assert spec.get("shared") or spec.get("optional"), (name, mach, var)
        for mach, vals in got.items():
            assert check_values(idx[mach]["var_specs"], vals) is None, mach


def test_setpoint_and_ack_frames():
    for name in ("setpoint", "ack"):
        rows, raw = decode(name)
        got = {f: scaled(r, c, s) for (f, c, s, _), r in zip(rows, raw)}
        assert got == json.loads(block("json", name)), name


def test_one_flow_field_per_physical_flowmeter():
    """2 flowmeters (pipe_12 ends): node 1 carries meter_out_1.flow only (pump_1.flow_rate
    is the same sensor), node 2 meter_in_2.flow only (pump_2 has none)."""
    for name, meter in (("node1", "meter_out_1"), ("node2", "meter_in_2")):
        targets = [t for _, _, _, t in table(name)]
        flows = [t for t in targets if re.match(r"`\w+\.(flow|flow_rate)`", t)]
        assert len(flows) == 1 and flows[0].startswith(f"`{meter}.flow`"), (name, flows)
