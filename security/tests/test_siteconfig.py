import copy

import pytest

from argosec.siteconfig import (CONTRACT_DIR, check_values, device_machines, device_site, load_site,
                                machine_index, pipes, resolve_machine, site_hash, twins, validate_site)

VALID = CONTRACT_DIR / "site.example.json"
INVALID = CONTRACT_DIR / "site.invalid.example.json"
INVALID_PIPE = CONTRACT_DIR / "site.invalid-pipe.example.json"
INVALID_UNITS = CONTRACT_DIR / "site.invalid-units.example.json"
KIDS = {"esp32-01", "esp32-02", "esp32-03"}


@pytest.fixture
def dep():
    return load_site(VALID)


def site(dep, sid):
    return next(s for s in dep["sites"] if s["id"] == sid)


def machine(dep, mid):
    return next(m for s in dep["sites"] for m in s["machines"] if m["id"] == mid)


def test_example_passes(dep):
    assert validate_site(dep, known_kids=KIDS) == []


def test_three_sites_and_binding(dep):
    assert [s["id"] for s in dep["sites"]] == ["site1", "site2", "site3"]
    assert [s["source"] for s in dep["sites"]] == ["measured", "measured", "simulated"]
    assert device_site(dep) == {"esp32-01": "site1", "esp32-02": "site2", "esp32-03": "site3"}
    assert device_machines(dep) == {
        "esp32-01": ["ambient_1", "heater_1", "meter_out_1", "pump_1", "tank_hot_1", "teg_1"],
        "esp32-02": ["ambient_2", "chiller_1", "meter_in_2", "pump_2", "tank_cold_1"],
        "esp32-03": ["ambient_3", "meter_in_3", "twin_chiller_1", "twin_heater_1", "twin_tank_cold_1",
                     "twin_tank_hot_1"],
    }


def test_demo5_invalid_example_fails_on_temperature_across_the_pipe():
    errs = validate_site(load_site(INVALID), known_kids=KIDS)
    assert len(errs) == 1
    assert "pipe_12" in errs[0] and "chiller_1" in errs[0] and ">= 75" in errs[0]
    assert "55" in errs[0] and "TEMPERATURE" in errs[0]


def test_invalid_pipe_example_fails_on_carrier_mismatch():
    errs = validate_site(load_site(INVALID_PIPE), known_kids=KIDS)
    assert errs == ["pipe pipe_13 (site1.out -> site3.in_cold, heat): carrier mismatch - "
                    "pipe carries heat but site3.in_cold is a cold port"]


def test_pipes_resolved(dep):
    p12, p13 = pipes(dep)
    assert (p12.id, p12.from_meter, p12.to_meter, p12.settlement_type) == \
        ("pipe_12", "meter_out_1", "meter_in_2", "settlement")
    assert p12.tolerance_pct == 10.0  # expected loss 5 % + default margin 5 %
    assert (p13.kind, p13.to_meter, p13.settlement_type) == ("virtual", "meter_in_3", "settlement_sim")
    assert pipes(dep, margin_pct=2)[0].tolerance_pct == 7.0


def test_explicit_tolerance(dep):
    dep["pipes"][0]["tolerance_pct"] = 12.5
    assert validate_site(dep) == [] and pipes(dep)[0].tolerance_pct == 12.5
    dep["pipes"][0]["tolerance_pct"] = 1
    assert any("tolerance_pct below expected_loss_pct" in e for e in validate_site(dep))


def test_physical_pipe_to_twin_rejected(dep):
    dep["pipes"][1]["kind"] = "physical"
    assert any("physical pipe cannot reach the simulated site site3" in e for e in validate_site(dep))


def test_virtual_pipe_between_measured_sites_rejected(dep):
    dep["pipes"][0]["kind"] = "virtual"
    assert any("virtual pipes are for twin sites" in e for e in validate_site(dep))


def test_pipe_direction_and_unknown_port(dep):
    dep["pipes"][0]["from"] = "site2.in"
    dep["pipes"][1]["to"] = "site3.nowhere"
    errs = validate_site(dep)
    assert any("site2.in is an 'in' port, expected 'out'" in e for e in errs)
    assert any("unknown port 'site3.nowhere'" in e for e in errs)


def test_one_kid_one_site(dep):
    machine(dep, "chiller_1")["device"] = "esp32-01"
    assert any("esp32-01 signs for machines in several sites" in e for e in validate_site(dep))


