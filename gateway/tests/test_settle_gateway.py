"""Two-sided pipe settlement through the real gateway code (Hedera + Neo4j mocked)."""
import json
import sys
from pathlib import Path

import pytest

from argogw.service import Gateway
from argosec.keys import Keyring
from gwfakes import DEP, T0, FakeAnchor, FakeGraph, tsubj

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "security"))
import verify  # noqa: E402

P12, P13 = f"pipe_12:{int(T0)}", f"pipe_13:{int(T0)}"


def feed_meters(gw, devices, start=T0, overclaim=1.0, recv_t_sup=54.5, twin=True, received=True):
    """5 s readings of the pipe meters for one 1-minute period.
    site1 sends 1.2 L/min at 55/45 degC; site2 receives with 5 % loss; the twin mirrors site2."""
    out = []
    for i in range(0, 60, 5):
        t = start + i
        msgs = [("esp32-01", "meter_out_1", {"flow": 1.2 * overclaim, "T_supply": 55.0, "T_return": 45.0})]
        if received:
            msgs.append(("esp32-02", "meter_in_2", {"flow": 1.2, "T_supply": recv_t_sup, "T_return": 45.0}))
        if twin:
            msgs.append(("esp32-03", "meter_in_3", {"flow": 1.2, "T_supply": 54.6, "T_return": 45.0}))
        for kid, m, v in msgs:
            out += gw.on_message(tsubj(m), devices.env(kid, m, t, v), now=t)
    return out


def by_subject(pubs):
    out = {}
    for s, p in pubs:
        out.setdefault(s, []).append(json.loads(p))
    return out


def test_balanced_pipe_settles_and_is_anchored(settings, devices):
    anchor, graph = FakeAnchor(), FakeGraph()
    gw = Gateway(settings, anchor, graph, now=T0)
    feed_meters(gw, devices)
    pubs = by_subject(gw.tick(T0 + 66))

    for site in ("site1", "site2"):
        msg = pubs[f"argonauts.{site}.settlement"][0]
        assert msg["settlement"]["id"] == P12 and msg["settlement"]["status"] == "ok" and msg["state"] == "pending"
        assert msg["settlement"]["loss_pct"] == pytest.approx(5.0, abs=0.01)
        st = [p for p in pubs[f"argonauts.{site}.proof.status"] if p["kind"] == "settlement"][0]
        assert st["id"] == P12 and st["mismatch"] is False and st["state"] == "pending"
    assert not any(s.endswith(".alert") for s in pubs)

    pubs = by_subject(gw.outbox_step(T0 + 67))
    st = [p for p in pubs["argonauts.site1.proof.status"] if p.get("kind") == "settlement" and p["id"] == P12][-1]
    assert st["state"] == "anchored" and st["hedera"]["topic"] == "0.0.4242"
    hed = [json.loads(m) for m in anchor.messages if json.loads(m)["type"] == "settlement"]
    assert len(hed) == 1 and hed[0]["id"] == P12 and hed[0]["sha256"] == st["sha256"]
    gw.outbox_step(T0 + 68)
    assert graph.settlements[P12]["status"] == "ok" and graph.settlements[P12]["hedera_tx"]


def test_site1_over_claim_raises_a_mismatch_flag(settings, devices):
    anchor, graph = FakeAnchor(), FakeGraph()
    gw = Gateway(settings, anchor, graph, now=T0)
    feed_meters(gw, devices, overclaim=1.3)          # site1 claims 30 % more flow than it sent
    pubs = by_subject(gw.tick(T0 + 66))

    for site in ("site1", "site2"):
        alert = pubs[f"argonauts.{site}.alert"][0]
        assert alert["type"] == "settlement_mismatch" and alert["severity"] == "critical"
        assert alert["pipe"] == "pipe_12" and alert["loss_pct"] > 25 and alert["tolerance_pct"] == 10.0
        st = [p for p in pubs[f"argonauts.{site}.proof.status"] if p["kind"] == "settlement"][0]
        assert st["mismatch"] is True and st["state"] == "flagged" and st["status"] == "mismatch"
    gw.outbox_step(T0 + 67)
    gw.outbox_step(T0 + 68)
    assert not any(json.loads(m)["type"] == "settlement" for m in anchor.messages)   # never anchored
    assert graph.settlements[P12]["status"] == "mismatch"                           # flagged in Neo4j
    assert gw.store.settlement(P12)["state"] == "flagged"


