"""Tests of the stack-facing planner: contract factory, the planner's model built from
the stack's rig (security/tools/rig_model.py), Stage 2 identification on Mayssam's
PlantSim, MPC safety rules (hard T_max_mpc ceiling), keeper emulation, the in-process
harness and the NATS helpers. The simulator is imported unmodified."""

import calendar
import json
import math
import random

import numpy as np
import pytest

from edge_ai.harness import KeeperEmulation, _import_plantsim, run
from edge_ai.planner import WindowBuffer, parse_heartbeat_mode, parse_verified, request_body
from edge_ai.planner_core import Planner, make_forecaster
from edge_ai.rig import (CONFIG_DIR, RigSpec, RigTheta, _rig, affine, discrete_model, load_json, loop_coeffs,
                         rig_module)
from edge_ai.rig_mpc import Bands, RigMPC
from edge_ai.tariff import Tariff

T0 = calendar.timegm((2026, 11, 16, 0, 0, 0))


def state(spec, top, bot, cold, mid=None):
    """[hot layers top -> bottom (the contract's N), T_cold]: a top-to-bottom profile through
    `mid` (if given) whatever the layer count (contract v4: 4 layers)."""
    n = spec.n_layers
    pts = [top, bot] if mid is None else [top, mid, bot]
    xs = np.linspace(0, len(pts) - 1, n)
    return np.array(list(np.interp(xs, range(len(pts)), pts)) + [cold])


@pytest.fixture(scope="module")
def spec():
    return RigSpec.from_contract()


def test_contract_roles_and_params(spec):
    assert (spec.heater, spec.tank_hot, spec.pump_hot, spec.meter_out) == ("heater_1", "tank_hot_1", "pump_1", "meter_out_1")
    assert (spec.chiller, spec.tank_cold, spec.pump_cold, spec.meter_in) == ("chiller_1", "tank_cold_1", "pump_2", "meter_in_2")
    assert (spec.ambient_hot, spec.ambient_cold) == ("ambient_1", "ambient_2")
    assert spec.hot_layers == ("T_top", "T_upper", "T_lower", "T_bot") and spec.cold_var == "T_cold"   # v4
    assert spec.actuators == ("heater_1", "pump_1", "chiller_1", "pump_2")
    assert spec.decision_period_s == 300 and spec.setpoint_request_stale_s == 900
    assert spec.P_heater == 300 and spec.P_peltier == 60 and spec.T_drive_min == 45 and spec.T_cold_nominal == 12
    assert spec.names["flow_out"] == ("meter_out_1", "flow")  # pump_1's shared flowmeter
    assert spec.names["T_amb_hot"] == ("ambient_1", "T_amb") and spec.names["T_amb_cold"] == ("ambient_2", "T_amb")
    assert spec.names["Q_cold"] == ("chiller_1", "Q_cold") and spec.names["Q_drive"] == ("chiller_1", "Q_drive")
    assert spec.n_layers == 4 and spec.ix_cold == 4
    # contract v4: T_drive is the pipe inlet probe (shared sensor), P_peltier estimated by default
    assert spec.names["T_drive"] == ("meter_in_2", "T_supply") and spec.names["P_pelt"] == ("chiller_1", "P_peltier")
    assert spec.T_max_mpc == 55.0 and spec.flow_range_min == 1.0


def test_priors_are_rig_model_values(spec):
    """No second copy of the plant constants: the priors are rig_model's and the contract's."""
    RM, th = rig_module(), RigTheta.from_spec(spec)
    assert (th.UA_leg, th.UA_drive, th.eta0, th.eta_slope) == (RM.UA_LEG, RM.UA_DRIVE, RM.PELT_ETA0,
                                                                RM.PELT_ETA_SLOPE)
    assert th.UA_hot == spec.rig_params.UA_hot and th.UA_cold_eff == spec.rig_params.UA_cold + RM.K_BACK
    assert not (CONFIG_DIR / "priors.json").exists()


