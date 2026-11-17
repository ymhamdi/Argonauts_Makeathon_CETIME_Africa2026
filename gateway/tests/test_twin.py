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
    hot = {"T_top": 55.0, "T_upper": 53.0, "T_lower": 51.0, "T_bot": 48.0}
    assert alerts(send(gw, devices, "esp32-01", "tank_hot_1", T0, hot)) == []
    assert alerts(send(gw, devices, "esp32-03", "twin_tank_hot_1", T0 + 1, {**hot, "T_top": 56.5})) == []

    got = alerts(send(gw, devices, "esp32-03", "twin_tank_hot_1", T0 + 5, {**hot, "T_top": 58.3}))
    assert [s for s, _ in got] == ["argonauts.site1.alert", "argonauts.site3.alert"]
    a = got[0][1]
    assert a == {**a, "type": "twin_divergence", "state": "raised", "severity": "warning", "site": "site1",
                 "machine": "tank_hot_1", "twin_site": "site3", "twin": "twin_tank_hot_1", "variable": "T_top",
                 "unit": "degC", "measured": 55.0, "simulated": 58.3, "diff": 3.3, "threshold": 2.0}

    # still diverging: no repeated alert every 5 s
    assert alerts(send(gw, devices, "esp32-03", "twin_tank_hot_1", T0 + 10, {**hot, "T_top": 58.5})) == []
    # the measured side catches up: cleared
    got = alerts(send(gw, devices, "esp32-01", "tank_hot_1", T0 + 12, {**hot, "T_top": 57.9}))
    assert [a["state"] for _, a in got] == ["cleared", "cleared"]


def test_power_flow_and_duty_thresholds():
    tm = TwinMonitor(DEP)
    tm.observe("heater_1", {"P_heater": 300.0, "duty": 0.9}, 0, 0)
    assert tm.observe("twin_heater_1", {"P_heater": 324.0}, 1000, 1000) == []              # 24 W <= 25 W
    assert tm.observe("twin_heater_1", {"P_heater": 326.0}, 2000, 2000)[0]["unit"] == "W"  # 26 W > 25 W
    a = tm.observe("twin_heater_1", {"duty": 0.75}, 2500, 2500)                             # 0.15 > 0.1
    assert [(x["variable"], x["unit"], x["threshold"]) for x in a] == [("duty", "ratio", 0.1)]
    tm.observe("meter_in_2", {"flow": 1.2}, 0, 0)
    a = tm.observe("meter_in_3", {"flow": 1.6}, 3000, 3000)
    assert a and a[0]["machine"] == "meter_in_2" and a[0]["threshold"] == 0.3


def test_bool_and_estimated_variables():
    """bool has no numeric threshold: never compared. Q_cold (estimated, W) is compared like P."""
    tm = TwinMonitor(DEP)
    tm.observe("heater_1", {"cutoff_tripped": False}, 0, 0)
    assert tm.observe("twin_heater_1", {"cutoff_tripped": True}, 1000, 1000) == []
    tm.observe("chiller_1", {"Q_cold": 40.0}, 0, 0)
    assert tm.observe("twin_chiller_1", {"Q_cold": 70.0}, 1000, 1000)[0]["variable"] == "Q_cold"


def test_stale_values_are_not_compared():
    tm = TwinMonitor(DEP, freshness_s=15)
    tm.observe("tank_cold_1", {"T_cold": 10.0}, 0, 0)
    assert tm.observe("twin_tank_cold_1", {"T_cold": 25.0}, 16_000, 16_000) == []  # measured value is 16 s old
    assert tm.observe("tank_cold_1", {"T_cold": 10.0}, 17_000, 17_000)[0]["state"] == "raised"


def test_unrelated_machines_ignored():
    tm = TwinMonitor(DEP)
    assert tm.observe("pump_1", {"flow_rate": 9.0}, 0, 0) == []
    assert tm.observe("ambient_3", {"T_amb": 40.0}, 0, 0) == []          # site3's own room sensor: no twin_of
    assert tm.observe("twin_heater_1", {"T_cold": 99.0}, 0, 0) == []      # not a heater variable


def test_twin_data_never_reaches_real_records_or_settlements(settings, devices):
    """End to end: a full period with the twin diverging wildly changes nothing real."""
    anchor = FakeAnchor()
    gw = Gateway(settings, anchor, FakeGraph(), now=T0)
    for i in range(0, 60, 5):
        t = T0 + i
        send(gw, devices, "esp32-01", "heater_1", t, {"P_heater": 300.0, "duty": 0.9, "cutoff_tripped": False})
        send(gw, devices, "esp32-03", "twin_heater_1", t, {"P_heater": 9999.0, "duty": 1.0, "cutoff_tripped": True})
    pubs = gw.tick(T0 + 66)
    recs = [json.loads(p)["record"] for s, p in pubs if s.endswith(".record")]
    assert [r["machine"] for r in recs] == ["heater_1"] and recs[0]["max"]["P_heater"] == 300.0
    assert gw.store.db.execute("SELECT COUNT(*) FROM records WHERE machine NOT IN "
                               "(SELECT machine FROM readings WHERE source='measured')").fetchone()[0] == 0
    gw.outbox_step(T0 + 67)
    batches = [json.loads(m) for m in anchor.messages if json.loads(m)["type"] == "batch"]
    assert [b["site"] for b in batches] == ["site1"]


def test_simulated_twin_stays_within_thresholds_unless_offset():
    """The dev-mode simulator: twin follows the plant, --twin-offset 4 raises alerts on the hot tank."""
    import random
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "security" / "tools"))
    import sim_nodes

    def raised(offset):
        tm, out = TwinMonitor(DEP), []
        sim = sim_nodes.PlantSim(rng=random.Random(3), t0=T0 - 5, plan=sim_nodes.DEMO_PLAN, twin_offset=offset)
        for i in range(60):
            v = sim.window(T0 + 5 * i)
            ts = int((T0 + 5 * i) * 1000)
            for m in v:
                out += tm.observe(m, v[m], ts, ts)
        return sorted((a["twin"], a["variable"]) for a in out if a["state"] == "raised")
    assert raised(0.0) == []
    assert raised(4.0) == [("twin_tank_hot_1", "T_top"), ("twin_tank_hot_1", "T_upper")]
