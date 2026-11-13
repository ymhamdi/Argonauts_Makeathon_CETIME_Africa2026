import copy

import pytest

from argosec.siteconfig import (CONTRACT_DIR, device_machines, load_site, machine_index,
                                site_hash, validate_site)

VALID = CONTRACT_DIR / "site.example.json"
INVALID = CONTRACT_DIR / "site.invalid.example.json"


@pytest.fixture
def site():
    return load_site(VALID)


def test_example_passes(site):
    assert validate_site(site) == []


def test_invalid_example_fails_on_temperature():
    errs = validate_site(load_site(INVALID))
    assert len(errs) == 1
    assert "chiller_1" in errs[0] and ">= 75" in errs[0] and "55" in errs[0] and "TEMPERATURE" in errs[0]


def test_carrier_mismatch(site):
    site["links"].append({"from": "heater_1", "to": "tank_cold_1", "carrier": "heat"})
    assert any("tank_cold_1 has no 'heat' input" in e for e in validate_site(site))


def test_cold_must_be_cold_enough(site):
    next(m for m in site["machines"] if m["id"] == "chiller_1")["outputs"][0]["T_out"] = 25
    assert any("<= 18" in e for e in validate_site(site))


def test_unknown_machine_in_link(site):
    site["links"].append({"from": "boiler_9", "to": "chiller_1", "carrier": "heat"})
    assert any("unknown machine(s) boiler_9" in e for e in validate_site(site))


def test_schema_errors_reported(site):
    del site["machines"][0]["device"]
    site["carriers"].append("steam")
    errs = validate_site(site)
    assert errs and all(e.startswith("schema:") for e in errs)


def test_unknown_device(site):
    errs = validate_site(site, known_kids={"esp32-01"})
    assert any("esp32-02" in e for e in errs)


def test_hash_ignores_formatting_but_not_content(site):
    h = site_hash(site)
    reordered = dict(reversed(list(copy.deepcopy(site).items())))
    assert site_hash(reordered) == h
    site["machines"][0]["params"]["T_max"] = 61
    assert site_hash(site) != h


def test_indexes(site):
    idx = machine_index(site)
    assert idx["heater_1"]["device"] == "esp32-01" and idx["heater_1"]["power_vars"] == ["P_el"]
    assert device_machines(site) == {"esp32-01": ["heater_1", "pump_1", "tank_hot_1"],
                                     "esp32-02": ["chiller_1", "tank_cold_1"]}


def test_reserved_machine_id(site):
    site["machines"][0]["id"] = "proof"
    site["links"][0]["from"] = "proof"
    assert any("reserved" in e for e in validate_site(site))