def test_unknown_device(dep):
    errs = validate_site(dep, known_kids={"esp32-01", "esp32-02"})
    assert any("esp32-03" in e and "no public key" in e for e in errs)


def test_link_cannot_cross_sites(dep):
    site(dep, "site1")["links"].append({"from": "tank_hot_1", "to": "chiller_1", "carrier": "heat"})
    assert any("not in site1 (between sites, declare a pipe)" in e for e in validate_site(dep))


def test_carrier_mismatch_in_link(dep):
    site(dep, "site2")["links"].append({"from": "chiller_1", "to": "pump_2", "carrier": "cold"})
    assert any("pump_2 has no 'cold' input" in e for e in validate_site(dep))


def test_cold_must_be_cold_enough(dep):
    machine(dep, "chiller_1")["params"]["T_cold_nominal"]["value"] = 25
    assert any("<= 18" in e for e in validate_site(dep))


def test_meter_needs_flow_and_temperatures(dep):
    dep["machine_types"]["pipe_meter"]["variables"] = [{"name": "flow", "unit": "L/min", "kind": "measured",
                                                        "agg": "mean"}]
    errs = validate_site(dep)
    assert any("machine type pipe_meter: needs variable T_supply [degC]" in e for e in errs)


def test_port_meter_must_be_a_meter_of_the_same_site(dep):
    site(dep, "site2")["ports"][0]["meter"] = "pump_2"
    site(dep, "site1")["ports"][0]["meter"] = "meter_in_2"
    errs = validate_site(dep)
    assert any("meter pump_2 is not a pipe_meter" in e for e in errs)
    assert any("meter meter_in_2 belongs to site2, not site1" in e for e in errs)


def test_twin_rules(dep):
    assert twins(dep)["twin_heater_1"] == "heater_1"
    machine(dep, "heater_1")["twin_of"] = "chiller_1"          # twin_of on a measured site
    machine(dep, "twin_tank_hot_1")["twin_of"] = "boiler_9"    # unknown
    machine(dep, "twin_chiller_1")["twin_of"] = "twin_heater_1"  # twin of a twin
    errs = validate_site(dep)
    assert any("heater_1: twin_of is only allowed in a simulated site" in e for e in errs)
    assert any("twin_tank_hot_1: twin_of unknown machine 'boiler_9'" in e for e in errs)
    assert any("twin_chiller_1: twin_of twin_heater_1 must be a measured machine" in e for e in errs)


def test_machine_ids_unique_across_sites(dep):
    machine(dep, "pump_2")["id"] = "pump_1"
    assert any("duplicate machine id 'pump_1'" in e for e in validate_site(dep))


def test_reserved_machine_id(dep):
    machine(dep, "pump_1")["id"] = "settlement"
    assert any("reserved" in e for e in validate_site(dep))


def test_schema_errors_reported(dep):
    del dep["sites"][0]["machines"][0]["device"]
    dep["carriers"].append("steam")
    dep["sites"][2]["source"] = "imagined"
    errs = validate_site(dep)
    assert errs and all(e.startswith("schema:") for e in errs)


def test_hash_ignores_formatting_but_not_content(dep):
    h = site_hash(dep)
    reordered = dict(reversed(list(copy.deepcopy(dep).items())))
    assert site_hash(reordered) == h
    dep["pipes"][0]["expected_loss_pct"] = 6
    assert site_hash(dep) != h


def test_machine_index(dep):
    idx = machine_index(dep)
    assert idx["heater_1"] | {} == {**idx["heater_1"], "site": "site1", "source": "measured", "device": "esp32-01",
                                    "power_vars": ["P_heater"], "twin_of": None}
    assert idx["twin_heater_1"]["source"] == "simulated" and idx["twin_heater_1"]["twin_of"] == "heater_1"
    assert idx["chiller_1"]["power_vars"] == ["P_peltier", "Q_cold", "Q_drive"]
    assert idx["meter_in_2"]["params"] == {"c_p": 4186, "rho": 1.0, "flow_range_min": 1.0}   # YF-S201
    # meter.<x> in the chiller's formulas = the pipe meter on its site port
    assert (idx["chiller_1"]["meter"], idx["twin_chiller_1"]["meter"], idx["heater_1"]["meter"]) == \
        ("meter_in_2", "meter_in_3", None)


