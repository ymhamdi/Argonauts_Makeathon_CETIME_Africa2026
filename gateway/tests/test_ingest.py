import json

import pytest
from nacl.signing import SigningKey

from argogw.ingest import Ingestor
from argogw.store import Store
from argosec.envelope import EnvelopeError
from argosec.keys import Keyring
from argosec.siteconfig import CONTRACT_DIR, load_site
from gwfakes import T0, tsubj

SITE = load_site(CONTRACT_DIR / "site.example.json")


@pytest.fixture
def ing(tmp_path, devices):
    return Ingestor(Store(tmp_path / "db.sqlite"), Keyring.from_devices_json(devices.path), SITE, 60)


def reason(ing, subject, data, now=T0):
    with pytest.raises(EnvelopeError) as e:
        ing.handle(subject, data, int(now * 1000))
    return e.value.reason


def test_accept_and_store_exact_body(ing, devices):
    raw = devices.env("esp32-01", "heater_1", T0, {"P_heater": 300.0, "duty": 0.9, "cutoff_tripped": False})
    acc = ing.handle(tsubj("heater_1"), raw, int(T0 * 1000))
    row = ing.store.db.execute("SELECT * FROM readings").fetchone()
    assert acc.machine == "heater_1" and row["body"] == json.loads(raw)["body"]
    assert row["period_start"] == int(T0)


def test_replay_rejected(ing, devices):
    raw = devices.env("esp32-01", "heater_1", T0, {"P_heater": 1.0})
    ing.handle(tsubj("heater_1"), raw, int(T0 * 1000))
    assert reason(ing, tsubj("heater_1"), raw) == "replay"
    assert ing.store.db.execute("SELECT COUNT(*) FROM readings").fetchone()[0] == 1


def test_replay_window_allows_reorder_but_not_duplicates(ing, devices):
    e5 = devices.env("esp32-01", "heater_1", T0, {"duty": 0.5}, seq=5)
    e4 = devices.env("esp32-01", "heater_1", T0, {"duty": 0.5}, seq=4)
    ing.handle(tsubj("heater_1"), e5, int(T0 * 1000))
    ing.handle(tsubj("heater_1"), e4, int(T0 * 1000))           # arrived late, first time: OK
    assert reason(ing, tsubj("heater_1"), e4) == "replay"        # second time: replay
    old = devices.env("esp32-01", "heater_1", T0, {"duty": 0.5}, seq=500)
    ing.handle(tsubj("heater_1"), old, int(T0 * 1000))
    ancient = devices.env("esp32-01", "heater_1", T0, {"duty": 0.5}, seq=6)  # 494 behind: outside window
    assert reason(ing, tsubj("heater_1"), ancient) == "replay"


def test_replay_state_survives_restart(tmp_path, devices):
    ring = Keyring.from_devices_json(devices.path)
    raw = devices.env("esp32-01", "heater_1", T0, {"duty": 0.5})
    Ingestor(Store(tmp_path / "x.db"), ring, SITE, 60).handle(tsubj("heater_1"), raw, int(T0 * 1000))
    again = Ingestor(Store(tmp_path / "x.db"), ring, SITE, 60)
    assert reason(again, tsubj("heater_1"), raw) == "replay"


def test_wrong_key(ing, devices):
    raw = devices.env("esp32-01", "heater_1", T0, {"duty": 0.5}, key=SigningKey.generate())
    assert reason(ing, tsubj("heater_1"), raw) == "bad_sig"


def test_unknown_kid(ing):
    from argosec.envelope import make_body, sign_envelope
    raw = sign_envelope(make_body("esp32-66", "heater_1", 1, int(T0 * 1000), {}), "esp32-66", SigningKey.generate())
    assert reason(ing, tsubj("heater_1"), raw) == "unknown_kid"


def test_device_cannot_sign_other_devices_machine(ing, devices):
    raw = devices.env("esp32-01", "chiller_1", T0, {"duty": 0.5})
    assert reason(ing, tsubj("chiller_1"), raw) == "machine_not_allowed"


