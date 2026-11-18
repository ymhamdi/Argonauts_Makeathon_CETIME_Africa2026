"""Decided in docs/uart.md section 7 (Mayssam, 2026-11-15; Haffouz to confirm on hardware):
Q_cold computed by node 2's ESP32 from meter_in_2, the 5 s window aggregation per
variable, the setpoint keep-alive / timeout and the boot_safe duties, the control mode."""
import pytest

from argosec.siteconfig import (CONTRACT_DIR, CONTROL_MODES, check_heartbeat_values, check_values,
                                evaluate_formula, formula_names, load_site, machine_index, validate_site)
from argosec.window import aggregate, window_estimates

VALID = CONTRACT_DIR / "site.example.json"


@pytest.fixture
def dep():
    return load_site(VALID)


def machine(dep, mid):
    return next(m for s in dep["sites"] for m in s["machines"] if m["id"] == mid)


def var(dep, tname, name):
    return next(v for v in dep["machine_types"][tname]["variables"] if v["name"] == name)


# ----------------------------------------------------------------------------- Q_cold
def test_q_cold_is_cop_times_the_heat_received_by_meter_in_2(dep):
    specs = machine_index(dep)["chiller_1"]["var_specs"]
    assert specs["Q_drive"]["formula"] == "meter.flow / 60 * meter.rho * meter.c_p * (meter.T_supply - meter.T_return)"
    assert specs["COP_used"]["formula"] == "COP_nominal"
    assert specs["Q_cold"]["formula"] == "COP_used * Q_drive"
    for v in ("Q_drive", "COP_used", "Q_cold"):
        assert (specs[v]["kind"], specs[v]["agg"]) == ("estimated", "formula"), v
    assert machine_index(dep)["chiller_1"]["meter"] == "meter_in_2"


def test_esp32_estimates_from_the_signed_meter_window():
    idx = machine_index(load_site(VALID))
    window = {"chiller_1": {"P_peltier": 57.6, "duty": 0.96},       # T_drive: shared meter_in_2.T_supply
              "meter_in_2": {"flow": 1.2, "T_supply": 54.2, "T_return": 44.5}}
    est = window_estimates("chiller_1", idx, window)
    q_drive = 1.2 / 60 * 1.0 * 4186 * (54.2 - 44.5)            # m_dot * c_p * dT = 812.1 W
    assert est["Q_drive"] == pytest.approx(q_drive)
    assert est["COP_used"] == 0.7                               # COP_nominal in force, signed with Q_cold
    assert est["Q_cold"] == pytest.approx(0.7 * q_drive)
    assert check_values(idx["chiller_1"]["var_specs"], {**window["chiller_1"], **est}) is None
    # no flowmeter value in the window -> no Q_drive, no Q_cold (never a guess)
    window["meter_in_2"]["flow"] = None
    assert window_estimates("chiller_1", idx, window) == {"Q_drive": None, "COP_used": 0.7, "Q_cold": None}


def test_a_refined_cop_changes_new_values_only():
    """RLS refines COP_nominal in site.json: new windows sign the new COP_used; a past
    signed packet carries the COP it was computed with, so it stays verifiable."""
    dep = load_site(VALID)
    window = {"meter_in_2": {"flow": 1.2, "T_supply": 54.2, "T_return": 44.5}}
    before = window_estimates("chiller_1", machine_index(dep), window)
    machine(dep, "chiller_1")["params"]["COP_nominal"]["value"] = 0.62
    after = window_estimates("chiller_1", machine_index(dep), window)
    assert before["Q_drive"] == after["Q_drive"]
    assert (before["COP_used"], after["COP_used"]) == (0.7, 0.62)
    assert before["Q_cold"] / before["COP_used"] == pytest.approx(after["Q_cold"] / after["COP_used"])