# ----------------------------------------------------------------------------- types / units
EXPECTED_VARS = {
    "heater_1": {"P_heater": "W", "duty": "ratio", "cutoff_tripped": "bool"},
    "tank_hot_1": {"T_top": "degC", "T_upper": "degC", "T_lower": "degC", "T_bot": "degC",   # v4: 4 layers
                   "leak": "bool"},                                         # + drip-tray leak sensor (status)
    "pump_1": {"flow_rate": "L/min", "P_pump": "W", "duty": "ratio", "vib_rms": "m/s2"},
    "pump_2": {"flow_rate": "L/min", "P_pump": "W", "duty": "ratio", "vib_rms": "m/s2"},
    "teg_1": {"V_teg": "V"},
    "chiller_1": {"T_drive": "degC", "P_peltier": "W", "duty": "ratio", "Q_drive": "W", "COP_used": "ratio",
                  "Q_cold": "W"},
    "tank_cold_1": {"T_cold": "degC"},
    "meter_out_1": {"flow": "L/min", "T_supply": "degC", "T_return": "degC"},
    "meter_in_2": {"flow": "L/min", "T_supply": "degC", "T_return": "degC"},
    "ambient_1": {"T_amb": "degC"}, "ambient_2": {"T_amb": "degC"}, "ambient_3": {"T_amb": "degC"},
}


def test_variables_and_units_come_from_the_machine_type(dep):
    idx = machine_index(dep)
    for mid, want in EXPECTED_VARS.items():
        assert idx[mid]["variables"] == want, mid
    for twin, real in twins(dep).items():
        assert idx[twin]["variables"] == idx[real]["variables"]
    kinds = {n: s["kind"] for n, s in idx["chiller_1"]["var_specs"].items()}
    assert kinds == {"T_drive": "measured", "P_peltier": "estimated", "duty": "measured", "Q_drive": "estimated",
                     "COP_used": "estimated", "Q_cold": "estimated"}
    assert idx["heater_1"]["var_specs"]["duty"]["range"] == [0, 1]
    assert idx["heater_1"]["var_specs"]["P_heater"]["kind"] == "measured"               # INA226
    assert idx["pump_1"]["var_specs"]["vib_rms"]["optional"] and idx["teg_1"]["var_specs"]["V_teg"]["optional"]
    # T_drive is the pipe inlet probe: signed once, by meter_in_2 (same board)
    assert idx["chiller_1"]["shared"] == {"T_drive": "meter_in_2.T_supply"}
    assert idx["twin_chiller_1"]["shared"] == {"T_drive": "meter_in_3.T_supply"}


def test_parameters_carry_unit_and_provenance(dep):
    tank = machine(dep, "tank_hot_1")["params"]
    assert tank["volume_m3"] == {"value": 0.001, "unit": "m3", "source": "datasheet", "to_measure": True,
                                 "note": "1 L thermos, pre-filled with hot water (rig as built)"}
    leak = machine_index(dep)["tank_hot_1"]["var_specs"]["leak"]
    assert (leak["unit"], leak["kind"], leak["agg"], leak["optional"]) == ("bool", "status", "any", True)
    cold = machine(dep, "tank_cold_1")["params"]["volume_m3"]
    assert (cold["value"], cold["source"], cold["to_measure"]) == (0.00033, "design", True)   # 33 cl can (rig as built)
    assert tank["UA_loss"] == {"value": 0.5, "unit": "W/K", "estimated_by": "rls"}
    ch = machine(dep, "chiller_1")["params"]
    assert ch["COP_nominal"] == {"value": 0.7, "unit": "ratio", "estimated_by": "rls"}
    assert ch["T_drive_min"] == {"value": 45, "unit": "degC", "source": "datasheet"}


def test_ports_take_their_temperature_from_parameters(dep):
    r = resolve_machine(dep, machine(dep, "chiller_1"))
    assert r["inputs"] == [{"carrier": "heat", "T_in_min": 45}, {"carrier": "elec"}]
    assert r["outputs"] == [{"carrier": "cold", "T_out": 12}]
    assert resolve_machine(dep, machine(dep, "tank_cold_1"))["inputs"] == [{"carrier": "cold", "T_in_max": 18}]


def test_invalid_units_example_fails_on_the_parameter_unit():
    assert validate_site(load_site(INVALID_UNITS), known_kids=KIDS) == [
        "tank_hot_1.params.volume_m3: unit 'L/min' but type tank declares 'm3'"]