def test_receiver_over_claim_is_a_mismatch(settings, devices):
    gw = Gateway(settings, FakeAnchor(), FakeGraph(), now=T0)
    feed_meters(gw, devices, recv_t_sup=56.0)        # site2 claims more heat than site1 sent
    assert gw.store.settlement(P12) is None
    gw.tick(T0 + 66)
    assert gw.store.settlement(P12)["status"] == "mismatch"


def test_missing_receiver_meter_is_a_mismatch(settings, devices):
    gw = Gateway(settings, FakeAnchor(), FakeGraph(), now=T0)
    feed_meters(gw, devices, received=False, twin=False)
    gw.tick(T0 + 66)
    rec = json.loads(gw.store.settlement(P12)["record"])
    assert rec["status"] == "mismatch" and rec["reason"] == "no signed readings from meter_in_2"


def test_twin_settles_only_to_settlement_sim(settings, devices):
    anchor, graph = FakeAnchor(), FakeGraph()
    gw = Gateway(settings, anchor, graph, now=T0)
    feed_meters(gw, devices)
    pubs = by_subject(gw.tick(T0 + 66))
    sim = pubs["argonauts.site3.settlement_sim"][0]["settlement"]
    assert sim["id"] == P13 and sim["type"] == "settlement_sim" and sim["status"] == "ok"
    # never on the real sites' feeds, never as a real settlement
    assert all(m["settlement"]["type"] == "settlement" for s in ("site1", "site2")
               for m in pubs[f"argonauts.{s}.settlement"])
    assert "argonauts.site1.settlement_sim" not in pubs and "argonauts.site3.settlement" not in pubs
    assert not any(p["kind"] == "settlement" and p["id"] == P13 for p in pubs["argonauts.site1.proof.status"])
    gw.outbox_step(T0 + 67)
    gw.outbox_step(T0 + 68)
    types = {json.loads(m)["id"]: json.loads(m)["type"] for m in anchor.messages if "id" in json.loads(m)}
    assert types == {P12: "settlement", P13: "settlement_sim"}
    assert graph.settlements[P13]["type"] == "settlement_sim"


def test_settlement_waits_in_outbox_when_hedera_is_down(settings, devices):
    anchor = FakeAnchor()
    gw = Gateway(settings, anchor, FakeGraph(), now=T0)
    gw.outbox_step(T0)
    anchor.fail = 99
    feed_meters(gw, devices, twin=False)
    gw.tick(T0 + 66)
    pubs = by_subject(gw.outbox_step(T0 + 67))
    st = [p for p in pubs["argonauts.site1.proof.status"] if p.get("kind") == "settlement"][-1]
    assert st["state"] == "retrying"
    anchor.fail = 0
    gw.outbox_step(T0 + 400)
    assert gw.store.settlement(P12)["state"] == "anchored"


# ------------------------------------------------------------------ verifier
@pytest.fixture
def settled_db(settings, devices):
    anchor = FakeAnchor()
    gw = Gateway(settings, anchor, FakeGraph(), now=T0)
    feed_meters(gw, devices)
    gw.tick(T0 + 66)
    feed_meters(gw, devices, start=T0 + 60, overclaim=1.3)
    gw.tick(T0 + 126)
    gw.outbox_step(T0 + 127)
    gw.store.close()
    return settings.db_path, anchor, Keyring.from_devices_json(devices.path)


def vrun(db, anchor, ring):
    return verify.verify_db(db, site=DEP, keyring=ring, topic=anchor.topic, fetch=lambda t, s: anchor.by_seq(s))


def test_verifier_recomputes_settlements(settled_db):
    db, anchor, ring = settled_db
    rep = vrun(db, anchor, ring)
    assert rep.verdict == "UNTOUCHED"
    kinds = {(r.kind, r.batch_id): r for r in rep.results}
    assert kinds[("settlement", P12)].ok and kinds[("settlement_sim", P13)].ok
    flagged = kinds[("settlement", f"pipe_12:{int(T0) + 60}")]
    assert flagged.flagged and "MISMATCH" in flagged.summary


