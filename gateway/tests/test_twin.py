"""Digital twin (site3): divergence alerts, and simulated data kept out of real records."""
import json

import pytest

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

    # next window: the measured reading first (nothing to compare it with yet), then the twin's
    assert alerts(send(gw, devices, "esp32-01", "tank_hot_1", T0 + 5, hot)) == []
    got = alerts(send(gw, devices, "esp32-03", "twin_tank_hot_1", T0 + 5, {**hot, "T_top": 58.3}))
    assert [s for s, _ in got] == ["argonauts.site1.alert", "argonauts.site3.alert"]
    a = got[0][1]
    assert a == {**a, "type": "twin_divergence", "state": "raised", "severity": "warning", "site": "site1",
                 "machine": "tank_hot_1", "twin_site": "site3", "twin": "twin_tank_hot_1", "variable": "T_top",
                 "unit": "degC", "measured": 55.0, "simulated": 58.3, "diff": 3.3, "threshold": 2.0}

    # still diverging: no repeated alert every 5 s
    assert alerts(send(gw, devices, "esp32-01", "tank_hot_1", T0 + 10, hot)) == []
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
    a = tm.observe("meter_in_3", {"flow": 1.6}, 2000, 2000)                                 # same 5 s window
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
        return sorted((a["type"], a["twin"], a["variable"]) for a in out if a["state"] == "raised")
    assert raised(0.0) == []            # 5 min of the nominal simulator: no divergence and no drift
    got = raised(4.0)
    assert [x for x in got if x[0] == "twin_divergence"] == [("twin_divergence", "twin_tank_hot_1", "T_top"),
                                                             ("twin_divergence", "twin_tank_hot_1", "T_upper")]
    assert {x[2] for x in got if x[0] == "twin_drift"} <= {"T_top", "T_upper"}    # sustained 4 degC: drift too


# ----------------------------------------------------------------------------- twin drift (CUSUM)
def test_cusum_step_law():
    from argogw.twin import cusum_step
    assert cusum_step(0.0, 0.6, 1.0, 12.0) == 0.0            # normal twin error: nothing accumulates
    assert cusum_step(3.0, -1.5, 1.0, 12.0) == 3.5           # |residual|, sign does not matter
    assert cusum_step(17.9, 5.0, 1.0, 12.0) == 18.0          # capped at 1.5 x threshold
    assert cusum_step(0.0, 115.0, 12.5, 150.0, clip=25.0) == 12.5   # a jump counts as the divergence threshold


def test_plan_change_transients_do_not_raise_a_drift():
    """Measured live (17 Nov): when a new plan arrives the twin's mirrored setpoint lands one
    sample off the real one, P_heater differs by up to 115 W and duty by 0.38 for 1-2 samples."""
    tm = TwinMonitor(DEP)
    out = []
    for k, (real, twin) in enumerate([(160.0, 45.0), (160.0, 50.0)] + [(160.0, 160.5)] * 10):
        t = k * 5000
        tm.observe("heater_1", {"P_heater": real, "duty": 0.55}, t, t)
        out += tm.observe("twin_heater_1", {"P_heater": twin, "duty": 0.17 if k < 2 else 0.55}, t + 500, t + 500)
    assert [a["type"] for a in out] == ["twin_divergence", "twin_divergence", "twin_divergence", "twin_divergence"]
    assert tm.cusum[("twin_heater_1", "P_heater")] == 0.0 and tm.cusum[("twin_heater_1", "duty")] == 0.0


def drift_run(tm, twin_top, real_top=50.0, start=0, n=1):
    """n twin readings 5 s apart against a fresh real reading; returns the alerts."""
    out = []
    for k in range(n):
        t = start + k * 5000
        tm.observe("tank_hot_1", {"T_top": real_top}, t, t)
        out += tm.observe("twin_tank_hot_1", {"T_top": twin_top}, t + 1000, t + 1000)
    return out


