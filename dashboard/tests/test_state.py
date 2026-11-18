"""Dashboard backend: message handling (argodash.state), the WebSocket framing, the SQLite
fallback. Messages are shaped like the real ones in docs/dashboard-api.md."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
from pathlib import Path

import pytest

DASH = Path(__file__).resolve().parents[1]
ROOT = DASH.parent
sys.path.insert(0, str(DASH))

from argosec.siteconfig import load_site  # noqa: E402

from argodash import server as W  # noqa: E402
from argodash.sources import SqliteSource, load_aas, read_keeper_rejects, read_planner_log  # noqa: E402
from argodash.state import DashState, parse_subject  # noqa: E402

DEP = load_site(ROOT / "contract" / "site.example.json")
T0 = 1_794_821_880_000


class Clock:
    def __init__(self, ms: int = T0):
        self.ms = ms

    def __call__(self) -> float:
        return self.ms / 1000


def env(machine: str, values: dict, ts: int, seq: int, kid: str = "esp32-01", source: str = "measured",
        below: list | None = None) -> dict:
    body = json.dumps({"device": kid, "machine": machine, "seq": seq, "ts": ts, "source": source, "values": values},
                      separators=(",", ":"))
    return {"v": 1, "kid": kid, "body": body, "sig": "x", "verified": {"at": ts + 50, "below_range": below or []}}


@pytest.fixture
def st():
    return DashState(DEP, clock=Clock())


def test_parse_subject():
    assert parse_subject("argonauts.site1.heater_1.verified") == ("site1", "heater_1", "verified")
    assert parse_subject("argonauts.site1.proof.status") == ("site1", None, "proof.status")
    assert parse_subject("argonauts.site2.security.reject") == ("site2", None, "security.reject")
    assert parse_subject("argonauts.site3.settlement_sim") == ("site3", None, "settlement_sim")
    assert parse_subject("other.site1.x.y") is None


def test_verified_reading_becomes_the_live_value_and_a_chart_point(st):
    assert st.handle("argonauts.site1.tank_hot_1.verified",
                     env("tank_hot_1", {"T_top": 53.4, "T_upper": 51.0, "T_lower": 49.0, "T_bot": 46.0}, T0, 10))
    lt = st.summary()["machines"]["tank_hot_1"]["latest"]
    assert lt["values"]["T_top"] == 53.4 and lt["seq"] == 10 and lt["source"] == "measured"
    assert [k for k, _, _ in st.take_points()] == ["tank_hot_1"]
    assert st.take_points() == []


def test_garbage_is_never_shown(st):
    v = st.version
    assert not st.handle("argonauts.site1.heater_1.verified", {"body": "not json"})
    assert not st.handle("argonauts.site1.heater_1.verified", "string")
    assert not st.handle("argonauts.site1.nope_9.verified", env("nope_9", {"x": 1}, T0, 1))
    # body naming another machine than the subject: ignored
    assert not st.handle("argonauts.site1.heater_1.verified", env("pump_1", {"duty": 0.6}, T0, 1))
    assert st.version == v and st.summary()["machines"]["heater_1"]["latest"] is None


def test_buffered_packets_after_a_netcut_fill_the_chart_not_the_live_value(st):
    st.handle("argonauts.site2.tank_cold_1.verified", env("tank_cold_1", {"T_cold": 11.0}, T0 + 10_000, 20, "esp32-02"))
    st.handle("argonauts.site2.tank_cold_1.verified", env("tank_cold_1", {"T_cold": 12.0}, T0, 18, "esp32-02"))
    assert st.latest["tank_cold_1"]["values"]["T_cold"] == 11.0
    assert [t for t, _ in st.series["tank_cold_1"]] == [T0, T0 + 10_000]      # sorted


def test_online_and_mode_from_heartbeats_then_offline_after_15_s():
    clk = Clock()
    st = DashState(DEP, clock=clk)
    hb = {"v": 1, "kid": "esp32-01", "sig": "x",
          "body": json.dumps({"device": "esp32-01", "machine": "heater_1", "seq": 1, "ts": T0, "values": {"mode": "remote"}})}
    st.handle("argonauts.site1.heater_1.heartbeat", hb, T0)
    s = st.summary()
    assert s["machines"]["heater_1"]["online"] is True and s["sites"]["site1"]["mode"]["mode"] == "remote"
    assert s["machines"]["pump_1"]["online"] is None                       # nothing heard: unknown, not offline
    clk.ms += 16_000
    assert st.summary()["machines"]["heater_1"]["online"] is False
    st.handle("argonauts.site1.heater_1.status", {"machine": "heater_1", "online": False, "last_seen": T0,
                                                  "mode": "local_fallback", "ts": clk.ms}, clk.ms)
    assert st.summary()["machines"]["heater_1"]["online"] is False


def test_batch_proof_record_and_hedera(st):
    rec = {"record": {"machine": "pump_1", "n": 12, "kwh": {"P_pump": 5.5e-05}, "period_start": 1794821880,
                      "period_end": 1794821940, "estimated": {"P_pump": "P_nominal * duty"},
                      "shared": {"flow_rate": "meter_out_1.flow"}, "site": "site1", "v": 3},
           "leaf": "e3", "batch": "site1:1794821880", "index": 3, "warming_up": False}
    st.handle("argonauts.site1.pump_1.record", rec)
    st.handle("argonauts.site1.proof.status", {"kind": "batch", "site": "site1", "batch": "site1:1794821880",
                                               "root": "de2c", "n": 5, "state": "pending", "hedera": None})
    st.handle("argonauts.site1.proof.status", {"kind": "batch", "site": "site1", "batch": "site1:1794821880",
                                               "root": "de2c", "n": 5, "state": "anchored", "warming_up": False,
                                               "hedera": {"topic": "0.0.11444106", "seq": 175, "tx": "t"}})
    [b] = st.summary()["batches"]
    assert b["state"] == "anchored" and b["hedera"]["seq"] == 175 and b["period_start"] == 1794821880
    assert b["records"]["pump_1"]["estimated"] == {"P_pump": "P_nominal * duty"}


def settlement(status="ok", sent=0.003043, received=0.002875, loss=5.53, kind="settlement", pipe="pipe_12", start=1794821880):
    return {"settlement": {"id": f"{pipe}:{start}", "type": kind, "pipe": pipe, "kind": "physical", "status": status,
                           "e_sent_kwh": sent, "e_received_kwh": received, "loss_pct": loss, "tolerance_pct": 10.0,
                           "margin_pct": 5.0, "period_start": start, "period_end": start + 60, "reason": None,
                           "sent": {"site": "site1", "meter": "meter_out_1", "n": 12, "below_range": 0, "kwh": sent},
                           "received": {"site": "site2", "meter": "meter_in_2", "n": 12, "below_range": 0,
                                        "kwh": received, "source": "measured"}},
            "sha256": "b2e8", "state": "pending" if status == "ok" else "flagged"}


def test_settlement_published_on_both_sites_is_one_row_and_proof_updates_it(st):
    st.handle("argonauts.site1.settlement", settlement())
    st.handle("argonauts.site2.settlement", settlement())
    st.handle("argonauts.site1.proof.status", {"kind": "settlement", "id": "pipe_12:1794821880", "status": "ok",
                                               "state": "anchored", "hedera": {"topic": "t", "seq": 177}})
    [s] = st.summary()["settlements"]
    assert s["status"] == "ok" and s["state"] == "anchored" and s["hedera"]["seq"] == 177
    assert s["sent"]["meter"] == "meter_out_1" and s["received"]["n"] == 12


def test_twin_settlement_kept_apart(st):
    st.handle("argonauts.site1.settlement", settlement())
    st.handle("argonauts.site3.settlement_sim", settlement(kind="settlement_sim", pipe="pipe_13"))
    types = {s["id"]: s["type"] for s in st.summary()["settlements"]}
    assert types == {"pipe_12:1794821880": "settlement", "pipe_13:1794821880": "settlement_sim"}


def test_mismatch_alert_on_site1_and_site2_shows_once(st):
    a = {"type": "settlement_mismatch", "severity": "critical", "settlement": "pipe_12:1794821940",
         "settlement_type": "settlement", "pipe": "pipe_12", "loss_pct": 23.6, "tolerance_pct": 10.0, "ts": T0}
    st.handle("argonauts.site1.alert", a)
    st.handle("argonauts.site2.alert", a)
    assert [x["type"] for x in st.summary()["alerts"]] == ["settlement_mismatch"]


def test_twin_divergence_raised_then_cleared(st):
    a = {"type": "twin_divergence", "state": "raised", "severity": "warning", "site": "site1", "machine": "tank_hot_1",
         "twin": "twin_tank_hot_1", "variable": "T_top", "unit": "degC", "measured": 53.4, "simulated": 58.0,
         "diff": 4.6, "threshold": 2.0, "ts": T0}
    st.handle("argonauts.site1.alert", a)
    st.handle("argonauts.site3.alert", a)
    assert len(st.summary()["active"]) == 1 and len(st.summary()["alerts"]) == 1
    st.handle("argonauts.site1.alert", {**a, "state": "cleared", "severity": "info", "ts": T0 + 9000})
    s = st.summary()
    assert s["active"] == [] and [x["state"] for x in s["alerts"]] == ["cleared", "raised"]


def test_security_reject_is_an_event_with_counts(st):
    for reason in ("replay", "bad_sig", "bad_sig"):
        st.handle("argonauts.site1.security.reject", {"kid": "esp32-01", "subject": "argonauts.site1.heater_1.telemetry",
                                                      "reason": reason, "ts": T0 + len(st.rejects)})
    s = st.summary()
    assert s["reject_counts"] == {"replay": 1, "bad_sig": 2} and len(s["rejects"]) == 3
    assert {a["type"] for a in s["alerts"]} == {"security_reject"}
    assert all(m["latest"] is None for m in s["machines"].values())          # never a value


def test_cutoff_tripped_is_raised_and_cleared_from_verified_values(st):
    st.handle("argonauts.site1.heater_1.verified", env("heater_1", {"P_heater": 0, "duty": 0.7, "cutoff_tripped": True}, T0, 1))
    assert [a["type"] for a in st.summary()["active"]] == ["cutoff_tripped"]
    st.handle("argonauts.site1.heater_1.verified", env("heater_1", {"P_heater": 210, "duty": 0.7, "cutoff_tripped": False},
                                                      T0 + 5000, 2))
    s = st.summary()
    assert s["active"] == [] and [a["state"] for a in s["alerts"]] == ["cleared", "raised"]


def test_planner_request_accepted_when_the_keeper_republishes_its_plan(st):
    st.handle("argonauts.site1.heater_1.setpoint_request", {"value": 0.72, "ttl_s": 900, "ts": T0, "plan_id": "p1"})
    st.handle("argonauts.site1.pump_1.setpoint_request", {"value": 0.6, "ttl_s": 900, "ts": T0, "plan_id": "p1"})
    st.handle("argonauts.site1.heater_1.setpoint", {"v": 1, "machine": "heater_1", "var": "duty", "value": 0.72,
                                                    "setpoint_id": 9, "plan_id": "p1", "valid_until": T0 + 900_000,
                                                    "mirror_of": None, "ts": T0 + 100})
    st.handle("argonauts.site3.twin_heater_1.setpoint", {"value": 0.72, "setpoint_id": 9, "plan_id": "p1",
                                                         "mirror_of": "heater_1", "ts": T0 + 100})
    st.keeper_rejects([{"ts": T0 + 50, "site": "site1", "machine": "pump_1", "reason": "out_of_range"}])
    [p] = st.summary()["plans"]
    assert p["machines"]["heater_1"]["state"] == "acceptée"
    assert p["machines"]["pump_1"]["state"] == "refusée"
    assert "twin_heater_1" in st.summary()["twin_setpoints"] and "twin_heater_1" not in st.summary()["setpoints"]
    assert st.summary()["plan_stats"] == {"accepted": 1, "rejected": 1}
    st.handle("argonauts.site1.heater_1.setpoint_request", {"value": 0.5, "ttl_s": 900, "ts": T0 + 300_000, "plan_id": "p2"})
    assert st.summary()["plan_count"] == 2                 # "décisions MPC" on the overview


def test_twin_gap_against_the_real_machine(st):
    st.handle("argonauts.site1.tank_hot_1.verified", env("tank_hot_1", {"T_top": 53.0}, T0, 1))
    st.handle("argonauts.site3.twin_tank_hot_1.verified",
              env("twin_tank_hot_1", {"T_top": 57.5}, T0 + 2000, 1, "esp32-03", "simulated"))
    g = st.summary()["gaps"]["twin_tank_hot_1"]["T_top"]
    assert g["diff"] == 4.5 and g["threshold"] == 2.0 and g["real"] == "tank_hot_1"
    assert "gap:twin_tank_hot_1" in st.series
    # too far apart in time: not compared
    st.handle("argonauts.site3.twin_tank_hot_1.verified",
              env("twin_tank_hot_1", {"T_top": 60.0}, T0 + 60_000, 2, "esp32-03", "simulated"))
    assert st.summary()["gaps"]["twin_tank_hot_1"]["T_top"]["diff"] == 4.5


def test_demo_events_badconfig_and_tamper(st):
    st.demo_events_update([{"ts": T0, "kind": "badconfig", "file": "contract/site.invalid.example.json",
                            "accepted": False, "reasons": ["chiller_1 needs 75 degC"]},
                           {"ts": T0 + 1, "kind": "tamper", "original": "UNTOUCHED", "tampered": "TAMPERED",
                            "failing": [{"id": "site1:1794821880", "kind": "batch", "reasons": ["root"]}]}])
    st.demo_events_update([{"ts": T0, "kind": "badconfig", "file": "x", "reasons": []}])       # already seen
    s = st.summary()
    assert [a["type"] for a in s["alerts"]] == ["config_rejected"]
    assert s["tamper_demo"]["tampered"] == "TAMPERED" and len(s["demo_events"]) == 2


def test_summary_is_json_and_carries_no_secret(st, monkeypatch):
    st.handle("argonauts.site1.heater_1.verified", env("heater_1", {"P_heater": 1.0}, T0, 1))
    text = json.dumps({"state": st.summary(), "contract": W.contract_view(DEP, {"NATS_PASS_DASHBOARD": "s3cret",
                                                                             "HEDERA_TOPIC_ID": "0.0.1"})})
    assert "s3cret" not in text and "PASS" not in text


def test_websocket_frames_roundtrip():
    payload = json.dumps({"t": "state", "x": "é" * 70000}).encode()
    for data in (b"hi", b"x" * 300, payload):
        frame = W.ws_frame(data)
        loop = asyncio.new_event_loop()
        try:
            r = asyncio.StreamReader(loop=loop)
            r.feed_data(frame)
            r.feed_eof()
            op, got = loop.run_until_complete(W.read_frame(r))
        finally:
            loop.close()
        assert op == 1 and got == data
    # a masked client frame (what a browser sends)
    mask = b"\x01\x02\x03\x04"
    raw = bytes([0x88, 0x80 | 2]) + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(b"\x03\xe8"))
    loop = asyncio.new_event_loop()
    try:
        r = asyncio.StreamReader(loop=loop)
        r.feed_data(raw)
        assert loop.run_until_complete(W.read_frame(r)) == (0x8, b"\x03\xe8")
    finally:
        loop.close()


def test_websocket_accept_key_rfc6455_example():
    import base64
    import hashlib
    key = "dGhlIHNhbXBsZSBub25jZQ=="
    assert base64.b64encode(hashlib.sha1((key + W.WS_GUID).encode()).digest()).decode() == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="


def test_sqlite_fallback_loads_verified_history_and_proofs(tmp_path):
    from argogw.store import SCHEMA
    db = tmp_path / "gw.db"
    c = sqlite3.connect(db)
    c.executescript(SCHEMA)
    now = int(__import__("time").time() * 1000)
    e = env("tank_hot_1", {"T_top": 50.1}, now - 5000, 7)
    c.execute("INSERT INTO readings(kid,site,machine,source,seq,ts,rx_ts,period_start,body,sig) VALUES (?,?,?,?,?,?,?,?,?,?)",
              ("esp32-01", "site1", "tank_hot_1", "measured", 7, now - 5000, now - 4900, (now // 60000) * 60, e["body"], "x"))
    e2 = env("meter_out_1", {"flow": 0.6, "T_supply": 50, "T_return": 48}, now - 5000, 8)
    c.execute("INSERT INTO readings(kid,site,machine,source,seq,ts,rx_ts,period_start,body,sig) VALUES (?,?,?,?,?,?,?,?,?,?)",
              ("esp32-01", "site1", "meter_out_1", "measured", 8, now - 5000, now - 4900, (now // 60000) * 60, e2["body"], "x"))
    ps = (now // 60000) * 60 - 60
    c.execute("INSERT INTO batches(batch_id,site,period_start,period_end,root,n,state,hedera_topic,hedera_seq,hedera_tx,"
              "created) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
              (f"site1:{ps}", "site1", ps, ps + 60, "ab", 6, "anchored", "0.0.1", 42, "tx", now / 1000))
    c.commit()
    c.close()
    st = DashState(DEP)
    n = SqliteSource(db).load_history(st, 900)
    s = st.summary()
    assert n == 2 and s["machines"]["tank_hot_1"]["latest"]["values"]["T_top"] == 50.1
    assert s["machines"]["meter_out_1"]["latest"]["below_range"] == ["flow"]     # 0.6 L/min < YF-S201 range
    assert s["batches"][0]["hedera"]["seq"] == 42 and s["feed"]["last_msg"] is None   # DB data is not "live"


def test_log_parsers(tmp_path):
    pl = tmp_path / "planner.log"
    pl.write_text("2026-11-17 02:10:52,265 INFO    edge_ai.planner: plan mpc-1 duties {'heater_1': 0.567, 'pump_1': 0.6} "
                  "solve 1.94 s slack {'hot_lo': 0.0} rules {'cutoff_forced_heater_off': False} modes {'site1': 'remote'}\n"
                  "2026-11-17 02:10:52,269 INFO    edge_ai.planner:   heater_1   0.567 accepted (setpoint_id 169)\n",
                  encoding="utf-8")
    [x] = read_planner_log(pl)
    assert x["plan_id"] == "mpc-1" and x["duties"]["heater_1"] == 0.567 and x["solve_s"] == 1.94
    assert x["rules"] == {"cutoff_forced_heater_off": False} and x["modes"] == {"site1": "remote"}
    assert "options" not in x                              # the planner does not log its options today
    with pl.open("a", encoding="utf-8") as f:              # if it does (docs/dashboard-api.md): bars on the overview
        f.write("2026-11-17 02:10:52,270 INFO    edge_ai.planner: options {'pompes 40 %': 1.92, 'pompes 60 %': 1.31} "
                "chosen 'pompes 60 %'\n")
    [x] = read_planner_log(pl)
    assert x["options"] == {"costs": {"pompes 40 %": 1.92, "pompes 60 %": 1.31}, "chosen": "pompes 60 %"}
    kl = tmp_path / "keeper.log"
    kl.write_text("2026-11-17 02:00:47,365 WARNING argogw.keeper: REJECT argonauts.site1.heater_1.setpoint_request: "
                  "out_of_range (value 1.2 outside 0..1)\n", encoding="utf-8")
    assert read_keeper_rejects(kl)[0]["machine"] == "heater_1"


def test_aas_view_types_and_instances():
    p = ROOT / "gateway" / "data" / "aas" / "aas.json"
    if not p.exists():
        pytest.skip("no AAS built (python -m aas build)")
    v = load_aas(p)
    names = {t["name"] for t in v["types"]}
    assert {"heater", "tank", "pump", "chiller", "pipe_meter", "ambient", "teg"} <= names
    heater = next(t for t in v["types"] if t["name"] == "heater")
    assert {i["name"] for i in heater["instances"]} == {"heater_1", "twin_heater_1"}
    p_nom = next(p for p in heater["instances"][0]["parameters"] if p["name"] == "P_nominal")
    assert p_nom["unit"] == "W" and p_nom.get("source")


def test_cusum_curve_follows_the_gateway_law_one_step_per_twin_reading(st):
    from argogw.twin import TwinMonitor
    tm = TwinMonitor(DEP)
    for k in range(30):
        t = T0 + k * 5000
        for m, kid, src, v in (("tank_hot_1", "esp32-01", "measured", 50.0),
                               ("twin_tank_hot_1", "esp32-03", "simulated", 51.6)):
            st.handle(f"argonauts.x.{m}.verified", env(m, {"T_top": v}, t + (500 if src == "simulated" else 0), k + 1,
                                                    kid, src))
            tm.observe(m, {"T_top": v}, t + (500 if src == "simulated" else 0), t)
    c = st.summary()["cusum"]["twin_tank_hot_1"]["T_top"]
    assert c["s"] == round(tm.cusum[("twin_tank_hot_1", "T_top")], 4) == 18.0     # 30 x 0.6, at the cap
    assert c["threshold"] == 12.0 and c["margin"] == 1.0 and c["over"] is True
    assert any("cusum:T_top" in v for _, v in st.series["gap:twin_tank_hot_1"])


def test_twin_gap_pairs_readings_of_the_same_window_only(st):
    """Like the gateway (argogw.twin.PAIR_MS): at a big plan step the real reading of the new
    window is not drawn against the twin's previous one (no 130 W spike on the gap chart)."""
    for t, real, twin in ((T0, 16.1, 16.7), (T0 + 5000, 146.1, 146.5)):
        st.handle("argonauts.site1.heater_1.verified", env("heater_1", {"P_heater": real}, t, t))
        st.handle("argonauts.site3.twin_heater_1.verified",
                  env("twin_heater_1", {"P_heater": twin}, t, t, "esp32-03", "simulated"))
    diffs = [v["P_heater"] for _, v in st.series["gap:twin_heater_1"] if "P_heater" in v]
    assert diffs == [pytest.approx(0.6), pytest.approx(0.4)]


