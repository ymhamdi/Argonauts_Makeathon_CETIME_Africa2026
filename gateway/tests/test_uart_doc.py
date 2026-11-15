"""docs/uart.md: the example frames decode with the field tables, the CRCs are right,
the telemetry field order and 5 s column follow docs/variables.md / site.json, and the
decisions of section 7 (link, Q_cold, window, setpoints / mode) match the contract."""
import json
import re
import struct
from pathlib import Path

from argosec.siteconfig import (CONTRACT_DIR, CONTROL_MODES, check_heartbeat_values, check_values, load_site,
                                machine_index, site_index)
from argosec.window import window_estimates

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


def agg_column(name):
    """(field, maps-to, 5 s value) of a telemetry table."""
    start = DOC.index("### " + SECTIONS[name])
    end = DOC.index("```", start)
    return re.findall(r"^\| \d+ \| `(\w+)` \| `\w+` \| [^|]+ \| [^|]+ \| ([^|]+) \| ([^|]+) \|$",
                      DOC[start:end], re.M)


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
            if field == "mode":                 # the node's control mode -> every heartbeat
                got["heartbeat"] = {"mode": CONTROL_MODES[r]}
                continue
            m = re.match(r"`(\w+)\.(\w+)`", target)
            if not m:
                continue                        # t_ms, reserved flags
            mach, var = m.groups()
            assert var == field or (scale == "bit0" and field == "flags"), (name, field, target)
            got.setdefault(mach, {})[var] = bool(r & 1) if scale == "bit0" else scaled(r, c, scale)
        assert got == json.loads(block("json", name)), name
        # field order = machines in site.json order, variables in their type's order
        # (bool variables are bits of `flags`, which comes first; one field per physical
        # sensor: a shared variable has no field of its own, an optional one may have none,
        # and what the ESP32 computes itself (agg formula) is never in a frame)
        order = [(m["id"], v) for m in sites[site]["machines"]
                 for v, spec in idx[m["id"]]["var_specs"].items() if spec["unit"] != "bool"]
        flat = [(mm, v) for (f, _, _, t) in rows if f != "flags" and (mm_v := re.match(r"`(\w+)\.(\w+)`", t))
                for mm, v in [mm_v.groups()]]
        assert flat == [x for x in order if x in flat], name
        for mach, var in set(order) - set(flat):
            spec = idx[mach]["var_specs"][var]
            assert spec.get("shared") or spec.get("optional") or spec["agg"] == "formula", (name, mach, var)
        assert not [x for x in flat if idx[x[0]]["var_specs"][x[1]]["agg"] == "formula"], name
        for mach, vals in got.items():
            why = check_heartbeat_values(vals) if mach == "heartbeat" else check_values(idx[mach]["var_specs"], vals)
            assert why is None, mach


def test_setpoint_and_ack_frames():
    for name in ("setpoint", "ack"):
        rows, raw = decode(name)
        got = {f: scaled(r, c, s) for (f, c, s, _), r in zip(rows, raw)}
        assert got == json.loads(block("json", name)), name
    assert json.loads(block("json", "setpoint"))["ttl_s"] == DEP["control"]["setpoint_timeout_s"] == 60


def test_5s_column_is_the_contract_agg():
    """mean for temperatures/powers/flows, last for duty, any for cutoff_tripped (site.json agg)."""
    idx = machine_index(DEP)
    for name in ("node1", "node2"):
        assert len(agg_column(name)) >= 13, name
        for field, target, agg in agg_column(name):
            m = re.match(r"`(\w+)\.(\w+)`", target)
            if m:
                assert agg.strip() == idx[m.group(1)]["var_specs"][m.group(2)]["agg"], (name, field)
            elif field == "mode":
                assert agg.strip() == "last"
            elif field == "flags" and "cutoff_tripped" in target:
                assert agg.strip() == idx["heater_1"]["var_specs"]["cutoff_tripped"]["agg"] == "any"
            else:
                assert agg.strip() == "–", (name, field)


def test_q_cold_worked_example_is_what_the_esp32_computes():
    """Section 4.3: node 2's example frame -> the chiller_1 values the ESP32 signs."""
    window = json.loads(block("json", "node2"))
    est = window_estimates("chiller_1", machine_index(DEP), window)
    signed = json.loads(re.search(r"signed as\n`(\{.*?\})`", DOC).group(1))
    assert signed == {**window["chiller_1"], **{k: round(v, 1) for k, v in est.items()}}


def test_control_mode_codes_and_boot_safe_duties():
    rows = re.findall(r"^\| `(\d)` \| `(\w+)` \| [^|]+ \| ([^|]+) \|$", DOC, re.M)
    assert [(int(c), m) for c, m, _ in rows] == list(enumerate(CONTROL_MODES))
    boot = dict((m, a) for _, m, a in rows)["boot_safe"]
    p = machine_index(DEP)
    assert (f"heater {p['heater_1']['params']['duty_boot_safe']}, pumps {p['pump_1']['params']['duty_boot_safe']}, "
            f"Peltier {p['chiller_1']['params']['duty_boot_safe']}") in boot
    c = DEP["control"]
    assert f"every {c['setpoint_keepalive_s']} s" in DOC and f"**{c['setpoint_timeout_s']} s**" in DOC


def test_link_and_section_7_decided():
    for s in ("**115200 baud, 8N1**", "USART1: PA9 = TX, PA10 = RX", "UART2: GPIO16 = RX, GPIO17 = TX",
              "common ground", "no level shifter", "one telemetry frame per second"):
        assert s in DOC, s
    assert "## 7. Decided (2026-11-15, decided by Mayssam, Haffouz to confirm on hardware)" in DOC
    assert "to confirm with Haffouz**" not in DOC and "PROPOSAL" not in DOC


def test_one_flow_field_per_physical_flowmeter():
    """2 flowmeters (pipe_12 ends): node 1 carries meter_out_1.flow only (pump_1.flow_rate
    is the same sensor), node 2 meter_in_2.flow only (pump_2 has none)."""
    for name, meter in (("node1", "meter_out_1"), ("node2", "meter_in_2")):
        targets = [t for _, _, _, t in table(name)]
        flows = [t for t in targets if re.match(r"`\w+\.(flow|flow_rate)`", t)]
        assert len(flows) == 1 and flows[0].startswith(f"`{meter}.flow`"), (name, flows)