def test_unit_outside_the_vocabulary_is_a_schema_error(dep):
    machine(dep, "tank_hot_1")["params"]["volume_m3"]["unit"] = "L"
    dep["machine_types"]["ambient"]["variables"][0]["unit"] = "\u00b0C"
    errs = validate_site(dep)
    assert errs and all(e.startswith("schema:") for e in errs)
    assert any("volume_m3/unit" in e for e in errs) and any("ambient/variables/0/unit" in e for e in errs)


def test_parameter_needs_exactly_one_provenance(dep):
    machine(dep, "tank_hot_1")["params"]["UA_loss"]["source"] = "datasheet"   # both
    del machine(dep, "chiller_1")["params"]["T_drive_min"]["source"]           # neither
    errs = validate_site(dep)
    assert errs and all(e.startswith("schema:") for e in errs)
    assert any("UA_loss" in e for e in errs) and any("T_drive_min" in e for e in errs)


def test_instance_type_and_variant(dep):
    machine(dep, "pump_1")["type"] = "boiler"
    del machine(dep, "tank_hot_1")["variant"]
    machine(dep, "tank_cold_1")["variant"] = "warm"
    machine(dep, "heater_1")["variant"] = "big"
    errs = validate_site(dep)
    assert any("pump_1: unknown machine type 'boiler'" in e for e in errs)
    assert any('tank_hot_1: type tank has variants (cold_mixed, hot_stratified): set "variant"' in e for e in errs)
    assert any("tank_cold_1: unknown variant 'warm' of type tank" in e for e in errs)
    assert any("heater_1: unknown variant 'big' of type heater (it has none)" in e for e in errs)


def test_parameter_presence_and_plausibility(dep):
    """Ons's step-5 physical checks, now driven by the type templates."""
    tank = machine(dep, "tank_hot_1")["params"]
    del tank["UA_loss"]
    tank["volume_m3"]["value"] = 0
    tank["colour"] = {"value": 1, "unit": "ratio", "source": "design"}
    machine(dep, "heater_1")["params"]["T_out_nominal"]["value"] = 65     # > T_max 60
    machine(dep, "chiller_1")["params"]["COP_nominal"]["value"] = -0.2
    errs = validate_site(dep)
    assert "tank_hot_1.params.UA_loss: missing (required by type tank, unit W/K)" in errs
    assert "tank_hot_1.params.volume_m3: 0 m3 must be > 0" in errs
    assert "tank_hot_1.params.colour: unknown parameter for type tank" in errs
    assert "heater_1: T_out_nominal (65) must be <= T_max (60)" in errs
    assert "chiller_1.params.COP_nominal: -0.2 ratio must be > 0" in errs


def test_type_template_rules(dep):
    t = dep["machine_types"]
    t["tank"]["variants"]["hot_stratified"]["variables"].append({"name": "T_top", "unit": "degC", "kind": "measured",
                                                                 "agg": "mean"})
    t["chiller"]["inputs"][0]["T_in_min"] = "T_nowhere"
    t["chiller"]["rules"].append(["COP_nominal", "<", "T_max"])
    next(v for v in t["chiller"]["variables"] if v["name"] == "Q_cold").pop("formula")
    t["heater"]["variables"][2]["range"] = [0, 1]
    errs = validate_site(dep)
    assert "machine type tank/hot_stratified: duplicate variable 'T_top'" in errs
    assert "machine type chiller: inputs T_in_min names unknown parameter 'T_nowhere'" in errs
    assert "machine type chiller: rule [COP_nominal < T_max] compares ratio with degC" in errs
    assert "machine type chiller: estimated variable Q_cold needs a formula" in errs
    assert "machine type heater: cutoff_tripped is bool, it cannot have a range" in errs


def test_one_ambient_sensor_per_site(dep):
    site(dep, "site2")["machines"] = [m for m in site(dep, "site2")["machines"] if m["type"] != "ambient"]
    assert "site2: needs exactly one ambient machine (T_amb per site), has 0" in validate_site(dep)


def test_twin_must_have_the_same_type_and_variant(dep):
    machine(dep, "twin_tank_cold_1")["twin_of"] = "tank_hot_1"
    assert ("twin_tank_cold_1: twin_of tank_hot_1 must have the same type (tank/hot_stratified), "
            "not tank/cold_mixed") in validate_site(dep)


