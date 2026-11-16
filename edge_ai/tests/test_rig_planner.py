"""Tests of the stack-facing planner: contract factory, model vs the stack's rig physics,
Stage 2 identification on Mayssam's PlantSim, MPC safety rules, keeper emulation,
the in-process harness and the NATS helpers. The simulator is imported unmodified."""

import calendar
import json
import math
import random

import numpy as np
import pytest

from edge_ai.harness import KeeperEmulation, _import_plantsim, run
from edge_ai.planner import WindowBuffer, parse_heartbeat_mode, parse_verified, request_body
from edge_ai.planner_core import Planner, make_forecaster
from edge_ai.rig import CONFIG_DIR, RigSpec, RigTheta, affine, discrete_model, load_json, loop_coeffs
from edge_ai.rig_mpc import RigMPC
from edge_ai.tariff import Tariff

T0 = calendar.timegm((2026, 11, 16, 0, 0, 0))


@pytest.fixture(scope="module")
def spec():
    return RigSpec.from_contract()


def test_contract_roles_and_params(spec):
    assert (spec.heater, spec.tank_hot, spec.pump_hot, spec.meter_out) == ("heater_1", "tank_hot_1", "pump_1", "meter_out_1")
    assert (spec.chiller, spec.tank_cold, spec.pump_cold, spec.meter_in) == ("chiller_1", "tank_cold_1", "pump_2", "meter_in_2")
    assert (spec.ambient_hot, spec.ambient_cold) == ("ambient_1", "ambient_2")
    assert spec.hot_layers == ("T_top", "T_mid", "T_bot") and spec.cold_var == "T_cold"
    assert spec.actuators == ("heater_1", "pump_1", "chiller_1", "pump_2")
    assert spec.decision_period_s == 300 and spec.setpoint_request_stale_s == 900
    assert spec.P_heater == 300 and spec.P_peltier == 60 and spec.T_drive_min == 45 and spec.T_cold_nominal == 12
    assert spec.names["flow_out"] == ("meter_out_1", "flow")  # pump_1's shared flowmeter
    assert spec.names["T_amb_hot"] == ("ambient_1", "T_amb") and spec.names["T_amb_cold"] == ("ambient_2", "T_amb")
    assert spec.names["Q_cold"] == ("chiller_1", "Q_cold") and spec.names["Q_drive"] == ("chiller_1", "Q_drive")