def test_formula_language_is_plain_arithmetic():
    assert formula_names("meter.flow / 60 * (meter.T_supply - meter.T_return) * c_p") == \
        {"meter.flow", "meter.T_supply", "meter.T_return", "c_p"}
    for bad in ("__import__('os')", "a ** 2", "max(a, b)", "other.flow", "a if b else c"):
        with pytest.raises(ValueError):
            formula_names(bad)
    assert evaluate_formula("-(a - b) / 2", {"a": 1, "b": 5}) == 2
    assert evaluate_formula("a / b", {"a": 1, "b": 0}) is None
    assert evaluate_formula("a * meter.x", {"a": 2}) is None


def test_formula_type_checks(dep):
    var(dep, "chiller", "Q_drive")["formula"] = "Q_cold / COP_used"          # Q_cold -> Q_drive -> Q_cold
    var(dep, "chiller", "COP_used")["formula"] = "meter.pressure"
    var(dep, "pump", "P_pump")["formula"] = "max(P_nominal, duty)"
    errs = validate_site(dep)
    assert "machine type chiller: formula of Q_cold depends on itself" in errs
    assert "machine type chiller: formula of Q_drive depends on itself" in errs
    assert "machine type chiller: formula of COP_used names unknown meter.pressure" in errs
    assert any(e.startswith("machine type pump: formula of P_pump: only + - * /") for e in errs)


def test_meter_formulas_need_the_meter_of_the_machines_own_port_on_the_same_board(dep):
    s2 = next(s for s in dep["sites"] if s["id"] == "site2")
    s2["ports"] = []
    dep["pipes"] = [p for p in dep["pipes"] if p["id"] != "pipe_12"]
    assert ("chiller_1: Q_drive use meter.<x> (the pipe meter on the machine's site port), but chiller_1 is "
            "on 0 ports of site2") in validate_site(dep)
    dep = load_site(VALID)
    machine(dep, "meter_in_2")["device"] = "esp32-04"          # same site, another board
    assert ("chiller_1: meter_in_2 must be on the same board (esp32-02): its ESP32 computes Q_drive from the "
            "meter's window values") in validate_site(dep)


# ----------------------------------------------------------------------------- 5 s window
def test_window_aggregation_is_decided_per_variable(dep):
    idx = machine_index(dep)
    agg = {(m, v): s["agg"] for m, i in idx.items() for v, s in i["var_specs"].items()}
    for (m, v), a in agg.items():
        unit, kind = idx[m]["var_specs"][v]["unit"], idx[m]["var_specs"][v]["kind"]
        if v == "duty":
            assert a == "last", (m, v)
        elif unit == "bool":
            assert a == "any", (m, v)                      # cutoff_tripped: true if true at any sample
        elif a != "formula":
            assert unit in ("degC", "W", "L/min", "m/s2", "V") and a == "mean", (m, v)
        else:
            assert kind == "estimated" and m.endswith("chiller_1"), (m, v)


def test_aggregate_mean_last_any():
    specs = machine_index(load_site(VALID))["heater_1"]["var_specs"]
    samples = [{"P_heater": 300.0, "duty": 0.8, "cutoff_tripped": False},
               {"P_heater": None, "duty": 0.85, "cutoff_tripped": True},     # one trip in the window
               {"P_heater": 290.0, "duty": 0.9, "cutoff_tripped": False}]
    assert aggregate(samples, specs) == {"P_heater": 295.0, "duty": 0.9, "cutoff_tripped": True}
    assert aggregate([{"P_heater": None, "duty": None}], specs) == {"P_heater": None, "duty": None}
    pump = machine_index(load_site(VALID))["pump_1"]["var_specs"]
    assert aggregate([{"flow_rate": 1.2, "duty": 0.6}], pump) == {"duty": 0.6}   # shared: never sent


def test_agg_rules(dep):
    var(dep, "heater", "cutoff_tripped")["agg"] = "mean"
    var(dep, "heater", "P_heater")["agg"] = "any"
    var(dep, "chiller", "T_drive")["agg"] = "formula"
    errs = validate_site(dep)
    assert "machine type heater: cutoff_tripped is bool, it cannot be averaged over the window (use 'any' or 'last')" in errs
    assert "machine type heater: P_heater agg 'any' is only for bool" in errs
    assert "machine type chiller: T_drive agg 'formula' (computed from the window values) needs kind estimated" in errs


