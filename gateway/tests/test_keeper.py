"""Setpoint keeper: validation against the contract, 10 s keep-alive, 15 min stale stop,
twin mirroring, change log."""
import json
import logging

import pytest

from argogw.keeper import SetpointKeeper
from argosec.siteconfig import CONTRACT_DIR, load_site

DEP = load_site(CONTRACT_DIR / "site.example.json")
T = 1_794_600_000_000          # ms


def req(**kw):
    return json.dumps(kw).encode()


def subj(site, machine):
    return f"argonauts.{site}.{machine}.setpoint_request"


def sent(pubs):
    return [(s, json.loads(p)) for s, p in pubs]


@pytest.fixture
def k():
    return SetpointKeeper(DEP)


def test_valid_request_is_published_now_and_mirrored_to_the_twin(k):
    reply, pubs = k.request(subj("site1", "heater_1"), req(value=0.72, plan_id="mpc-1"), T)
    assert reply["ok"] and reply["valid_until"] == T + 900_000
    (s1, m1), (s2, m2) = sent(pubs)
    assert s1 == "argonauts.site1.heater_1.setpoint" and s2 == "argonauts.site3.twin_heater_1.setpoint"
    assert m1 == {"v": 1, "machine": "heater_1", "var": "duty", "value": 0.72, "ttl_s": 60,
                  "setpoint_id": reply["setpoint_id"], "plan_id": "mpc-1", "valid_until": T + 900_000,
                  "mirror_of": None, "ts": T}
    assert m2["machine"] == "twin_heater_1" and m2["mirror_of"] == "heater_1" and m2["value"] == 0.72
    _, pubs = k.request(subj("site2", "pump_2"), req(value=0.6), T)
    assert [s for s, _ in sent(pubs)] == ["argonauts.site2.pump_2.setpoint"]       # no twin pump


@pytest.mark.parametrize("subject,body,reason", [
    (subj("site1", "heater_1"), req(value=1.2), "out_of_range"),
    (subj("site1", "heater_1"), req(value=-0.1), "out_of_range"),
    (subj("site1", "heater_1"), req(value=True), "bad_value"),
    (subj("site1", "heater_1"), req(value="0.5"), "bad_value"),
    (subj("site1", "heater_1"), b'{"value": NaN}', "bad_value"),
    (subj("site1", "heater_1"), req(value=0.5, ttl_s=901), "bad_ttl"),
    (subj("site1", "heater_1"), req(value=0.5, ttl_s=0), "bad_ttl"),
    (subj("site1", "heater_1"), req(value=0.5, var="T_set"), "bad_var"),
    (subj("site1", "heater_1"), req(valu=0.5), "malformed"),
    (subj("site1", "heater_1"), b"[0.5]", "malformed"),
    (subj("site1", "heater_1"), b"not json", "malformed"),
    (subj("site1", "heater_1"), req(value=0.5, ts=T - 400_000, ttl_s=300), "expired"),
    (subj("site1", "heater_1"), req(value=0.5, ts=T + 120_000), "clock_skew"),
    (subj("site1", "heater_1"), req(value=0.5, plan_id="x" * 65), "malformed"),
    (subj("site1", "boiler_9"), req(value=0.5), "unknown_machine"),
    (subj("site2", "heater_1"), req(value=0.5), "wrong_site"),
    (subj("site1", "tank_hot_1"), req(value=0.5), "not_an_actuator"),
    (subj("site3", "twin_heater_1"), req(value=0.5), "twin_machine"),
    ("argonauts.site1.heater_1.setpoint", req(value=0.5), "bad_subject"),
])
def test_invalid_requests_are_rejected_with_a_reason(k, subject, body, reason, caplog):
    with caplog.at_level(logging.WARNING, logger="argogw.keeper"):
        reply, pubs = k.request(subject, body, T)
    assert reply["ok"] is False and reply["reason"] == reason and pubs == []
    assert k.active == {} and "REJECT" in caplog.text