def test_model_tracks_the_stack_rig_open_loop(spec):
    """2 h of switching duties: planner model vs security/tools/rig_model.Rig (1 s Euler)."""
    import sys
    _import_plantsim()
    from argosec.siteconfig import CONTRACT_DIR, load_site, machine_index
    from rig_model import Rig, RigParams, ambient
    th = RigTheta.from_spec(spec)
    real = dict(heater="heater_1", tank_hot="tank_hot_1", pump_1="pump_1", chiller="chiller_1",
                tank_cold="tank_cold_1", pump_2="pump_2", meter="meter_out_1")
    rig = Rig(RigParams.from_index(machine_index(load_site(CONTRACT_DIR / "site.example.json")), **real))
    rig.settle(T0, {"heater": .72, "pump_1": .6, "chiller": .2, "pump_2": .6})
    x = np.array([rig.T[2], rig.T[1], rig.T[0], rig.T_cold])
    err = drv = 0.0
    t = T0
    for k in range(int(2 * 3600 / 5)):
        d = {"heater": 0.9 if (k // 360) % 2 == 0 else 0.2, "pump_1": 0.6 if (k // 720) % 2 == 0 else 0.3,
             "chiller": 0.4 if (k // 180) % 2 == 0 else 0.0, "pump_2": 0.6}
        Ta1, Ta2 = ambient("site1", t), ambient("site2", t)
        dm = discrete_model(spec, th, 2.0 * d["pump_1"], Ta2 - x[3], 5)
        u = np.array([0.0 if rig.ksd301_open else 300 * d["heater"], 60 * d["chiller"], Ta1, Ta2])
        for s in range(5):
            last = rig.step(t + s, 1.0, d)
        t += 5
        x = dm.A @ x + dm.B @ u
        truth = np.array([rig.T[2], rig.T[1], rig.T[0], rig.T_cold])
        err = max(err, float(np.abs(x - truth).max()))
        lc = loop_coeffs(spec, th, 2.0 * d["pump_1"])
        drv = max(drv, abs(affine(lc.T_drive, truth[0], ambient("site1", t - 1), ambient("site2", t - 1)) - last["T_drive"]))
    assert err < 0.5, err
    assert drv < 0.1, drv


def _plant(seed=3):
    PlantSim, _ = _import_plantsim()
    return PlantSim(None, random.Random(seed), T0, plan=None, warm=True)


def test_stage2_identifies_rig_parameters_from_plantsim(spec):
    """Wrong priors (x1.3) converge to the simulator's values from verified-like windows."""
    plant, keeper = _plant(), KeeperEmulation(spec.actuators)
    planner = Planner(spec, prior=RigTheta.from_spec(spec, scale=1.3))
    t = T0
    planner.ingest(plant.window(t), t)
    for k in range(int(1.5 * 3600 / 5)):
        if k % 120 == 0:  # change duties every 10 min to excite the regressions
            j = k // 120
            for m, v in {"heater_1": (0.8, 0.4, 0.65)[j % 3], "pump_1": (0.6, 0.3, 0.9)[j % 3],
                         "chiller_1": (0.2, 0.6, 0.0, 0.4)[j % 4], "pump_2": 0.6}.items():
                keeper.request(m, v, 900, t)
        keeper.tick(t, plant)
        vals = plant.window(t + 5)
        t += 5
        planner.ingest(vals, t)
    th = planner.est.theta
    truth = {"UA_hot": 0.5, "UA_leg": 0.19, "UA_drive": 6.5, "UA_cold_eff": 0.5, "eta0": 0.7}
    for k, v in truth.items():
        assert abs(getattr(th, k) - v) / v < 0.10, (k, getattr(th, k))


def _mpc(spec, **over):
    cfg = dict(load_json(CONFIG_DIR / "planner.json"))
    cfg.update(over)
    return RigMPC(spec, cfg, Tariff.load())


@pytest.mark.parametrize("cutoff", [None, True])
def test_mpc_heater_off_when_cutoff_tripped_or_unknown(spec, cutoff):
    mpc = _mpc(spec, horizon_s=3600, pump1_candidates=[0.6])
    plan = mpc.solve(np.array([50.0, 49.0, 48.0, 11.0]), RigTheta.from_spec(spec), T0, 24.0, 23.0, 48.0, cutoff)
    assert plan.ok and plan.duties["heater_1"] == 0.0 and plan.rules["cutoff_forced_heater_off"]


def test_mpc_no_chiller_below_drive_threshold_and_duties_in_range(spec):
    mpc = _mpc(spec, horizon_s=3600)
    plan = mpc.solve(np.array([46.0, 45.0, 44.0, 11.5]), RigTheta.from_spec(spec), T0, 24.0, 23.0, 44.0, False)
    assert plan.ok and plan.duties["chiller_1"] == 0.0 and plan.rules["chiller_gated_step0"]
    assert set(plan.duties) == {"heater_1", "pump_1", "chiller_1", "pump_2"}
    assert all(0.0 <= v <= 1.0 for v in plan.duties.values())
    assert plan.duties["pump_2"] == 0.6


def test_mpc_bad_state_sends_nothing(spec):
    plan = _mpc(spec).solve(np.array([math.nan, 50, 50, 11]), RigTheta.from_spec(spec), T0, 24.0, 23.0, 48.0, False)
    assert not plan.ok


def test_keeper_emulation_validates_and_expires():
    class P:
        twins_of = {"heater_1": ["twin_heater_1"]}
        sent = []

        def setpoint(self, m, v, t, ttl_s=None):
            self.sent.append((m, v, t, ttl_s))

    k, p = KeeperEmulation(("heater_1", "pump_1")), P()
    assert not k.request("chiller_9", 0.5, 900, 0)["ok"]
    assert not k.request("heater_1", 1.2, 900, 0)["ok"]
    assert not k.request("heater_1", 0.5, 901, 0)["ok"]
    assert k.request("heater_1", 0.5, 30, 0)["ok"]
    for t in range(0, 60, 5):
        k.tick(t, p)
    assert ("twin_heater_1", 0.5, 0, 60.0) in p.sent           # mirrored to the twin, ttl 60 s
    assert {t for m, _, t, _ in p.sent if m == "heater_1"} == {0, 10, 20, 30}   # every 10 s until ttl


def test_harness_short_run_fixed_and_mpc():
    tariff, flat = Tariff.load(), Tariff.load(CONFIG_DIR / "tariff.flat.json")
    for pol in ("fixed", "mpc"):
        r = run(pol, 0.5, 7, T0, tariff, flat)
        m = r["metrics"]
        assert m["time_s"] == 1800 and m["decisions"] == 6 and m["decision_failures"] == 0
        assert m["in_band_s"]["both"] == 1800, m["max_violation_K"]
        assert m["energy_Wh"]["total"] > 0 and m["cost"]["flat"] > 0


def test_nats_helpers():
    msg = {"v": 1, "kid": "esp32-01", "site": "site1", "machine": "heater_1", "source": "measured",
           "body": json.dumps({"device": "esp32-01", "machine": "heater_1", "seq": 5, "ts": 1794824909346,
                               "source": "measured", "values": {"P_heater": 215.9, "duty": 0.72,
                                                                "cutoff_tripped": False}}), "sig": "x"}
    assert parse_verified(json.dumps(msg).encode()) == ("site1", "heater_1", 1794824909346,
                                                        {"P_heater": 215.9, "duty": 0.72, "cutoff_tripped": False})
    assert parse_verified(b"not json") is None
    hb = {"body": json.dumps({"machine": "pump_1", "values": {"mode": "local_fallback"}})}
    assert parse_heartbeat_mode(json.dumps(hb).encode()) == ("pump_1", "local_fallback")
    b = json.loads(request_body(0.723456, 900, 1, "mpc-" + "x" * 100))
    assert b == {"value": 0.7235, "ttl_s": 900, "ts": 1, "plan_id": ("mpc-" + "x" * 100)[:64]}
    w = WindowBuffer()
    w.add("heater_1", 2000, {"a": 1})
    w.add("heater_1", 1000, {"a": 0})  # older packet ignored
    w.add("tank_hot_1", 3000, {"T_top": 50})
    assert w.flush() == ({"heater_1": {"a": 1}, "tank_hot_1": {"T_top": 50}}, 3.0)
    assert w.flush() is None


def test_gru_forecaster_refused_without_checkpoint(tmp_path, monkeypatch):
    # haffouz/edge-ai: models/gru_v0 now exists, so point the loader at an empty directory
    import edge_ai.forecast as fc
    assert make_forecaster("persistence").name == "persistence"
    monkeypatch.setattr(fc, "MODELS_DIR", tmp_path)
    with pytest.raises(RuntimeError):
        make_forecaster("gru")


def test_gru_and_seasonal_forecasters_load():
    pytest.importorskip("torch")
    assert make_forecaster("gru").name == "gru"
    assert make_forecaster("seasonal_naive").name == "seasonal_naive"
