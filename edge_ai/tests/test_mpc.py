import math

import numpy as np
import pytest

from conftest import TRUE_THETA, tou_price
from edge_ai.config import DEFAULT_SITE, make_site
from edge_ai.mpc import HeatMPC, MPCConfig, MPCInputs
from edge_ai.state import ThreeStageState

H = 24


def T0(site, hot, cold):
    return np.array([hot] * site.n_hot + [cold] * site.n_cold, float)


def inputs(site=DEFAULT_SITE, **kw):
    a = dict(T0=T0(site, 50.0, 14.0), theta=TRUE_THETA, price=tou_price(H), T_amb_hot=25.0,
             T_amb_cold=25.0, d_cold=10.0, cutoff_tripped=False)
    a.update(kw)
    return MPCInputs(**a)


def drive_ok(site, r, tol=1e-3):
    top = r.T_pred[:, 0] + site.chiller.T_drive_offset
    on = r.chiller_on
    return np.all(top[1:][on] >= site.chiller.T_drive_min - tol) and np.all(top[:-1][on][1:] >= site.chiller.T_drive_min - tol)


def test_nominal_solve_respects_bounds(site):
    r = HeatMPC(site).solve(inputs())
    assert r.ok and r.solver == "HIGHS"
    assert r.max_safety_violation_K < 1e-6 and r.max_use_violation_K < 1e-6
    assert np.all(r.P_heater <= site.heater.P_max + 1e-6) and np.all(r.P_heater >= 0)
    assert drive_ok(site, r)
    assert np.all(r.Q_drive <= site.chiller.Q_drive_max + 1e-6)
    assert np.all(r.Q_drive[~r.chiller_on] == 0) and np.all(r.Q_cold[~r.chiller_on] == 0)
    assert set(r.duties) == {site.heater.machine_id, site.pump_1.machine_id, site.chiller.machine_id}
    assert all(0.0 <= v <= 1.0 for v in r.duties.values())


def test_cutoff_tripped_forces_zero_heater(site):
    r = HeatMPC(site).solve(inputs(cutoff_tripped=True))
    assert r.ok and np.all(r.P_heater == 0.0)
    assert r.duties[site.heater.machine_id] == 0.0


def test_unknown_cutoff_is_treated_as_tripped(site):
    r = HeatMPC(site).solve(inputs(cutoff_tripped=None))
    assert r.ok and np.all(r.P_heater == 0.0)
    assert any("cutoff_tripped unknown" in n for n in r.notes)


def test_chiller_waits_for_drive_temperature(site):
    r = HeatMPC(site).solve(inputs(T0=T0(site, 30.0, 15.0)))
    assert r.ok
    assert not r.chiller_on[0]
    assert drive_ok(site, r)
    assert r.chiller_on.any()  # it heats up and then runs


def test_measured_t_drive_blocks_first_step(site):
    r = HeatMPC(site).solve(inputs(T_drive_meas=site.chiller.T_drive_min - 1.0, flow_meas_lpm=1.0))
    assert r.ok and not r.chiller_on[0]


def test_stagnant_pipe_t_drive_is_not_trusted(site):
    """No flow: T_drive shows the cooled pipe, not the tank -> predicted from T_top instead."""
    r = HeatMPC(site).solve(inputs(T_drive_meas=site.chiller.T_drive_min - 10.0, flow_meas_lpm=0.0))
    assert r.ok and any("pipe stagnant" in n for n in r.notes)


def test_shifts_heating_out_of_peak(site):
    r = HeatMPC(site).solve(inputs())
    price = tou_price(H)
    e_peak = r.P_heater[price > 0.3].mean()
    e_off = r.P_heater[price < 0.3].mean()
    assert e_peak < e_off


def test_fixed_schedule_is_convex_and_matches_milp(site):
    m = HeatMPC(site)
    r = m.solve(inputs())
    q = m.solve(inputs(chiller_schedule=r.chiller_on))
    assert q.ok and q.solver in ("OSQP", "CLARABEL")
    assert q.energy_cost == pytest.approx(r.energy_cost, rel=0.02)


def test_bad_state_returns_safe_fallback(site):
    bad = T0(site, 50.0, 10.0)
    bad[0] = math.nan
    r = HeatMPC(site).solve(inputs(T0=bad))
    assert not r.ok and np.all(r.P_heater == 0) and not r.chiller_on.any()


def test_missing_pump2_entirely_does_not_crash(site):
    st = ThreeStageState(site)
    tel = {"tank_hot_1": {v: 50.0 - i for i, v in enumerate(site.tank_hot.node_vars)}, "tank_cold_1": {"T_cold": 12.0},
           "heater_1": {"P_heater": 0.0, "cutoff_tripped": False}, "chiller_1": {"T_drive": 50.0}}
    for k in range(5):  # no meters, no pump_1/pump_2 at all, no T_amb
        st.update(tel, 5.0 * k)
    r = HeatMPC(site).solve(st.mpc_inputs(price=tou_price(H)))
    assert r.ok
    sp = r.setpoint_requests()
    assert site.pump_2.machine_id not in sp
    assert all(set(v) == {"value", "plan_id"} for v in sp.values())


def test_short_profiles_are_held_to_horizon(site):
    r = HeatMPC(site).solve(inputs(price=[0.1, 0.5], d_cold=[0.0, 5.0, 10.0]))
    assert r.ok and len(r.P_heater) == H


def test_hot_plan_never_above_55(site):
    """A4: the MPC's hot-tank bound is <= 55 degC; it never leans on the 59/60 degC cutoffs."""
    r = HeatMPC(site).solve(inputs(T0=T0(site, 53.0, 14.0), price=np.full(H, 0.01)))  # cheap heat: tempting
    assert r.ok and r.T_pred[:, : site.n_hot].max() <= 55.0 + 1e-3


def test_cold_plan_backs_off_15K(site):
    r = HeatMPC(site).solve(inputs(T0=T0(site, 52.0, 10.0), d_cold=30.0))
    assert r.ok and r.T_pred[1:, -1].max() <= site.tank_cold.use.hi - 1.5 + 1e-3


def test_three_layer_contract_site_also_solves():
    s3 = make_site(3)
    r = HeatMPC(s3).solve(inputs(s3, T0=T0(s3, 50.0, 14.0)))
    assert r.ok and r.T_pred.shape[1] == 4


def test_pump_duty_uses_calibration_curve(site):
    r = HeatMPC(site).solve(inputs(T0=T0(site, 52.0, 13.0), d_cold=30.0))
    assert r.ok and r.chiller_on[0]
    flow = site.pump_1.flow_from_duty(r.duties[site.pump_1.machine_id])
    assert flow >= site.chiller.min_run_flow_lpm - 1e-9
