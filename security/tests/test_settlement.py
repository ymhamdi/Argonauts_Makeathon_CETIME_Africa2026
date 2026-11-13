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
                         {"c_p_j_per_kg_k": 4000, "rho_kg_per_l": 0.5}) == pytest.approx(400.0)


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


def test_no_flow_on_both_sides_is_ok():
    assert settle(sent_flow=0.0, recv=rows("esp32-02", "meter_in_2", 0.0, 54.5, 45.0))["status"] == "ok"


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