def test_verifier_detects_a_rewritten_meter_reading(settled_db, tmp_path):
    import sqlite3
    db, anchor, ring = settled_db
    copy = tmp_path / "c.db"
    verify.copy_db(Path(db), copy)
    c = sqlite3.connect(copy)
    rid, body = c.execute("SELECT id, body FROM readings WHERE machine='meter_out_1' AND period_start=?",
                          (int(T0),)).fetchone()
    c.execute("UPDATE readings SET body=? WHERE id=?", (body.replace('"flow":1.2', '"flow":1.5'), rid))
    c.commit()
    c.close()
    rep = vrun(copy, anchor, ring)
    assert rep.verdict == "TAMPERED"
    bad = [r for r in rep.results if r.batch_id == P12][0]
    assert any("SIGNATURE INVALID" in w for w in bad.reasons)
    assert any("!= Hedera" in w for w in bad.reasons)


def test_flow_below_the_yf_s201_range_gives_an_unmetered_period(settings, devices):
    """site.json v4: pump at 0.4 -> 0.8 L/min, under flow_range_min 1.0 on both meters.
    The period is "unmetered": not anchored, not a mismatch (no alert), shown on proof.status."""
    anchor, graph = FakeAnchor(), FakeGraph()
    gw = Gateway(settings, anchor, graph, now=T0)
    feed_meters(gw, devices, overclaim=0.8 / 1.2, twin=False)        # meter_out_1 at 0.8 L/min
    pubs = by_subject(gw.tick(T0 + 66))
    for site in ("site1", "site2"):
        rec = pubs[f"argonauts.{site}.settlement"][0]
        assert rec["settlement"]["status"] == "unmetered" and rec["state"] == "unmetered"
        assert rec["settlement"]["sent"]["below_range"] == 12 and rec["settlement"]["received"]["below_range"] == 0
        st = [p for p in pubs[f"argonauts.{site}.proof.status"] if p["kind"] == "settlement"][0]
        assert (st["status"], st["state"], st["unmetered"], st["mismatch"]) == ("unmetered", "unmetered", True, False)
    # no alert on the real sites (site3 gets pipe_13's own mismatch here: the twin sends no meter_in_3)
    assert not any(s.endswith(".alert") for s in pubs if not s.startswith("argonauts.site3"))
    gw.outbox_step(T0 + 67)
    gw.outbox_step(T0 + 68)
    assert not [m for m in anchor.messages if json.loads(m)["type"] == "settlement"]       # never anchored
    assert graph.settlements[P12]["status"] == "unmetered"


def test_boot_safe_period_is_warming_up_not_a_metering_failure(settings, devices):
    """A signed heartbeat with mode boot_safe in the period: the board is warming up (no
    setpoint yet). Its settlement is "warming_up" (never anchored, no alert), and the
    batch proof and record messages say so: never shown as unmetered or mismatch."""
    anchor, graph = FakeAnchor(), FakeGraph()
    gw = Gateway(settings, anchor, graph, now=T0)
    gw.on_message(tsubj("heater_1", "heartbeat"), devices.env("esp32-01", "heater_1", T0 + 1, {"mode": "boot_safe"}),
                  now=T0 + 1)
    feed_meters(gw, devices, overclaim=0.6 / 1.2)                  # boot_safe pump 0.3: 0.6 L/min
    pubs = by_subject(gw.tick(T0 + 66))
    for site in ("site1", "site2"):
        rec = pubs[f"argonauts.{site}.settlement"][0]
        assert (rec["settlement"]["status"], rec["state"]) == ("warming_up", "warming_up")
        assert "site1 in boot_safe" in rec["settlement"]["reason"]
        st = [p for p in pubs[f"argonauts.{site}.proof.status"] if p["kind"] == "settlement"][0]
        assert (st["warming_up"], st["unmetered"], st["mismatch"]) == (True, False, False)
    batch = [p for p in pubs["argonauts.site1.proof.status"] if p["kind"] == "batch"][0]
    assert batch["warming_up"] is True
    assert pubs["argonauts.site1.meter_out_1.record"][0]["warming_up"] is True
    assert [p for p in pubs["argonauts.site2.proof.status"] if p["kind"] == "batch"][0]["warming_up"] is False
    assert not any(s.endswith(".alert") for s in pubs if not s.startswith("argonauts.site3"))
    gw.outbox_step(T0 + 67)
    gw.outbox_step(T0 + 68)
    assert not [m for m in anchor.messages if json.loads(m)["type"] == "settlement"]
    assert graph.settlements[P12]["status"] == "warming_up"