def test_subject_must_match_body(ing, devices):
    raw = devices.env("esp32-01", "heater_1", T0, {"duty": 0.5})
    assert reason(ing, tsubj("tank_hot_1"), raw) == "subject_mismatch"
    assert reason(ing, "argonauts.site1.heater_1.setpoint", raw) == "subject_mismatch"


def test_clock_skew(ing, devices):
    raw = devices.env("esp32-01", "heater_1", T0 - 3600, {"duty": 0.5})
    assert reason(ing, tsubj("heater_1"), raw) == "clock_skew"


def test_late_reading_for_closed_period(ing, devices):
    ing.store.set_meta("last_closed_period", str(int(T0)))
    raw = devices.env("esp32-01", "heater_1", T0 + 30, {"duty": 0.5})
    assert reason(ing, tsubj("heater_1"), raw, now=T0 + 70) == "late"


def test_heartbeat_not_stored_but_consumes_seq(ing, devices):
    hb = devices.env("esp32-01", "heater_1", T0)
    acc = ing.handle(tsubj("heater_1", "heartbeat"), hb, int(T0 * 1000))
    assert acc.kind == "heartbeat"
    assert ing.store.db.execute("SELECT COUNT(*) FROM readings").fetchone()[0] == 0
    assert reason(ing, tsubj("heater_1", "heartbeat"), hb) == "replay"


def test_heartbeat_carries_the_control_mode_only(ing, devices):
    """{"mode": boot_safe | remote | local_fallback} (STM32, docs/uart.md section 5); nothing else."""
    acc = ing.handle(tsubj("heater_1", "heartbeat"), devices.env("esp32-01", "heater_1", T0, {"mode": "remote"}),
                     int(T0 * 1000))
    assert acc.verified.values == {"mode": "remote"}
    assert reason(ing, tsubj("heater_1", "heartbeat"),
                  devices.env("esp32-01", "heater_1", T0, {"mode": "manual"})) == "bad_values"
    assert reason(ing, tsubj("heater_1", "heartbeat"),
                  devices.env("esp32-01", "heater_1", T0, {"P_heater": 300.0})) == "bad_values"
    assert reason(ing, tsubj("heater_1"),
                  devices.env("esp32-01", "heater_1", T0, {"mode": "remote"})) == "bad_values"   # telemetry
    assert ing.store.db.execute("SELECT COUNT(*) FROM readings").fetchone()[0] == 0


# ---------------------------------------------------------------- multi-site / source
def test_rows_carry_site_and_source(ing, devices):
    ing.handle(tsubj("chiller_1"), devices.env("esp32-02", "chiller_1", T0, {"P_peltier": 60.0}), int(T0 * 1000))
    ing.handle(tsubj("twin_heater_1"), devices.env("esp32-03", "twin_heater_1", T0, {"P_heater": 290.0}), int(T0 * 1000))
    rows = [(r["site"], r["machine"], r["source"]) for r in ing.store.db.execute("SELECT * FROM readings")]
    assert rows == [("site2", "chiller_1", "measured"), ("site3", "twin_heater_1", "simulated")]


def test_twin_claiming_measured_is_rejected(ing, devices):
    raw = devices.env("esp32-03", "twin_heater_1", T0, {"P_heater": 290.0}, source="measured")
    assert reason(ing, tsubj("twin_heater_1"), raw) == "source_mismatch"
    assert ing.store.db.execute("SELECT COUNT(*) FROM readings").fetchone()[0] == 0


def test_real_node_sending_simulated_is_rejected(ing, devices):
    raw = devices.env("esp32-01", "heater_1", T0, {"P_heater": 290.0}, source="simulated")
    assert reason(ing, tsubj("heater_1"), raw) == "source_mismatch"


def test_wrong_kid_for_machine_across_sites(ing, devices):
    # twin key signing a real machine, real key signing the twin, real key signing the other site
    assert reason(ing, tsubj("heater_1"), devices.env("esp32-03", "heater_1", T0, {"P_heater": 1.0})) \
        == "machine_not_allowed"
    assert reason(ing, tsubj("twin_heater_1"), devices.env("esp32-01", "twin_heater_1", T0, {"P_heater": 1.0})) \
        == "machine_not_allowed"
    assert reason(ing, tsubj("meter_in_2"), devices.env("esp32-01", "meter_in_2", T0, {"flow": 1})) \
        == "machine_not_allowed"


