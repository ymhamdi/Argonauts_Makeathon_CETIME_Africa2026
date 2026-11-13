import copy

import pytest

from argosec.siteconfig import (CONTRACT_DIR, device_machines, device_site, load_site, machine_index,
                                pipes, site_hash, twins, validate_site)

VALID = CONTRACT_DIR / "site.example.json"
INVALID = CONTRACT_DIR / "site.invalid.example.json"
INVALID_PIPE = CONTRACT_DIR / "site.invalid-pipe.example.json"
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
        "esp32-01": ["heater_1", "meter_out_1", "pump_1", "tank_hot_1"],
        "esp32-02": ["chiller_1", "meter_in_2", "pump_2", "tank_cold_1"],
        "esp32-03": ["meter_in_3", "twin_chiller_1", "twin_heater_1", "twin_tank_cold_1", "twin_tank_hot_1"],
    }


def test_demo5_invalid_example_fails_on_temperature_across_the_pipe():
    errs = validate_site(load_site(INVALID), known_kids=KIDS)
    assert len(errs) == 1
    assert "pipe_12" in errs[0] and "chiller_1" in errs[0] and ">= 75" in errs[0]
    assert "55" in errs[0] and "TEMPERATURE" in errs[0]


def test_invalid_pipe_example_fails_on_carrier_mismatch():
    errs = validate_site(load_site(INVALID_PIPE), known_kids=KIDS)
    assert errs == ["pipe pipe_13 (site1.out -> site3.in, heat): carrier mismatch - "
                    "pipe carries heat but site3.in is a cold port"]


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
    machine(dep, "chiller_1")["outputs"][0]["T_out"] = 25
    assert any("<= 18" in e for e in validate_site(dep))


def test_meter_needs_flow_and_temperatures(dep):
    machine(dep, "meter_in_2")["variables"] = [{"name": "flow", "unit": "L/min"}]
    errs = validate_site(dep)
    assert any("meter_in_2: heat_meter needs variable T_supply" in e for e in errs)


def test_port_meter_must_be_a_meter_of_the_same_site(dep):
    site(dep, "site2")["ports"][0]["meter"] = "pump_2"
    site(dep, "site1")["ports"][0]["meter"] = "meter_in_2"
    errs = validate_site(dep)
    assert any("meter pump_2 is not a heat_meter" in e for e in errs)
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
                                    "power_vars": ["P_el"], "twin_of": None}
    assert idx["twin_heater_1"]["source"] == "simulated" and idx["twin_heater_1"]["twin_of"] == "heater_1"