def test_check_values_names_units_ranges(dep):
    heater = machine_index(dep)["heater_1"]["var_specs"]
    assert check_values(heater, {"P_heater": 280.5, "duty": 0.9, "cutoff_tripped": False}) is None
    assert check_values(heater, {"P_heater": None, "cutoff_tripped": None}) is None   # missing sensor
    assert check_values(heater, {}) is None                                          # heartbeat
    assert check_values(heater, {"P_el": 280.5}) == "unknown variable 'P_el'"
    assert check_values(heater, {"cutoff_tripped": 0}) == "cutoff_tripped [bool] must be true/false"
    assert check_values(heater, {"P_heater": True}) == "P_heater [W] must be a number, not a bool"
    assert check_values(heater, {"duty": 1.2}) == "duty=1.2 outside [0, 1] ratio"



# ----------------------------------------------------------------------------- sensors (Haffouz, decided)
def test_sensor_decisions_in_the_contract(dep):
    idx = machine_index(dep)
    assert idx["pump_1"]["shared"] == {"flow_rate": "meter_out_1.flow"}
    assert idx["pump_1"]["var_specs"]["flow_rate"]["shared"] == "meter_out_1.flow"
    f2 = idx["pump_2"]["var_specs"]["flow_rate"]
    assert (f2["kind"], f2["optional"], f2["formula"]) == ("estimated", True, "flow_max * duty")
    assert "shared" not in f2 and idx["pump_2"]["shared"] == {}
    for pump in ("pump_1", "pump_2"):
        pp = idx[pump]["var_specs"]["P_pump"]
        assert (pp["kind"], pp["optional"], pp["formula"]) == ("estimated", True, "P_nominal * duty")
    assert idx["heater_1"]["var_specs"]["cutoff_tripped"]["kind"] == "status"
    for meter in ("meter_out_1", "meter_in_2", "meter_in_3"):
        assert all(v["kind"] == "measured" and not v.get("optional") and not v.get("shared")
                   for v in idx[meter]["var_specs"].values())


def test_the_two_pipe_meters_refuse_to_be_shared(dep):
    """Settlement compares the two ends of pipe_12: never one sensor for both."""
    machine(dep, "meter_in_2")["shared_sensor"] = {"flow": "meter_out_1.flow"}
    machine(dep, "meter_out_1")["shared_sensor"] = {"flow": "pump_1.flow_rate"}
    errs = validate_site(dep)
    for meter in ("meter_in_2", "meter_out_1"):
        assert (f"{meter}: a pipe meter cannot use a shared sensor (settlement compares the two ends "
                "of a pipe: each needs its own physical sensor)") in errs


def test_pipe_meter_variables_cannot_become_estimated_or_optional(dep):
    machine(dep, "meter_in_2")["variable_overrides"] = {"flow": {"optional": True}}
    dep["machine_types"]["pipe_meter"]["variables"][1]["kind"] = "estimated"
    dep["machine_types"]["pipe_meter"]["variables"][1]["formula"] = "flow"
    errs = validate_site(dep)
    assert "meter_in_2: flow must be a measured, non-optional sensor (settlement depends on it)" in errs
    assert ("machine type pipe_meter: T_supply must be a measured, non-optional sensor "
            "(settlement depends on it)") in errs


def test_shared_sensor_must_be_one_real_sensor_on_the_same_board(dep):
    machine(dep, "pump_2")["variable_overrides"] = {}
    machine(dep, "pump_2")["shared_sensor"] = {"flow_rate": "meter_out_1.flow"}      # other site
    machine(dep, "tank_hot_1")["shared_sensor"] = {"T_top": "meter_out_1.flow"}      # L/min vs degC
    machine(dep, "heater_1")["shared_sensor"] = {"P_heater": "pump_1.P_pump"}        # estimated, optional
    machine(dep, "ambient_1")["shared_sensor"] = {"T_amb": "boiler_9.T_amb"}         # unknown
    machine(dep, "chiller_1")["shared_sensor"] = {"T_drive": "chiller_1.T_drive"}    # itself
    errs = validate_site(dep)
    assert any(e.startswith("pump_2.shared_sensor.flow_rate: meter_out_1 must be on the same site and board")
               for e in errs)
    assert "tank_hot_1.shared_sensor.T_top: unit degC but meter_out_1.flow is L/min" in errs
    assert ("heater_1.shared_sensor.P_heater: pump_1.P_pump must be a real sensor "
            "(measured, non-optional, not itself shared)") in errs
    assert "ambient_1.shared_sensor.T_amb: unknown machine 'boiler_9'" in errs
    assert "chiller_1.shared_sensor.T_drive: points at its own machine" in errs