def test_machine_published_under_another_site_is_rejected(ing, devices):
    raw = devices.env("esp32-01", "heater_1", T0, {"P_heater": 1.0})
    assert reason(ing, tsubj("heater_1", site="site2"), raw) == "subject_mismatch"
    assert reason(ing, "argonauts.site9.heater_1.telemetry", raw) == "subject_mismatch"


def test_replay_rejected_for_the_twin_too(ing, devices):
    raw = devices.env("esp32-03", "meter_in_3", T0, {"flow": 1.2, "T_supply": 54.0, "T_return": 45.0})
    ing.handle(tsubj("meter_in_3"), raw, int(T0 * 1000))
    assert reason(ing, tsubj("meter_in_3"), raw) == "replay"


def test_body_without_source_is_malformed(ing, devices):
    import json as _json
    from argosec.envelope import sign_envelope
    body = _json.dumps({"device": "esp32-01", "machine": "heater_1", "seq": 99, "ts": int(T0 * 1000),
                        "values": {}}, separators=(",", ":"))
    assert reason(ing, tsubj("heater_1"), sign_envelope(body, "esp32-01", devices.keys["esp32-01"])) == "malformed"


# ---------------------------------------------------------------- values vs the machine type (units)
@pytest.mark.parametrize("machine,kid,values,why", [
    ("heater_1", "esp32-01", {"T_out": 54.2}, "unknown variable 'T_out'"),             # old v2 name
    ("heater_1", "esp32-01", {"cutoff_tripped": 1}, "cutoff_tripped [bool] must be true/false"),
    ("chiller_1", "esp32-02", {"P_peltier": True}, "P_peltier [W] must be a number, not a bool"),
    ("pump_2", "esp32-02", {"duty": 1.5}, "duty=1.5 outside [0, 1] ratio"),
    ("tank_hot_1", "esp32-01", {"T_bottom": 48.0}, "unknown variable 'T_bottom'"),     # T_bot now
])
def test_values_must_fit_the_machine_type(ing, devices, machine, kid, values, why):
    raw = devices.env(kid, machine, T0, values)
    with pytest.raises(EnvelopeError) as e:
        ing.handle(tsubj(machine), raw, int(T0 * 1000))
    assert e.value.reason == "bad_values" and e.value.detail == f"{machine}: {why}"
    assert ing.store.db.execute("SELECT COUNT(*) FROM readings").fetchone()[0] == 0
    # rejected before the replay window: the same seq still works for a correct reading
    seq = json.loads(json.loads(raw)["body"])["seq"]
    ing.handle(tsubj(machine), devices.env(kid, machine, T0, {}, seq=seq), int(T0 * 1000))


def test_bool_and_null_values_accepted_and_stored_verbatim(ing, devices):
    raw = devices.env("esp32-01", "heater_1", T0, {"P_heater": None, "duty": 0.0, "cutoff_tripped": True})
    ing.handle(tsubj("heater_1"), raw, int(T0 * 1000))
    row = ing.store.db.execute("SELECT body FROM readings").fetchone()
    assert json.loads(row["body"])["values"] == {"P_heater": None, "duty": 0.0, "cutoff_tripped": True}


def test_every_simulated_machine_passes_the_value_check(ing, devices):
    import random
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "security" / "tools"))
    import sim_nodes
    from argosec.siteconfig import machine_index
    idx = machine_index(SITE)
    vals = sim_nodes.PlantSim(rng=random.Random(1), t0=T0 - 5, plan=sim_nodes.DEMO_PLAN).window(T0)
    for m, info in idx.items():
        ing.handle(tsubj(m), devices.env(info["device"], m, T0, vals[m]), int(T0 * 1000))
    assert ing.store.db.execute("SELECT COUNT(*) FROM readings").fetchone()[0] == len(idx) == 17   # v4: + teg_1