def test_slow_drift_below_the_divergence_threshold_raises_twin_drift_then_clears():
    tm = TwinMonitor(DEP)
    # 1.5 degC: under the 2 degC divergence threshold, above the 1 degC margin -> +0.5 per twin reading
    got = drift_run(tm, 51.5, n=24)
    assert got == [] and tm.cusum[("twin_tank_hot_1", "T_top")] == 12.0      # 24 x 0.5: not above 12 yet
    [a] = drift_run(tm, 51.5, start=24 * 5000, n=1)
    assert a == {**a, "type": "twin_drift", "state": "raised", "severity": "warning", "machine": "tank_hot_1",
                 "twin": "twin_tank_hot_1", "variable": "T_top", "unit": "degC", "threshold": 12.0, "margin": 1.0,
                 "cusum": 12.5, "diff": 1.5}
    assert not tm.active                                                       # never a divergence
    # back to the normal twin error (0.3 degC): -0.7 per reading, cleared under 6 after 10 readings
    assert drift_run(tm, 50.3, start=25 * 5000, n=9) == []
    [c] = drift_run(tm, 50.3, start=34 * 5000, n=1)
    assert c["type"] == "twin_drift" and c["state"] == "cleared" and c["severity"] == "info" and c["cusum"] < 6


def test_drift_steps_once_per_twin_reading_not_per_real_reading():
    tm = TwinMonitor(DEP)
    tm.observe("twin_tank_hot_1", {"T_top": 52.0}, 0, 0)                      # no real reading of its window yet
    for k in range(5):                                                         # the real side updates 5 times
        tm.observe("tank_hot_1", {"T_top": 50.5}, 1000 + k, 1000 + k)
    assert tm.cusum[("twin_tank_hot_1", "T_top")] == 0.5                       # the twin reading stepped ONCE
    tm.observe("twin_tank_hot_1", {"T_top": 52.0}, 2000, 2000)
    assert tm.cusum[("twin_tank_hot_1", "T_top")] == 1.0


def test_drift_cusum_only_on_twin_sites_and_margin_below_threshold():
    import copy

    from argosec.siteconfig import validate_site
    dep = copy.deepcopy(DEP)
    dep["sites"][0]["drift_cusum"] = {"degC": {"margin": 1.0, "threshold": 12.0}}
    assert any("drift_cusum only makes sense" in e for e in validate_site(dep))
    dep = copy.deepcopy(DEP)
    twin = next(s for s in dep["sites"] if s["source"] == "simulated")
    twin["drift_cusum"]["degC"]["margin"] = 2.5
    assert any("must be below the divergence threshold" in e for e in validate_site(dep))


# ----------------------------------------------------------------------------- pairing by window
def big_step(tm, twin_first):
    """Window 1: heater at 16 W; window 2: the plan steps it to 146 W, twin and real alike
    (the MPC's first big step in PlantSim, and the demo run of 17 Nov)."""
    out = []
    for t, real, twin, duty in ((0, 16.1, 16.7, 0.056), (5000, 146.1, 146.5, 0.488)):
        reads = [("heater_1", {"P_heater": real, "duty": duty}, t + 10),
                 ("twin_heater_1", {"P_heater": twin, "duty": duty}, t + 40)]
        for m, v, rx in (reads[::-1] if twin_first else reads):
            out += tm.observe(m, v, t, rx)
    return out


@pytest.mark.parametrize("twin_first", [False, True])
def test_a_big_plan_step_is_not_a_divergence_whatever_the_arrival_order(twin_first):
    """Regression: the first reading of a new window was compared with the other side's reading
    of the PREVIOUS window (5 s old, inside freshness_s): raised, then cleared ms later."""
    tm = TwinMonitor(DEP)
    assert big_step(tm, twin_first) == []
    assert tm.cusum_ts[("twin_heater_1", "P_heater")] == 5000              # both twin readings stepped once


