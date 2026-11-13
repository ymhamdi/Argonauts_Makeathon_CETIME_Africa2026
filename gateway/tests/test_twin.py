"""Digital twin (site3): divergence alerts, and simulated data kept out of real records."""
import json

from argogw.service import Gateway
from argogw.twin import TwinMonitor
from gwfakes import DEP, T0, FakeAnchor, FakeGraph, tsubj


def alerts(pubs):
    return [(s, json.loads(p)) for s, p in pubs if s.endswith(".alert")]


def send(gw, devices, kid, machine, t, values):
    return gw.on_message(tsubj(machine), devices.env(kid, machine, t, values), now=t)


def test_divergence_raised_once_on_both_sites_then_cleared(settings, devices):
    gw = Gateway(settings, FakeAnchor(), FakeGraph(), now=T0)
    assert alerts(send(gw, devices, "esp32-01", "heater_1", T0, {"T_out": 55.0, "P_el": 300.0})) == []
    assert alerts(send(gw, devices, "esp32-03", "twin_heater_1", T0 + 1, {"T_out": 56.5, "P_el": 310.0})) == []

    got = alerts(send(gw, devices, "esp32-03", "twin_heater_1", T0 + 5, {"T_out": 58.3, "P_el": 310.0}))
    assert [s for s, _ in got] == ["argonauts.site1.alert", "argonauts.site3.alert"]
    a = got[0][1]
    assert a == {**a, "type": "twin_divergence", "state": "raised", "severity": "warning", "site": "site1",
                 "machine": "heater_1", "twin_site": "site3", "twin": "twin_heater_1", "variable": "T_out",
                 "unit": "degC", "measured": 55.0, "simulated": 58.3, "diff": 3.3, "threshold": 2.0}

    # still diverging: no repeated alert every 5 s
    assert alerts(send(gw, devices, "esp32-03", "twin_heater_1", T0 + 10, {"T_out": 58.5, "P_el": 310.0})) == []
    # the measured side catches up: cleared
    got = alerts(send(gw, devices, "esp32-01", "heater_1", T0 + 12, {"T_out": 57.9, "P_el": 300.0}))
    assert [a["state"] for _, a in got] == ["cleared", "cleared"]


def test_power_and_flow_thresholds():
    tm = TwinMonitor(DEP)
    tm.observe("heater_1", {"P_el": 300.0}, 0, 0)
    assert tm.observe("twin_heater_1", {"P_el": 324.0}, 1000, 1000) == []              # 24 W <= 25 W
    assert tm.observe("twin_heater_1", {"P_el": 326.0}, 2000, 2000)[0]["unit"] == "W"  # 26 W > 25 W
    tm.observe("meter_in_2", {"flow": 1.2}, 0, 0)
    a = tm.observe("meter_in_3", {"flow": 1.6}, 3000, 3000)
    assert a and a[0]["machine"] == "meter_in_2" and a[0]["threshold"] == 0.3


def test_stale_values_are_not_compared():
    tm = TwinMonitor(DEP, freshness_s=15)
    tm.observe("heater_1", {"T_out": 55.0}, 0, 0)
    assert tm.observe("twin_heater_1", {"T_out": 70.0}, 16_000, 16_000) == []  # measured value is 16 s old
    assert tm.observe("heater_1", {"T_out": 55.0}, 17_000, 17_000)[0]["state"] == "raised"


def test_unrelated_machines_ignored():
    tm = TwinMonitor(DEP)
    assert tm.observe("pump_1", {"flow": 9.0}, 0, 0) == []
    assert tm.observe("twin_heater_1", {"T_cold_out": 99.0}, 0, 0) == []


def test_twin_data_never_reaches_real_records_or_settlements(settings, devices):
    """End to end: a full period with the twin diverging wildly changes nothing real."""
    anchor = FakeAnchor()
    gw = Gateway(settings, anchor, FakeGraph(), now=T0)
    for i in range(0, 60, 5):
        t = T0 + i
        send(gw, devices, "esp32-01", "heater_1", t, {"T_out": 55.0, "P_el": 300.0})
        send(gw, devices, "esp32-03", "twin_heater_1", t, {"T_out": 99.0, "P_el": 9999.0})
    pubs = gw.tick(T0 + 66)
    recs = [json.loads(p)["record"] for s, p in pubs if s.endswith(".record")]
    assert [r["machine"] for r in recs] == ["heater_1"] and recs[0]["max"]["T_out"] == 55.0
    assert gw.store.db.execute("SELECT COUNT(*) FROM records WHERE machine NOT IN "
                               "(SELECT machine FROM readings WHERE source='measured')").fetchone()[0] == 0
    gw.outbox_step(T0 + 67)
    batches = [json.loads(m) for m in anchor.messages if json.loads(m)["type"] == "batch"]
    assert [b["site"] for b in batches] == ["site1"]


def test_simulated_twin_stays_within_thresholds_unless_offset():
    """The dev-mode simulator: twin follows the plant, --twin-offset 4 raises an alert."""
    import random
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "security" / "tools"))
    import sim_nodes

    def raised(offset):
        tm, rng, out = TwinMonitor(DEP), random.Random(3), []
        for i in range(60):
            v = sim_nodes.plant_values(T0 + 5 * i, rng, twin_offset=offset)
            ts = int((T0 + 5 * i) * 1000)
            for m in ("heater_1", "twin_heater_1", "chiller_1", "twin_chiller_1", "meter_in_2", "meter_in_3"):
                out += tm.observe(m, v[m], ts, ts)
        return [(a["twin"], a["variable"]) for a in out if a["state"] == "raised"]
    assert raised(0.0) == []
    assert raised(4.0) == [("twin_heater_1", "T_out")]
