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