def test_model_is_rig_model_over_one_decision_period(spec):
    """One 300 s step of the planner's model = 300 one-second steps of rig_model.Rig.step."""
    th = RigTheta.from_spec(spec)
    x0, Ta1, Ta2 = state(spec, 53.0, 49.0, 13.0, mid=51.0), 24.3, 22.8
    n = spec.n_layers
    for d in ({"heater": 0.7, "pump_1": 0.6, "chiller": 0.3, "pump_2": 0.6},
              {"heater": 0.0, "pump_1": 0.0, "chiller": 0.0, "pump_2": 0.6},
              {"heater": 1.0, "pump_1": 0.9, "chiller": 1.0, "pump_2": 0.6}):
        with _rig(spec, th, Ta1, Ta2) as rig:
            rig.T, rig.T_cold = list(x0[:n][::-1]), x0[n]
            for _ in range(300):
                rig.step(0.0, 1.0, d)
            truth = np.array([*reversed(rig.T), rig.T_cold])
        dm = discrete_model(spec, th, spec.flow_max_hot * d["pump_1"], Ta2 - x0[n], 300)
        pred = dm.A @ x0 + dm.B @ np.array([spec.P_heater * d["heater"], spec.P_peltier * d["chiller"], Ta1, Ta2]) + dm.c
        assert np.abs(pred[:n] - truth[:n]).max() < 1e-6, (d, pred - truth)  # hot tank: exact (affine)
        # cold: Peltier efficiency linearised at the starting lift; full power for 300 s moves the
        # lift by ~2 K, hence 0.07 K at most
        assert abs(pred[n] - truth[n]) < 0.1, (d, pred - truth)
    assert rig_module().ambient("site1", 0.0) == 24.0  # rig_model's ambient restored after the evaluation