def test_shared_sensor_cannot_chain(dep):
    machine(dep, "tank_hot_1")["shared_sensor"] = {"T_top": "meter_out_1.T_supply"}
    machine(dep, "heater_1")["variable_overrides"] = {}
    dep["machine_types"]["heater"]["variables"].append({"name": "T_body", "unit": "degC", "kind": "measured",
                                                        "agg": "mean"})
    machine(dep, "heater_1")["shared_sensor"] = {"T_body": "tank_hot_1.T_top"}
    assert ("heater_1.shared_sensor.T_body: tank_hot_1.T_top must be a real sensor "
            "(measured, non-optional, not itself shared)") in validate_site(dep)


def test_overrides_and_kinds(dep):
    machine(dep, "pump_2")["variable_overrides"]["rpm"] = {"optional": True}
    machine(dep, "pump_2")["variable_overrides"]["flow_rate"]["formula"] = "flow_max * rpm"
    dep["machine_types"]["heater"]["variables"][0]["kind"] = "status"   # P_heater [W] is not a state bit
    errs = validate_site(dep)
    assert "pump_2.variable_overrides.rpm: not a variable of type pump" in errs
    assert "pump_2: formula of flow_rate names unknown rpm" in errs
    assert "machine type heater: P_heater has kind status, which is only for bool state bits" in errs


def test_separate_sensors_later_need_only_a_site_json_edit(dep):
    del machine(dep, "pump_1")["shared_sensor"]
    del machine(dep, "pump_2")["variable_overrides"]
    assert validate_site(dep) == []
    idx = machine_index(dep)
    assert idx["pump_1"]["shared"] == {} and "shared" not in idx["pump_1"]["var_specs"]["flow_rate"]
    assert idx["pump_2"]["var_specs"]["flow_rate"]["kind"] == "measured"
    assert check_values(idx["pump_1"]["var_specs"], {"flow_rate": 1.2}) is None


def test_check_values_refuses_a_shared_variable(dep):
    pump = machine_index(dep)["pump_1"]["var_specs"]
    assert check_values(pump, {"flow_rate": 1.2}) == \
        "flow_rate is read from the shared sensor meter_out_1.flow: send it once, there"
    assert check_values(pump, {"flow_rate": None, "P_pump": None, "duty": 0.6}) is None


# ----------------------------------------------------------------------------- v4: temperature limits, P_peltier
def test_mpc_bound_below_clamp_below_ksd301(dep):
    """control.T_max_mpc (55) < heater T_clamp (STM32, 59) < heater T_max (KSD301, 60)."""
    assert dep["control"]["T_max_mpc"] == 55
    assert (machine(dep, "heater_1")["params"]["T_clamp"]["value"], machine(dep, "heater_1")["params"]["T_max"]["value"]) \
        == (59, 60)
    dep["control"]["T_max_mpc"] = 59
    machine(dep, "twin_heater_1")["params"]["T_clamp"]["value"] = 60
    errs = validate_site(dep)
    assert "control: T_max_mpc (59 degC) must be below heater_1.T_clamp (59 degC): the MPC bound sits under the " \
           "STM32 clamp, itself under the KSD301 cutoff" in errs
    assert "twin_heater_1: T_clamp (60) must be < T_max (60)" in errs
    del dep["control"]["T_max_mpc"]
    assert any(e.startswith("schema: control") and "T_max_mpc" in e for e in validate_site(dep))


def test_p_peltier_switches_to_measured_per_instance(dep):
    machine(dep, "chiller_1")["variable_overrides"] = {"P_peltier": {"kind": "measured"}}
    assert validate_site(dep) == []
    assert machine_index(dep)["chiller_1"]["var_specs"]["P_peltier"]["kind"] == "measured"
    assert machine_index(dep)["twin_chiller_1"]["var_specs"]["P_peltier"]["kind"] == "estimated"


def test_new_units_and_to_measure_are_schema_checked(dep):
    machine(dep, "tank_hot_1")["params"]["volume_m3"]["to_measure"] = "yes"
    dep["machine_types"]["teg"]["variables"][0]["unit"] = "mV"
    errs = validate_site(dep)
    assert any("volume_m3/to_measure" in e for e in errs) and any("teg/variables/0/unit" in e for e in errs)