# ----------------------------------------------------------------------------- setpoints / mode
def test_control_timings_and_boot_safe_duties(dep):
    assert {k: v for k, v in dep["control"].items() if k != "description"} == \
        {"decision_period_s": 300, "setpoint_keepalive_s": 10, "setpoint_timeout_s": 60, "setpoint_request_stale_s": 900,
         "T_max_mpc": 55, "T_safe_trip": 55}
    idx = machine_index(dep)
    boot = {m: i["params"]["duty_boot_safe"] for m, i in idx.items() if "duty_boot_safe" in i["params"]}
    assert {m: d for m, d in boot.items() if not m.startswith("twin_")} == \
        {"heater_1": 0, "pump_1": 0.3, "pump_2": 0.3, "chiller_1": 0}
    assert set(boot) == {m for m, i in idx.items() if "duty" in i["variables"]}   # every actuator has one


def test_control_timings_must_make_sense(dep):
    dep["control"]["setpoint_keepalive_s"] = 60
    dep["control"]["decision_period_s"] = 5
    errs = validate_site(dep)
    assert any(e.startswith("control: setpoint_keepalive_s (60) must be below setpoint_timeout_s (60)") for e in errs)
    assert "control: decision_period_s must not be shorter than setpoint_keepalive_s" in errs
    machine(dep, "pump_1")["params"]["duty_boot_safe"]["value"] = 1.3
    assert any(e.startswith("pump_1.params.duty_boot_safe") for e in validate_site(dep))


def test_keeper_stale_limit_must_cover_a_decision_period(dep):
    dep["control"]["setpoint_request_stale_s"] = 120          # < decision_period_s 300
    errs = validate_site(dep)
    assert any(e.startswith("control: setpoint_request_stale_s (120) must not be shorter than decision_period_s")
               for e in errs)
    dep["control"].update(setpoint_request_stale_s=60, decision_period_s=60)
    assert "control: setpoint_request_stale_s must be longer than setpoint_timeout_s" in validate_site(dep)
    del dep["control"]["setpoint_request_stale_s"]
    assert any("setpoint_request_stale_s" in e for e in validate_site(dep))   # required


def test_heartbeat_carries_only_the_control_mode():
    assert CONTROL_MODES == ("boot_safe", "remote", "local_fallback", "safe")       # index = UART code
    for ok in ({}, {"mode": "remote"}, {"mode": "local_fallback"}, {"mode": "boot_safe"}, {"mode": None}):
        assert check_heartbeat_values(ok) is None, ok
    assert check_heartbeat_values({"mode": "auto"}) ==         "mode 'auto' is not one of boot_safe, remote, local_fallback, safe"
    assert check_heartbeat_values({"P_heater": 300.0}) ==         "a heartbeat carries only 'mode' (and 'trip' in mode safe), not 'P_heater'"
    # mode safe says why it tripped (the STM32 latched reason), and only mode safe does
    for ok in ({"mode": "safe"}, {"mode": "safe", "trip": "leak"}, {"mode": "safe", "trip": "overheat"}):
        assert check_heartbeat_values(ok) is None, ok
    assert check_heartbeat_values({"mode": "remote", "trip": "leak"}) == "'trip' only comes with mode safe"
    assert check_heartbeat_values({"mode": "safe", "trip": "fire"}) == "trip 'fire' is not one of leak, overheat"


def test_telemetry_never_carries_strings(dep):
    specs = machine_index(dep)["heater_1"]["var_specs"]
    assert check_values(specs, {"P_heater": "301"}) == "P_heater [W] must be a number, not a str"
    assert check_values(specs, {"cutoff_tripped": "true"}) == "cutoff_tripped [bool] must be true/false"
    assert check_values(specs, {"mode": "remote"}) == "unknown variable 'mode'"