def test_model_tracks_the_stack_rig_open_loop(spec):
    """2 h of switching duties: planner model vs security/tools/rig_model.Rig (1 s Euler)."""
    import sys
    _import_plantsim()
    from argosec.siteconfig import CONTRACT_DIR, load_site, machine_index
    from rig_model import Rig, RigParams, ambient
    th = RigTheta.from_spec(spec)
    real = dict(heater="heater_1", tank_hot="tank_hot_1", pump_1="pump_1", chiller="chiller_1",
                tank_cold="tank_cold_1", pump_2="pump_2", meter="meter_out_1")
    from edge_ai.rig import default_contract_path
    rig = Rig(RigParams.from_index(machine_index(load_site(default_contract_path())), **real))  # the design rig (conftest)
    rig.settle(T0, {"heater": .72, "pump_1": .6, "chiller": .2, "pump_2": .6})
    x = np.array([*reversed(rig.T), rig.T_cold])
    err = drv = 0.0
    t = T0
    for k in range(int(2 * 3600 / 5)):
        d = {"heater": 0.9 if (k // 360) % 2 == 0 else 0.2, "pump_1": 0.6 if (k // 720) % 2 == 0 else 0.3,
             "chiller": 0.4 if (k // 180) % 2 == 0 else 0.0, "pump_2": 0.6}
        Ta1, Ta2 = ambient("site1", t), ambient("site2", t)
        dm = discrete_model(spec, th, 2.0 * d["pump_1"], Ta2 - x[spec.ix_cold], 5)
        u = np.array([0.0 if rig.ksd301_open else 300 * d["heater"], 60 * d["chiller"], Ta1, Ta2])
        for s in range(5):
            top_before = rig.T[-1]  # Rig.step reports T_drive for the top at the start of the step
            last = rig.step(t + s, 1.0, d)
        t += 5
        x = dm.A @ x + dm.B @ u + dm.c
        truth = np.array([*reversed(rig.T), rig.T_cold])
        err = max(err, float(np.abs(x - truth).max()))
        lc = loop_coeffs(spec, th, 2.0 * d["pump_1"])
        drv = max(drv, abs(affine(lc.T_drive, top_before, ambient("site1", t - 1), ambient("site2", t - 1))
                           + lc.c0 - last["T_drive"]))
    assert err < 0.1, err   # only ambient drift within 5 s and the Peltier linearisation differ
    assert drv < 1e-6, drv  # T_drive is rig_model.Rig.loop itself (affine in T_top and the ambients)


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
    th, truth = planner.est.theta, RigTheta.from_spec(spec)  # PlantSim runs rig_model with these values
    for k in ("UA_hot", "UA_leg", "UA_drive", "UA_cold_eff", "eta0"):
        v = getattr(truth, k)
        assert abs(getattr(th, k) - v) / v < 0.10, (k, getattr(th, k), v)


def _mpc(spec, **over):
    cfg = dict(load_json(CONFIG_DIR / "planner.json"))
    cfg.update(over)
    return RigMPC(spec, cfg, Tariff.load())


@pytest.mark.parametrize("cutoff", [None, True])
def test_mpc_heater_off_when_cutoff_tripped_or_unknown(spec, cutoff):
    mpc = _mpc(spec, horizon_s=3600, pump1_candidates=[0.6])
    plan = mpc.solve(state(spec, 50.0, 48.0, 11.0, mid=49.0), RigTheta.from_spec(spec), T0, 24.0, 23.0, 48.0, cutoff)
    assert plan.ok and plan.duties["heater_1"] == 0.0 and plan.rules["cutoff_forced_heater_off"]


def test_mpc_no_chiller_below_drive_threshold_and_duties_in_range(spec):
    mpc = _mpc(spec, horizon_s=3600)
    plan = mpc.solve(state(spec, 46.0, 44.0, 11.5, mid=45.0), RigTheta.from_spec(spec), T0, 24.0, 23.0, 44.0, False)
    assert plan.ok and plan.duties["chiller_1"] == 0.0 and plan.rules["chiller_gated_step0"]
    assert set(plan.duties) == {"heater_1", "pump_1", "chiller_1", "pump_2"}
    assert all(0.0 <= v <= 1.0 for v in plan.duties.values())
    assert plan.duties["pump_2"] == 0.6


def test_hot_ceiling_is_hard_T_max_mpc(spec):
    """Contract v4 carries control.T_max_mpc = 55 degC: a hard constraint."""
    cfg = load_json(CONFIG_DIR / "planner.json")
    b = Bands.from_config(spec, cfg)
    assert spec.T_max_mpc == 55.0 and b.hot_hi == 55.0 and b.hot_ceiling_plan == 55.0 - cfg["ceiling_margin_K"]
    # cheap night price, warm tank, cold tank asking for heat: the plan may not go past the ceiling
    mpc = _mpc(spec, horizon_s=3600 * 3, pump1_candidates=[0.6, 0.9])
    plan = mpc.solve(state(spec, 54.0, 52.0, 12.5, mid=53.5), RigTheta.from_spec(spec), T0 + 2 * 3600, 24.0, 23.0,
                     50.0, False)
    assert plan.ok and plan.T_pred[0, 1:].max() <= b.hot_ceiling_plan + 1e-6, plan.T_pred[0].max()
    assert not plan.rules["above_ceiling_heater_off"]


def test_above_the_ceiling_heater_off(spec):
    """Already above the plan ceiling with no flow (cools slowly): heater exactly 0 until under it."""
    plan = _mpc(spec, horizon_s=3600, pump1_candidates=[0.0]).solve(
        state(spec, 56.5, 53.0, 11.0, mid=55.0), RigTheta.from_spec(spec), T0, 24.0, 23.0, 50.0, False)
    assert plan.ok and plan.duties["heater_1"] == 0.0 and plan.rules["above_ceiling_heater_off"]


def test_mpc_bad_state_sends_nothing(spec):
    plan = _mpc(spec).solve(np.array([math.nan] + [50.0] * (spec.n_layers - 1) + [11.0]), RigTheta.from_spec(spec), T0, 24.0, 23.0, 48.0, False)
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
        if pol == "mpc":
            assert m["T_top_max"] <= 55.0 and m["above_T_max_mpc_s"] == 0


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


def test_gru_forecaster_refused_without_checkpoint():
    assert make_forecaster("persistence").name == "persistence"
    with pytest.raises(RuntimeError):
        make_forecaster("gru")


def test_mpc_starts_reheating_now_not_next_block(spec):
    """Regression (24 h PlantSim run, 2026-11-16): with move-blocking the plan always put the
    reheat in the next block and the receding horizon postponed it forever (cold tank at 22.5
    degC). From that stuck state the MPC must start heating at step 0."""
    mpc = _mpc(spec)
    x0 = state(spec, 40.3, 39.6, 16.6, mid=40.0)
    lc = loop_coeffs(spec, RigTheta.from_spec(spec), spec.flow_max_hot * 0.3)
    plan = mpc.solve(x0, RigTheta.from_spec(spec), T0 + 16 * 3600, 24.0, 23.0,
                     affine(lc.T_drive, 40.3, 24.0, 23.0), False)
    assert plan.ok and plan.duties["heater_1"] > 0.45, plan.duties
    assert plan.T_pred[0, 2] >= mpc.bands.gate_T_drive  # hot enough for the chiller within 10 min


def test_pump1_candidates_stay_inside_the_flowmeter_range(spec):
    """Contract v4: YF-S201 from 1.0 L/min (flow_max 2.0): a pump_1 duty that moves water is
    >= 0.55, else the settlement period would be unmetered; such a candidate is refused."""
    assert all(p == 0 or p * spec.flow_max_hot >= 1.1 * spec.flow_range_min
               for p in load_json(CONFIG_DIR / "planner.json")["pump1_candidates"])
    with pytest.raises(ValueError, match="YF-S201"):
        _mpc(spec, pump1_candidates=[0.0, 0.3, 0.6])


def test_peltier_gate_follows_the_stm32_hysteresis(spec):
    """T_drive (= meter_in_2.T_supply) at 45.5 degC: a running Peltier may stay on (cut below
    45), a stopped one may not start (release at 46)."""
    mpc = _mpc(spec, horizon_s=3600, pump1_candidates=[0.6])
    x0 = state(spec, 52.0, 50.0, 13.5, mid=51.0)
    off = mpc.solve(x0, RigTheta.from_spec(spec), T0, 24.0, 23.0, 45.5, False, chiller_on=False)
    on = mpc.solve(x0, RigTheta.from_spec(spec), T0, 24.0, 23.0, 45.5, False, chiller_on=True)
    assert off.ok and off.rules["chiller_gated_step0"] and off.duties["chiller_1"] == 0.0
    assert on.ok and not on.rules["chiller_gated_step0"]
    low = mpc.solve(x0, RigTheta.from_spec(spec), T0, 24.0, 23.0, 44.9, False, chiller_on=True)
    assert low.ok and low.duties["chiller_1"] == 0.0


def test_plan_aims_above_the_stm32_thresholds_not_at_them(spec):
    """Regression (6 h v4 PlantSim, 2026-11-16): planning T_drive exactly at 45.0 / 46.0 left the
    true inlet just under them (44.8: Peltier cut; then 45.84 for hours: never released, cold
    tank to 21.9 degC). The STM32 thresholds stay the requirement (step 0 checks the measured
    T_drive against 45 / 46); the plan keeps drive_plan_margin_K above them."""
    mpc = _mpc(spec)
    b, th = mpc.bands, RigTheta.from_spec(spec)
    assert (b.hold_T_drive, b.release_T_drive) == (45.0, 46.0)          # requirement, unchanged
    assert b.hold_plan_T_drive > b.hold_T_drive and b.gate_T_drive > b.release_T_drive
    # the stuck state of that run: inlet 45.84, Peltier off, cold tank above its band
    x0 = state(spec, 45.9, 44.0, 13.0, mid=44.6)
    plan = mpc.solve(x0, th, T0 + 2 * 3600, 24.0, 23.0, 45.84, False, chiller_on=False)
    lc = loop_coeffs(spec, th, spec.flow_max_hot * plan.duties["pump_1"])
    drive1 = affine(lc.T_drive, plan.T_pred[0, 1], 24.0, 23.0)
    assert plan.ok and plan.rules["chiller_gated_step0"]                  # 45.84 < 46: not yet
    assert drive1 >= b.gate_T_drive - 1e-6, drive1                       # but heated past 46 now
    # Peltier running at 46.2: the end of step 0 is planned >= 45.5, not at 45.0
    on = mpc.solve(state(spec, 46.3, 44.5, 11.0, mid=45.2), th, T0 + 2 * 3600, 24.0, 23.0, 46.2, False,
                   chiller_on=True)
    if on.duties["chiller_1"] > 0:
        lc = loop_coeffs(spec, th, spec.flow_max_hot * on.duties["pump_1"])
        assert affine(lc.T_drive, on.T_pred[0, 1], 24.0, 23.0) >= b.hold_plan_T_drive - 1e-6


def test_peltier_stays_available_in_plantsim(spec):
    """2 h in PlantSim from the warm start: the hot tank no longer coasts below the Peltier
    release (Mayssam, 2026-11-16: tank coasting to ~44 degC), the STM32 never cuts the
    Peltier after the first decision, the cold tank stays in band."""
    r = run("mpc", 2.0, 7, T0, Tariff.load(), Tariff.load(CONFIG_DIR / "tariff.flat.json"))
    m = r["metrics"]
    assert m["decision_failures"] == 0
    assert m["interlock_windows"]["chiller_inhibit"] == 0, m["interlock_windows"]
    assert m["in_band_s"]["cold"] >= 0.95 * m["time_s"], m["in_band_s"]
    assert min(row["T_top"] for row in r["series"]) >= 45.5
    assert m["solve_time_s"]["max"] < 20.0
