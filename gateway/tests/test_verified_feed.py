"""argonauts.<site>.<machine>.verified: only packets that passed every gateway check,
with the exact signed body + signature (re-verifiable), the contract hash and the
gateway version. Rejected packets never appear there."""
import json
import time

import pytest
from nacl.signing import SigningKey

from argogw import __version__
from argogw.service import Gateway
from argosec.envelope import verify_envelope
from argosec.keys import Keyring
from argosec.siteconfig import site_hash
from gwfakes import T0, FakeAnchor, FakeGraph, tsubj

VALS = {"P_heater": 216.0, "duty": 0.72, "cutoff_tripped": False}


@pytest.fixture
def gw(settings):
    return Gateway(settings, FakeAnchor(), FakeGraph(), now=T0)


def verified(pubs):
    return [(s, json.loads(p)) for s, p in pubs if s.endswith(".verified")]


def rejects(pubs):
    return [json.loads(p)["reason"] for s, p in pubs if s.endswith("security.reject")]


def test_genuine_telemetry_is_republished_with_audit_fields(gw, devices):
    env = devices.env("esp32-01", "heater_1", T0, VALS)
    pubs = gw.on_message(tsubj("heater_1"), env, now=T0 + 0.25)
    [(subj, msg)] = verified(pubs)
    original = json.loads(env)
    assert subj == "argonauts.site1.heater_1.verified" and pubs[0][0] == subj        # published first
    assert set(msg) == {"v", "kid", "site", "machine", "source", "seq", "ts", "body", "sig", "verified"}
    assert (msg["body"], msg["sig"], msg["kid"], msg["v"]) == (original["body"], original["sig"], "esp32-01", 1)
    body = json.loads(msg["body"])
    assert (msg["seq"], msg["ts"], msg["source"], msg["site"]) == (body["seq"], body["ts"], "measured", "site1")
    assert msg["verified"] == {"at": int((T0 + 0.25) * 1000), "gateway_version": __version__,
                               "contract_hash": site_hash(gw.dep), "below_range": []}
    # audit: the republished packet re-verifies on its own against security/devices.json
    rebuilt = json.dumps({k: msg[k] for k in ("v", "kid", "body", "sig")}).encode()
    assert verify_envelope(rebuilt, Keyring.from_devices_json(devices.path)).values == VALS


def test_twin_keeps_source_simulated(gw, devices):
    vals = {"T_top": 54.0, "T_upper": 52.5, "T_lower": 51.5, "T_bot": 51.0}
    [(subj, msg)] = verified(gw.on_message(tsubj("twin_tank_hot_1"),
                                           devices.env("esp32-03", "twin_tank_hot_1", T0, vals), now=T0))
    assert subj == "argonauts.site3.twin_tank_hot_1.verified"
    assert msg["source"] == "simulated" == json.loads(msg["body"])["source"]


def test_heartbeats_are_not_on_the_verified_feed(gw, devices):
    pubs = gw.on_message(tsubj("heater_1", "heartbeat"), devices.env("esp32-01", "heater_1", T0, {"mode": "remote"}),
                         now=T0)
    assert verified(pubs) == []


def test_rejected_packets_never_reach_the_verified_feed(gw, devices):
    good = devices.env("esp32-01", "heater_1", T0, VALS)
    assert len(verified(gw.on_message(tsubj("heater_1"), good, now=T0))) == 1
    altered = json.loads(good)
    altered["body"] = altered["body"].replace('"P_heater":216', '"P_heater":916')
    cases = {
        "replay": good,                                                                       # same packet again
        "bad_sig": json.dumps(altered).encode(),                                              # edited after signing
        "bad_sig ": devices.env("esp32-01", "heater_1", T0, VALS, key=SigningKey.generate()),  # forged key
        "machine_not_allowed": devices.env("esp32-01", "chiller_1", T0, {"T_drive": 50.0}),  # wrong machine
        "source_mismatch": devices.env("esp32-03", "twin_heater_1", T0, VALS, source="measured"),
        "bad_values": devices.env("esp32-01", "heater_1", T0, {"P_heater": 216.0, "duty": 1.7}),
        "clock_skew": devices.env("esp32-01", "heater_1", T0 - 3600, VALS),
    }
    subjects = {"machine_not_allowed": tsubj("chiller_1"), "source_mismatch": tsubj("twin_heater_1")}
    for reason, env in cases.items():
        pubs = gw.on_message(subjects.get(reason, tsubj("heater_1")), env, now=T0 + 1)
        assert verified(pubs) == [], reason
        assert rejects(pubs) == [reason.strip()], reason
    # wrong subject for a genuine packet (esp32-01's heater packet sent as site2's chiller)
    pubs = gw.on_message(tsubj("chiller_1"), devices.env("esp32-01", "heater_1", T0, VALS), now=T0 + 1)
    assert verified(pubs) == [] and rejects(pubs) == ["subject_mismatch"]


def test_republish_adds_no_hop_and_little_time(gw, devices):
    """The verified message is built in the same step that accepts the packet (no queue,
    no second NATS round trip). Its share of on_message, measured here, is tiny."""
    envs = [devices.env("esp32-01", "heater_1", T0, VALS) for _ in range(300)]
    t = time.perf_counter()
    for e in envs:
        assert len(verified(gw.on_message(tsubj("heater_1"), e, now=T0))) == 1
    per_packet_ms = (time.perf_counter() - t) / len(envs) * 1000
    acc = gw.ingestor.handle(tsubj("heater_1"), devices.env("esp32-01", "heater_1", T0, VALS), int(T0 * 1000))
    t = time.perf_counter()
    for _ in range(2000):
        gw._verified(acc, T0)
    build_ms = (time.perf_counter() - t) / 2000 * 1000
    print(f"\non_message {per_packet_ms:.3f} ms/packet (verify + store + republish); building .verified "
          f"{build_ms * 1000:.1f} us")
    assert build_ms < 0.5 and build_ms < per_packet_ms


def test_flow_below_the_flowmeter_range_is_flagged_not_rejected(gw, devices):
    """YF-S201 (flow_range_min 1.0 L/min): a 0.6 L/min reading is valid and republished,
    flagged below_range (its settlement period will be unmetered)."""
    low = {"flow": 0.6, "T_supply": 50.0, "T_return": 48.0}
    [(_, msg)] = verified(gw.on_message(tsubj("meter_out_1"), devices.env("esp32-01", "meter_out_1", T0, low), now=T0))
    assert msg["verified"]["below_range"] == ["flow"]
    ok = {**low, "flow": 1.2}
    [(_, msg)] = verified(gw.on_message(tsubj("meter_out_1"), devices.env("esp32-01", "meter_out_1", T0 + 5, ok),
                                        now=T0 + 5))
    assert msg["verified"]["below_range"] == []
