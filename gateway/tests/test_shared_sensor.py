"""Flowmeters (Haffouz, decided): 2 flowmeters, one at each end of pipe_12.

* pump_1 drives pipe_12: pump_1.flow_rate IS meter_out_1's flowmeter (shared_sensor).
  It is signed once (in meter_out_1); pump_1's record copies those readings and lists
  them under "shared".
* pump_2 has no flowmeter: flow_rate optional, null allowed, estimated.
* Switching to a separate sensor later = editing site.json only.
"""
import json

import pytest

from argogw.service import Gateway
from argosec.siteconfig import CONTRACT_DIR, load_site
from gwfakes import T0, FakeAnchor, FakeGraph, tsubj

FLOWS = [1.20, 1.22, 1.18, 1.25, 1.21, 1.19, 1.23, 1.20, 1.24, 1.17, 1.22, 1.21]


def run_period(gw, devices, pump1_values=None, pump2_values=None):
    pubs = []
    for i, f in enumerate(FLOWS):
        t = T0 + 5 * i
        msgs = [("esp32-01", "meter_out_1", {"flow": f, "T_supply": 54.0, "T_return": 44.5}),
                ("esp32-01", "pump_1", pump1_values(f) if pump1_values else {"P_pump": 3.6, "duty": 0.6}),
                ("esp32-02", "pump_2", pump2_values or {"flow_rate": None, "P_pump": None, "duty": 0.5})]
        for kid, m, v in msgs:
            pubs += gw.on_message(tsubj(m), devices.env(kid, m, t, v), now=t)
    pubs += gw.tick(T0 + 66)
    rejects = [json.loads(p) for s, p in pubs if s.endswith("security.reject")]
    recs = {json.loads(p)["record"]["machine"]: json.loads(p)["record"] for s, p in pubs if s.endswith(".record")}
    return recs, rejects


def test_shared_reading_is_signed_once_and_marked_shared(settings, devices):
    gw = Gateway(settings, FakeAnchor(), FakeGraph(), now=T0)
    recs, rejects = run_period(gw, devices)
    assert rejects == []
    pump, meter = recs["pump_1"], recs["meter_out_1"]
    assert pump["shared"] == {"flow_rate": "meter_out_1.flow"} and meter["shared"] == {}
    # same physical sensor -> identical statistics, taken from meter_out_1's signed readings
    for part in ("avg", "min", "max"):
        assert pump[part]["flow_rate"] == meter[part]["flow"]
    assert pump["max"]["flow_rate"] == 1.25 and pump["raw_digest"] != meter["raw_digest"]
    assert pump["v"] == 3                                            # v3: + "estimated"


def test_machine_cannot_send_a_shared_variable_itself(settings, devices):
    """Reading the sensor twice would make two 'independent' signed values of one sensor."""
    gw = Gateway(settings, FakeAnchor(), FakeGraph(), now=T0)
    raw = devices.env("esp32-01", "pump_1", T0, {"flow_rate": 1.2, "duty": 0.6})
    pubs = gw.on_message(tsubj("pump_1"), raw, now=T0)
    rej = json.loads(pubs[0][1])
    assert pubs[0][0] == "argonauts.site1.security.reject" and rej["reason"] == "bad_values"
    assert gw.store.db.execute("SELECT COUNT(*) FROM readings").fetchone()[0] == 0


def test_pump_2_without_flowmeter_sends_null(settings, devices, tmp_path):
    gw = Gateway(settings, FakeAnchor(), FakeGraph(), now=T0)
    recs, rejects = run_period(gw, devices)
    assert rejects == []
    rec = recs["pump_2"]
    assert "flow_rate" not in rec["avg"]                             # optional, no flowmeter: stays absent
    # v4 frames carry no P_pump: record v3 estimates it, P_nominal * duty = 6 W * 0.5, and says so
    assert rec["avg"]["P_pump"] == 3.0 and rec["kwh"]["P_pump"] > 0 and rec["estimated"] == {"P_pump": "P_nominal * duty"}
    assert rec["avg"]["duty"] == 0.5 and rec["shared"] == {}
    # omitting the optional variables entirely is fine too
    settings.db_path = tmp_path / "gw2.db"
    gw2 = Gateway(settings, FakeAnchor(), FakeGraph(), now=T0)
    recs2, rejects2 = run_period(gw2, devices, pump2_values={"duty": 0.5})
    assert rejects2 == [] and "flow_rate" not in recs2["pump_2"]["avg"]


@pytest.fixture
def separate_sensor_site(tmp_path):
    """The rig gets a second flowmeter on pump_1: ONLY site.json changes."""
    dep = load_site(CONTRACT_DIR / "site.example.json")
    pump_1 = next(m for s in dep["sites"] for m in s["machines"] if m["id"] == "pump_1")
    del pump_1["shared_sensor"]
    path = tmp_path / "site.json"
    path.write_text(json.dumps(dep), encoding="utf-8")
    return path


def test_switch_to_a_separate_sensor_by_editing_site_json_only(settings, devices, separate_sensor_site):
    settings.site_path = separate_sensor_site
    gw = Gateway(settings, FakeAnchor(), FakeGraph(), now=T0)
    recs, rejects = run_period(gw, devices, pump1_values=lambda f: {"flow_rate": round(f - 0.05, 3), "duty": 0.6})
    assert rejects == []
    pump, meter = recs["pump_1"], recs["meter_out_1"]
    assert pump["shared"] == {} and pump["max"]["flow_rate"] == 1.2 and meter["max"]["flow"] == 1.25
