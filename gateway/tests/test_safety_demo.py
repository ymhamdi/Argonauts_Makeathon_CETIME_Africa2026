"""Rig as built (jury demo, 18 Nov): mode safe and its `safety_trip` alert, the heartbeat's
`trip`, the keeper's demo ttl, and the prototype twin raising nothing in 5 normal minutes."""
import json
import random
import sys
from pathlib import Path

import pytest

from argogw.keeper import SetpointKeeper, main as keeper_main
from argogw.service import Gateway
from argogw.twin import TwinMonitor
from gwfakes import DEP, T0, FakeAnchor, FakeGraph, tsubj

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "security" / "tools"))
import sim_nodes  # noqa: E402
from rig_model import JURY_PLAN  # noqa: E402


def pubs_by_subject(pubs):
    return [(s, json.loads(p)) for s, p in pubs]


def test_safe_heartbeat_raises_one_safety_trip_per_site_then_clears(settings, devices):
    gw = Gateway(settings, FakeAnchor(), FakeGraph(), now=T0)

    def hb(t, values, m="heater_1"):
        return pubs_by_subject(gw.on_message(tsubj(m, "heartbeat"), devices.env("esp32-01", m, t, values), now=t))

    def alerts(out):
        return [a for s, a in out if s.endswith(".alert")]

    assert alerts(hb(T0, {"mode": "remote"})) == []
    out = hb(T0 + 5, {"mode": "safe", "trip": "leak"})
    (a,) = alerts(out)
    assert a == {**a, "type": "safety_trip", "state": "raised", "severity": "critical", "site": "site1",
                 "device": "esp32-01", "reason": "leak", "mode": "safe"}
    assert [s for s, x in out if x is a] == ["argonauts.site1.alert"]
    st = dict(out)["argonauts.site1.heater_1.status"]
    assert (st["mode"], st["trip"]) == ("safe", "leak")
    # the other machines of the node report the same mode: no second alert
    assert alerts(hb(T0 + 5, {"mode": "safe", "trip": "leak"}, m="pump_1")) == []
    assert alerts(hb(T0 + 10, {"mode": "safe", "trip": "leak"})) == []
    # reset: boot_safe, then remote -> one "cleared"
    (c,) = alerts(hb(T0 + 60, {"mode": "boot_safe"}))
    assert (c["state"], c["severity"], c["reason"], c["mode"]) == ("cleared", "info", "leak", "boot_safe")
    assert "trip" not in dict(hb(T0 + 61, {"mode": "remote"}))["argonauts.site1.heater_1.status"]
    # overheat, now
    (a,) = alerts(hb(T0 + 120, {"mode": "safe", "trip": "overheat"}))
    assert (a["state"], a["reason"]) == ("raised", "overheat")


def test_trip_outside_mode_safe_is_rejected(settings, devices):
    gw = Gateway(settings, FakeAnchor(), FakeGraph(), now=T0)
    out = gw.on_message(tsubj("heater_1", "heartbeat"),
                        devices.env("esp32-01", "heater_1", T0, {"mode": "remote", "trip": "leak"}), now=T0)
    (s, rej), = pubs_by_subject(out)
    assert s == "argonauts.site1.security.reject" and rej["reason"] == "bad_values"


def test_leak_bit_is_a_valid_optional_tank_variable(settings, devices):
    gw = Gateway(settings, FakeAnchor(), FakeGraph(), now=T0)
    hot = {"T_top": 54.0, "T_upper": 53.9, "T_lower": 53.8, "T_bot": 53.7}
    for vals in (hot, {**hot, "leak": False}, {**hot, "leak": True}):
        out = pubs_by_subject(gw.on_message(tsubj("tank_hot_1"), devices.env("esp32-01", "tank_hot_1", T0, vals), now=T0))
        assert out and out[0][0] == "argonauts.site1.tank_hot_1.verified", out
    bad = pubs_by_subject(gw.on_message(tsubj("tank_hot_1"), devices.env("esp32-01", "tank_hot_1", T0, {"leak": 1}),
                                        now=T0))
    assert bad[0][1]["reason"] == "bad_values"            # a number where a bool is expected


# ----------------------------------------------------------------------------- keeper demo ttl
def test_keeper_demo_ttl_only_shortens():
    k = SetpointKeeper(DEP, ttl_s=30)
    assert k.ttl_s == 30
    _, pubs = k.request("argonauts.site1.pump_1.setpoint_request", json.dumps({"value": 0.6}).encode(), 1_794_600_000_000)
    assert json.loads(pubs[0][1])["ttl_s"] == 30
    assert SetpointKeeper(DEP).ttl_s == DEP["control"]["setpoint_timeout_s"] == 60   # the contract keeps 60
    for bad in (90, 15):           # longer than the contract, or under two keep-alives
        with pytest.raises(ValueError):
            SetpointKeeper(DEP, ttl_s=bad)


def test_keeper_demo_ttl_refused_outside_dev_mode(monkeypatch, capsys):
    monkeypatch.setenv("ARGONAUTS_DEV", "0")
    assert keeper_main(["--ttl-s", "30"]) == 2
    assert "refused outside dev mode" in capsys.readouterr().err


# ----------------------------------------------------------------------------- prototype twin
def run_prototype(seconds, **inputs):
    tm, out = TwinMonitor(DEP), []
    sim = sim_nodes.PlantSim(rng=random.Random(11), t0=T0 - 5, plan=JURY_PLAN, profile="prototype",
                             T_safe_trip=DEP["control"]["T_safe_trip"])
    for k, v in inputs.items():
        setattr(sim, k, v)
    last = None
    for i in range(seconds // 5):
        last = sim.window(T0 + 5 * i)
        ts = int((T0 + 5 * i) * 1000)
        for m in last:
            out += tm.observe(m, last[m], ts, ts)
    return sim, last, out


def test_prototype_twin_raises_nothing_in_5_normal_minutes():
    """Virtual heater (duty 0.72 commanded, no heat) on both sides, Peltier relay on, the tank
    cooling from 54 degC: no twin_divergence and no twin_drift at all."""
    sim, w, out = run_prototype(300)
    assert out == []
    assert w["heater_1"]["duty"] == 0.72 and w["heater_1"]["P_heater"] < 0.5         # LED only
    assert w["twin_heater_1"]["P_heater"] < 1.0
    assert 46.0 < w["tank_hot_1"]["T_top"] < 50.0                                     # ~1 K/min
    assert w["chiller_1"]["duty"] == 1.0 and w["chiller_1"]["P_peltier"] == 17.0      # relay on, 17 W
    assert w["tank_cold_1"]["T_cold"] < 16.5                                          # from 18 degC
    assert sim.modes() == {"esp32-01": "remote", "esp32-02": "remote", "esp32-03": "remote"}


def test_prototype_leak_trips_safe_and_node2_peltier_stops_by_its_flow_gate():
    sim, w, _ = run_prototype(60, leak=True)
    assert sim.modes()["esp32-01"] == "safe" and sim.trips() == {"esp32-01": "leak"}
    assert w["pump_1"]["duty"] == 0.0 and w["heater_1"]["duty"] == 0.0 and w["tank_hot_1"]["leak"] is True
    assert w["meter_in_2"]["flow"] < 0.1                                              # no drive water
    assert w["chiller_1"]["duty"] == 0.0 and w["chiller_1"]["P_peltier"] == 0.0       # node 2 gate
    assert sim.modes()["esp32-02"] == "remote"                                        # node 2 itself is fine
