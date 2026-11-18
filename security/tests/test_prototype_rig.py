"""The rig as built for the jury (rig_model profile "prototype", 18 Nov): virtual heater,
Peltier relay with its T_drive and drive-flow gates, mode safe latched until a reset, and the
demo inputs the simulator reads from control.json (leak, kettle, refill, reset)."""
import json
import math
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import sim_nodes  # noqa: E402
from rig_model import (JURY_PLAN, RELAY_ON, T_TANK_START, Rig, RigParams, Stm32)  # noqa: E402

from argosec.siteconfig import CONTRACT_DIR, load_site, machine_index  # noqa: E402

DEP = load_site(CONTRACT_DIR / "site.example.json")
IDX = machine_index(DEP)
T0 = 1_794_787_200
TRIP = DEP["control"]["T_safe_trip"]


def proto(seed=1, **kw):
    return sim_nodes.PlantSim(IDX, random.Random(seed), T0, plan=JURY_PLAN, profile="prototype", T_safe_trip=TRIP, **kw)


def run(s, seconds, start=None):
    start = s.t if start is None else start
    return [s.window(start + 5 * (i + 1)) for i in range(seconds // 5)]


# ----------------------------------------------------------------------------- physics
def test_virtual_heater_adds_no_heat_and_the_tank_cools_at_a_realistic_rate():
    s = proto()
    ws = run(s, 300)
    assert s.energy["P_heater"] == 0.0                                    # no heating element
    assert all(w["heater_1"]["duty"] == 0.72 for w in ws)                 # the LED still shows the command
    assert max(w["heater_1"]["P_heater"] for w in ws) < 0.5
    tops = [w["tank_hot_1"]["T_top"] for w in ws]
    rate = (tops[0] - tops[-1]) / (len(tops) - 1) * 12                    # K/min
    assert tops[0] < T_TANK_START + 0.1 and 0.8 < rate < 3.0, rate
    # T_drive (pipe inlet probe) a little below the tank, flow 1.2 L/min, Q1 = Q2 within the pipe loss
    w = ws[-1]
    assert 0.0 < w["tank_hot_1"]["T_top"] - w["meter_in_2"]["T_supply"] < 0.5
    assert all(1.1 < x["meter_out_1"]["flow"] < 1.3 for x in ws)
    e = s.energy
    assert 0 < (e["Q_sent"] - e["Q_recv"]) / e["Q_sent"] * 100 < 8      # tolerance: 5 % expected + 5 % margin


def test_peltier_relay_full_power_and_the_can_cools():
    s = proto()
    ws = run(s, 180)
    assert {w["chiller_1"]["duty"] for w in ws[2:]} == {1.0}              # relay closed (plan 1.0 >= 0.5)
    assert {w["chiller_1"]["P_peltier"] for w in ws[2:]} == {17.0}        # P_nominal x 1: 6 V x 2.8 A
    colds = [w["tank_cold_1"]["T_cold"] for w in ws]
    assert colds[0] > 17.5 and 0.3 < (colds[0] - colds[-1]) / 3 < 0.8    # ~0.5 K/min in the can


def test_relay_threshold_and_gates_in_the_stm32_model():
    st = Stm32({"chiller_1": {"type": "chiller", "boot": 0.0}}, relay=RELAY_ON, flow_min=1.0)
    st.setpoint("chiller_1", 0.49, 0)
    ok = dict(T_drive=50.0, T_cold=15.0, flow=1.2)
    assert st.applied("chiller_1", **ok) == 0.0                           # relay open below 0.5
    st.setpoint("chiller_1", 0.5, 1)
    assert st.applied("chiller_1", **ok) == 1.0
    assert st.applied("chiller_1", **{**ok, "flow": 0.4}) == 0.0          # no drive water
    assert st.applied("chiller_1", **{**ok, "flow": None}) == 0.0         # flowmeter missing
    assert st.applied("chiller_1", **ok) == 1.0
    assert st.applied("chiller_1", **{**ok, "T_drive": 44.9}) == 0.0      # 45 degC gate
    assert st.applied("chiller_1", **{**ok, "T_drive": 45.5}) == 0.0      # released only at 46
    assert st.applied("chiller_1", **{**ok, "T_drive": 46.0}) == 1.0


def test_v4_profile_is_unchanged_by_default():
    p = RigParams.from_index(IDX)
    assert not p.virtual_heater and p.pelt_eta0 is None and p.prototype().virtual_heater
    r = Rig(p)
    r.step(T0, 1.0, {"heater": 1.0, "pump_1": 0.6, "chiller": 0.0, "pump_2": 0.6})
    assert r.last["P_heater"] == p.P_heater
    with pytest.raises(ValueError):
        sim_nodes.PlantSim(IDX, profile="nope")


# ----------------------------------------------------------------------------- mode safe
def test_safe_is_latched_wins_over_every_mode_and_only_reset_leaves_it():
    acts = {"heater_1": {"type": "heater", "boot": 0.0}, "pump_1": {"type": "pump", "boot": 0.3}}
    st = Stm32(acts, 30.0, T_safe_trip=55.0)
    st.setpoint("pump_1", 0.6, 0)
    assert st.mode == "remote" and not st.check_safe(54.0, False) and not st.check_safe(55.0, False)
    assert not st.check_safe(math.nan, False) and not st.check_safe(None, None)   # missing never trips
    assert st.check_safe(50.0, True) and (st.mode, st.trip) == ("safe", "leak")
    assert not st.check_safe(70.0, True)                                   # already latched, reason kept
    assert st.trip == "leak"
    assert st.setpoint("pump_1", 0.6, 1) == (2, 0.0)                       # refused, interlock
    assert st.update(1000) == "safe"                                       # no fallback
    assert st.applied("pump_1") == 0.0 and st.applied("heater_1", T_top=40.0) == 0.0
    st.reset()
    assert (st.mode, st.trip, st.setpoints) == ("boot_safe", None, {})
    assert st.applied("pump_1") == 0.3
    st.setpoint("pump_1", 0.6, 2000)
    assert st.update(2000 + 30) == "local_fallback"
    assert st.check_safe(55.01, False) and st.trip == "overheat"           # wins over local_fallback


def test_kettle_probe_trips_overheat_in_seconds_and_reset_after_refill():
    s = proto()
    run(s, 30)
    s.kettle = True
    ws = run(s, 30)
    assert s.trips() == {"esp32-01": "overheat"}
    assert ws[-1]["tank_hot_1"]["T_top"] > 70                              # the probe reads the kettle water
    assert ws[-1]["pump_1"]["duty"] == 0.0 and ws[-1]["heater_1"]["duty"] == 0.0
    s.kettle = False
    ws = run(s, 60)
    assert s.modes()["esp32-01"] == "safe"                                 # still latched, probe back in the tank
    s.refill()
    assert s.reset_safe() == ["esp32-01"] and s.modes()["esp32-01"] == "boot_safe"
    ws = run(s, 20)                                                        # the plan's keep-alive (10 s): remote
    assert s.modes()["esp32-01"] == "remote" and ws[-1]["pump_1"]["duty"] == 0.6
    assert abs(ws[-1]["tank_hot_1"]["T_top"] - T_TANK_START) < 0.6


def test_simulator_reads_the_demo_inputs_from_control_json(tmp_path):
    """leak / kettle are levels; refill / reset are counters, acted on once per new value and
    never at start (a control.json left by an earlier run does not refill the tank)."""
    ctl = tmp_path / "control.json"
    ctl.write_text(json.dumps({"refill": 3, "reset": 7}), encoding="utf-8")
    sim = sim_nodes.Simulator.__new__(sim_nodes.Simulator)
    sim.control, sim.nodes, sim.sites = ctl, [], ["site1"]
    sim.overclaim_pct = sim.twin_offset = 0.0
    sim.plant = proto()
    run(sim.plant, 60)
    before = sim.plant.rig.T[-1]
    sim.apply_control()
    assert sim.plant.rig.T[-1] == before                                    # first read: baseline only
    ctl.write_text(json.dumps({"refill": 3, "reset": 7, "leak": True}), encoding="utf-8")
    sim.apply_control()
    run(sim.plant, 10)
    assert sim.plant.leak and sim.plant.trips() == {"esp32-01": "leak"}
    ctl.write_text(json.dumps({"refill": 4, "refill_T": 54, "reset": 8, "leak": False}), encoding="utf-8")
    sim.apply_control()
    assert sim.plant.rig.T == [54.0] * 4 and sim.plant.twin.T == [54.0] * 4
    assert sim.plant.modes()["esp32-01"] == "boot_safe" and not sim.plant.leak