@pytest.mark.parametrize("phase_ms", [0, 1000, 2400, 2600, 4000])
def test_boards_out_of_phase_are_still_compared_and_stepped(phase_ms):
    """The real board's windows end phase_ms after the twin's: every twin reading still has one
    real reading within half a window, so a divergence is raised and the CUSUM steps once per
    twin reading (1.5 degC residual, margin 1: +0.5 per twin reading)."""
    tm = TwinMonitor(DEP)
    for k in range(10):
        tm.observe("twin_tank_hot_1", {"T_top": 51.5}, k * 5000, k * 5000)
        tm.observe("tank_hot_1", {"T_top": 50.0}, k * 5000 + phase_ms, k * 5000 + phase_ms)
    s = tm.cusum[("twin_tank_hot_1", "T_top")]
    assert s == pytest.approx(0.5 * (10 if phase_ms <= 2500 else 9))  # >2.5 s: the twin's first reading has no pair
    out = []
    for k in range(10, 12):
        out += tm.observe("twin_tank_hot_1", {"T_top": 54.0}, k * 5000, k * 5000)
        out += tm.observe("tank_hot_1", {"T_top": 50.0}, k * 5000 + phase_ms, k * 5000 + phase_ms)
    assert [(a["type"], a["state"]) for a in out] == [("twin_divergence", "raised")]


def test_local_fallback_board_decided_variables_are_not_compared():
    """local_fallback: the board's own thermostat decides its duty; the twin copies it from the
    signed telemetry one window late. The actuator's duty and electrical power are not
    predictions then: not compared. Temperatures still are, and duty is compared again in remote."""
    tm = TwinMonitor(DEP)
    tm.set_mode("heater_1", "local_fallback")
    tm.observe("heater_1", {"P_heater": 300.0, "duty": 1.0}, T0, T0)
    out = tm.observe("twin_heater_1", {"P_heater": 0.0, "duty": 0.0}, T0, T0)
    assert out == []                                                  # a switch the twin copies 5 s late
    tm.observe("tank_hot_1", {"T_top": 50.0}, T0, T0)
    out = tm.observe("twin_tank_hot_1", {"T_top": 53.5}, T0, T0)      # physics: still checked
    assert [(a["variable"], a["state"]) for a in out] == [("T_top", "raised")]
    tm.set_mode("heater_1", "remote")                                 # a plan again: duty is a prediction
    tm.observe("heater_1", {"P_heater": 300.0, "duty": 1.0}, T0 + 5000, T0 + 5000)
    out = tm.observe("twin_heater_1", {"P_heater": 0.0, "duty": 0.0}, T0 + 5000, T0 + 5000)
    assert {a["variable"] for a in out if a["state"] == "raised"} == {"P_heater", "duty"}
    assert tm.decided["heater_1"] == {"duty", "P_heater"} and tm.decided["chiller_1"] == {"duty", "P_peltier"}


def test_entering_local_fallback_clears_a_divergence_raised_by_the_race():
    """The first fallback window's telemetry may reach the gateway just before the heartbeat that
    says local_fallback: the duty step is compared once (raised). The mode change then clears it,
    since that variable is no longer compared: no alert stays raised for the whole fallback."""
    tm = TwinMonitor(DEP)
    tm.set_mode("heater_1", "remote")
    tm.observe("twin_heater_1", {"P_heater": 150.0, "duty": 0.5}, T0, T0)
    raised = tm.observe("heater_1", {"P_heater": 300.0, "duty": 1.0}, T0, T0)
    assert {a["variable"] for a in raised if a["state"] == "raised"} == {"duty", "P_heater"}
    cleared = tm.set_mode("heater_1", "local_fallback", T0 + 13)
    assert sorted((a["variable"], a["state"]) for a in cleared) == [("P_heater", "cleared"), ("duty", "cleared")]
    assert all("local_fallback" in a["reason"] for a in cleared) and not tm.active
    assert tm.set_mode("heater_1", "local_fallback", T0 + 5000) == []       # once