def test_keepalive_every_10_s_then_stale_after_15_min(k, caplog):
    k.request(subj("site1", "heater_1"), req(value=0.7), T)
    k.request(subj("site1", "pump_1"), req(value=0.6), T + 3000)
    times = {}
    with caplog.at_level(logging.INFO, logger="argogw.keeper"):
        for t in range(T, T + 960_000, 500):
            for s, m in sent(k.tick(t)):
                times.setdefault(s, []).append(t)
    hb = times["argonauts.site1.heater_1.setpoint"]
    assert hb[0] == T + 10_000 and all(b - a == 10_000 for a, b in zip(hb, hb[1:]))
    assert hb[-1] < T + 900_000 and "argonauts.site3.twin_heater_1.setpoint" in times
    assert times["argonauts.site1.pump_1.setpoint"][0] == T + 13_000
    assert k.active == {}                                          # both stopped
    assert caplog.text.count("STALE") == 2 and "local_fallback" in caplog.text


def test_new_request_refreshes_changes_and_logs(k, caplog):
    with caplog.at_level(logging.INFO, logger="argogw.keeper"):
        r1, _ = k.request(subj("site2", "chiller_1"), req(value=0.2), T)
        r2, _ = k.request(subj("site2", "chiller_1"), req(value=0.2), T + 600_000)   # refresh, same value
        r3, pubs = k.request(subj("site2", "chiller_1"), req(value=0.35, ttl_s=300), T + 700_000)
    assert r2["valid_until"] == T + 1_500_000 and r3["valid_until"] == T + 1_000_000
    assert r1["setpoint_id"] < r2["setpoint_id"] < r3["setpoint_id"]
    assert sent(pubs)[0][1]["value"] == 0.35                       # a change goes out at once
    assert "SET     chiller_1: 0.2" in caplog.text and "CHANGE  chiller_1: 0.2 -> 0.35" in caplog.text
    assert "refresh" not in caplog.text                            # INFO logs changes only
    assert k.tick(T + 1_000_000) == [] and k.active == {}


def test_ttl_and_ts_bound_the_validity(k):
    r, _ = k.request(subj("site1", "heater_1"), req(value=0.5, ttl_s=120, ts=T - 30_000), T)
    assert r["valid_until"] == T + 90_000                          # counted from when it was sent
    r, _ = k.request(subj("site1", "heater_1"), req(value=0.5, ts=T + 20_000), T)
    assert r["valid_until"] == T + 900_000                         # a clock slightly ahead never extends it


def test_setpoint_id_fits_the_uart_frame(k):
    k._id = 65534
    ids = [k.request(subj("site1", "pump_1"), req(value=0.5), T)[0]["setpoint_id"] for _ in range(3)]
    assert ids == [65535, 1, 2]


def test_simulated_board_follows_the_keeper():
    """End to end without NATS: keeper messages -> sim_nodes ESP32 -> its STM32 model."""
    import random
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "security" / "tools"))
    import sim_nodes

    k = SetpointKeeper(DEP)
    plant = sim_nodes.PlantSim(rng=random.Random(1), t0=T / 1000 - 5)
    boards = {}
    for kid in ("esp32-01", "esp32-02", "esp32-03"):
        n = sim_nodes.Node.__new__(sim_nodes.Node)
        n.plant, n.setpoints_rx, n.clock = plant, 0, lambda: plant.t      # the simulated clock
        boards[kid] = n
    route = {"site1": "esp32-01", "site2": "esp32-02", "site3": "esp32-03"}

    def deliver(pubs):
        for s, p in pubs:
            site, machine = s.split(".")[1:3]
            boards[route[site]].on_setpoint(f"argonauts/{site}/{machine}/setpoint", p)
    for m, v in (("heater_1", 0.7), ("pump_1", 0.6), ("chiller_1", 0.2), ("pump_2", 0.6)):
        site = "site1" if m in ("heater_1", "pump_1") else "site2"
        deliver(k.request(subj(site, m), req(value=v, ttl_s=120), T)[1])
    w = plant.window(T / 1000)
    assert plant.modes() == {"esp32-01": "remote", "esp32-02": "remote", "esp32-03": "remote"}
    assert (w["heater_1"]["duty"], w["twin_heater_1"]["duty"], w["chiller_1"]["duty"]) == (0.7, 0.7, 0.2)
    for t in range(int(T / 1000), int(T / 1000) + 240, 5):       # keeper ticks, plan expires at +120 s
        deliver(k.tick(t * 1000))
        plant.window(t)
    assert plant.modes()["esp32-01"] == "local_fallback"            # 60 s after the last keep-alive