def test_mode_safe_with_its_trip_and_the_safety_trip_alert_stays_active_until_cleared(st):
    hb = {"v": 1, "kid": "esp32-01", "sig": "x",
          "body": json.dumps({"device": "esp32-01", "machine": "pump_1", "seq": 1, "ts": T0,
                              "values": {"mode": "safe", "trip": "leak"}})}
    st.handle("argonauts.site1.pump_1.heartbeat", hb, T0)
    assert st.summary()["sites"]["site1"]["mode"] == {"mode": "safe", "rx": T0, "trip": "leak"}
    up = {"type": "safety_trip", "state": "raised", "severity": "critical", "site": "site1", "device": "esp32-01",
          "reason": "leak", "mode": "safe", "ts": T0}
    assert st.handle("argonauts.site1.alert", up, T0)
    s = st.summary()
    assert [a["type"] for a in s["active"]] == ["safety_trip"] and s["alerts"][0]["reason"] == "leak"
    st.handle("argonauts.site1.alert", {**up, "state": "cleared", "severity": "info", "mode": "boot_safe",
                                        "ts": T0 + 60_000}, T0 + 60_000)
    s = st.summary()
    assert s["active"] == [] and [a["state"] for a in s["alerts"]] == ["cleared", "raised"]


def test_sim24_panel_reads_the_edge_ai_summary_and_says_it_is_a_simulation():
    from argodash.sources import SIM24, read_sim24
    s = read_sim24(ROOT / SIM24)
    assert s["kind"] == "simulation" and s["hours"] == 24.0
    assert s["energy_wh"]["mpc"] < s["energy_wh"]["fixed"]
    assert round(s["saving_pct"]) == 21                      # 5645 Wh -> 4463 Wh: -21 % electricity
    assert read_sim24(ROOT / "nope.json") is None            # missing: nothing invented
