import pytest

from argosec.envelope import make_body
from argosec.records import NotRealDataError
from argosec.settlement import (build_settlement, meter_power_w, settlement_anchor_message,
                                settlement_hash)
from argosec.siteconfig import CONTRACT_DIR, load_site, pipes

DEP = load_site(CONTRACT_DIR / "site.example.json")
P12, P13 = pipes(DEP)
START = 1763028000


def rows(kid, meter, flow, t_sup, t_ret, n=13, step_ms=5000, seq0=1, source="measured"):
    out = []
    for i in range(n):
        ts = START * 1000 + i * step_ms
        vals = {"flow": flow, "T_supply": t_sup, "T_return": t_ret}
        out.append({"seq": seq0 + i, "ts": ts, "body": make_body(kid, meter, seq0 + i, ts, vals, source)})
    return out


def settle(sent_flow=1.2, recv_t_sup=54.5, pipe=P12, recv_kid="esp32-02", recv_source="measured", **kw):
    sent = rows("esp32-01", pipe.from_meter, sent_flow, 55.0, 45.0)
    recv = rows(recv_kid, pipe.to_meter, 1.2, recv_t_sup, 45.0, source=recv_source)
    return build_settlement(pipe, DEP, START, 60, kw.get("sent", sent), kw.get("recv", recv))


def test_heat_meter_power_formula():
    # 1.2 L/min = 0.02 kg/s; 0.02 * 4186 * 10 K = 837.2 W
    assert meter_power_w({"flow": 1.2, "T_supply": 55.0, "T_return": 45.0}, {}) == pytest.approx(837.2)
    assert meter_power_w({"flow": 1.2, "T_supply": 55.0}, {}) is None
    assert meter_power_w({"flow": 1.2, "T_supply": 55.0, "T_return": 45.0},
                         {"c_p": 4000, "rho": 0.5}) == pytest.approx(400.0)


def test_within_tolerance_is_ok():
    s = settle()  # received dT 9.5 vs 10 -> 5 % loss
    assert s["type"] == "settlement" and s["status"] == "ok" and s["reason"] is None
    assert s["loss_pct"] == pytest.approx(5.0)
    # 60 s of 837.2 W = 0.013953 kWh
    assert s["e_sent_kwh"] == pytest.approx(837.2 * 60 / 3600 / 1000, abs=1e-6)
    assert s["sent"]["meter"] == "meter_out_1" and s["received"]["meter"] == "meter_in_2"
    assert s["sent"]["n"] == 13 and len(s["sent"]["raw_digest"]) == 64
    assert s["tolerance_pct"] == 10.0 and s["lambda"] is None


def test_tolerance_boundaries():
    assert settle(recv_t_sup=54.0)["status"] == "ok"          # exactly 10 % loss
    assert settle(recv_t_sup=53.9)["status"] == "mismatch"    # 11 %
    assert settle(recv_t_sup=55.5)["status"] == "ok"          # -5 % (meter noise)
    assert settle(recv_t_sup=55.6)["status"] == "mismatch"    # -6 %: received more than sent


def test_site1_over_claim_is_a_mismatch():
    s = settle(sent_flow=1.2 * 1.3)
    assert s["status"] == "mismatch" and s["loss_pct"] > 25
    assert "outside [-5.0, 10.0] %" in s["reason"]


def test_missing_meter_is_a_mismatch():
    s = settle(recv=[])
    assert s["status"] == "mismatch" and s["reason"] == "no signed readings from meter_in_2"
    assert settle(sent=[], recv=[]) is None


def test_no_flow_on_both_sides_is_ok_in_v1_only():
    """Before site.json v4 (no flowmeter range) a period without flow settled as ok; v4: unmetered."""
    sent, recv = rows("esp32-01", "meter_out_1", 0.0, 55.0, 45.0), rows("esp32-02", "meter_in_2", 0.0, 54.5, 45.0)
    assert build_settlement(P12, DEP, START, 60, sent, recv, version=1)["status"] == "ok"


def test_simulated_meter_cannot_settle_as_real():
    with pytest.raises(NotRealDataError, match="cannot settle as settlement"):
        settle(recv_source="simulated")


def test_virtual_pipe_to_the_twin_is_settlement_sim():
    s = settle(pipe=P13, recv_kid="esp32-03", recv_source="simulated")
    assert s["type"] == "settlement_sim" and s["kind"] == "virtual" and s["status"] == "ok"
    assert s["received"]["source"] == "simulated" and s["sent"]["source"] == "measured"
    with pytest.raises(NotRealDataError):  # the twin claiming "measured" for its meter
        settle(pipe=P13, recv_kid="esp32-03", recv_source="measured")


def test_deterministic_and_anchor_message_small():
    a, b = settle(), settle()
    assert settlement_hash(a) == settlement_hash(b)
    msg = settlement_anchor_message(a)
    assert len(msg) < 1024 and settlement_hash(a).encode() in msg and b'"type":"settlement"' in msg


# ----------------------------------------------------------------------------- v4: flowmeter range
def test_a_reading_below_the_flowmeter_range_makes_the_period_unmetered():
    """YF-S201: flow_range_min 1.0 L/min (site.json v4). One reading of meter_out_1 under
    it -> "unmetered": not a mismatch, never anchored, the count is on its side."""
    sent = rows("esp32-01", P12.from_meter, 1.2, 55.0, 45.0)
    sent[3] = {**sent[3], "body": make_body("esp32-01", P12.from_meter, sent[3]["seq"], sent[3]["ts"],
                                            {"flow": 0.8, "T_supply": 55.0, "T_return": 45.0}, "measured")}
    s = settle(sent=sent)
    assert s["v"] == 2 and s["status"] == "unmetered"
    assert (s["sent"]["below_range"], s["received"]["below_range"]) == (1, 0)
    assert s["reason"] == "flow below the flowmeter range: 1 readings of meter_out_1 < 1.0 L/min"
    assert s["loss_pct"] is not None                 # shown for information, not compared


def test_pump_off_is_unmetered_not_ok():
    """0 L/min is below the range too: the YF-S201 cannot tell 0 from 0.9 L/min."""
    s = settle(sent_flow=0.0, recv=rows("esp32-02", P12.to_meter, 0.0, 54.5, 45.0))
    assert s["status"] == "unmetered" and s["sent"]["below_range"] == s["received"]["below_range"] == 13


def test_in_range_periods_carry_a_zero_count_and_v1_rebuilds_unchanged():
    s = settle()
    assert s["status"] == "ok" and s["sent"]["below_range"] == s["received"]["below_range"] == 0
    sent = rows("esp32-01", P12.from_meter, 0.5, 55.0, 45.0)
    recv = rows("esp32-02", P12.to_meter, 0.5, 54.5, 45.0)
    old = build_settlement(P12, DEP, START, 60, sent, recv, version=1)   # verify.py, pre-v4 records
    assert old["v"] == 1 and old["status"] == "ok" and "below_range" not in old["sent"]
