import json

import pytest

from argogw.config import PERIOD_DEV_S, PERIOD_PROD_S, Settings
from argogw.outbox import backoff
from argogw.service import Gateway
from argosec.merkle import merkle_proof, merkle_root, verify_proof
from argosec.records import record_leaf
from gwfakes import T0, FakeAnchor, FakeGraph, tsubj


def feed(gw, devices, start, seconds=60, step=5):
    """Telemetry + heartbeat for heater_1 (esp32-01) and chiller_1 (esp32-02)."""
    out = []
    for i in range(0, seconds, step):
        t = start + i
        for kid, m, vals in (("esp32-01", "heater_1", {"T_out": 55.0, "P_el": 300.0}),
                             ("esp32-02", "chiller_1", {"T_hot_in": 50.0, "T_cold_out": 12.0, "P_el": 60.0})):
            out += gw.on_message(tsubj(m), devices.env(kid, m, t, vals), now=t)
            out += gw.on_message(tsubj(m, "heartbeat"), devices.env(kid, m, t), now=t)
    return out


def subjects(pubs):
    return [s for s, _ in pubs]


def test_dev_mode_period():
    assert Settings.from_env(dev=True, env={}).period_s == PERIOD_DEV_S == 60
    assert Settings.from_env(dev=False, env={}).period_s == PERIOD_PROD_S == 900
    assert Settings.from_env(env={"ARGONAUTS_DEV": "1"}).period_s == 60


def test_period_closes_into_merkle_batch_and_anchors(settings, devices):
    anchor, graph = FakeAnchor(), FakeGraph()
    gw = Gateway(settings, anchor, graph, now=T0)
    pubs = feed(gw, devices, T0)
    assert "argonauts.site1.heater_1.status" in subjects(pubs)       # came online

    pubs = gw.tick(T0 + 64)                                           # within 5 s grace: nothing closes
    assert not any(s.endswith(".record") for s in subjects(pubs))
    assert gw.store.batch("site1:%d" % T0) is None
    pubs = gw.tick(T0 + 66)
    recs = [json.loads(p) for s, p in pubs if s.endswith(".record")]
    assert [r["record"]["machine"] for r in recs] == ["chiller_1", "heater_1"]
    heater = recs[1]["record"]
    assert heater["n"] == 12 and heater["avg"]["P_el"] == 300.0
    assert heater["kwh"]["P_el"] == pytest.approx(300 * 55 / 3600 / 1000, abs=1e-6)  # 11 x 5 s, 6-decimal canonical

    leaves = [record_leaf(r["record"]) for r in recs]
    root = merkle_root(leaves)
    proof = json.loads([p for s, p in pubs if s.endswith("proof.status")][0])
    assert proof["root"] == root.hex() and proof["state"] == "pending"
    assert verify_proof(leaves[1], merkle_proof(leaves, 1), root)

    pubs = gw.outbox_step(T0 + 67)
    st = json.loads(pubs[-1][1])
    msgs = [json.loads(m) for m in anchor.messages]
    batch_msg = next(m for m in msgs if m["type"] == "batch")
    assert batch_msg["root"] == root.hex() and batch_msg["prev"] is None
    assert st["state"] == "anchored" and st["hedera"]["topic"] == "0.0.4242"
    assert any(m["type"] == "config" for m in msgs)                   # running config anchored
    gw.outbox_step(T0 + 68)
    assert f"site1:{int(T0)}" in graph.batches and f"site1:{int(T0)}" in graph.anchors
    assert json.loads(gw._proof(f"site1:{int(T0)}", T0 + 68)[1])["neo4j"] == "written"


def test_batches_form_a_hash_chain(settings, devices):
    anchor = FakeAnchor()
    gw = Gateway(settings, anchor, FakeGraph(), now=T0)
    feed(gw, devices, T0)
    gw.tick(T0 + 66)
    feed(gw, devices, T0 + 66, seconds=50)
    gw.tick(T0 + 126)
    gw.outbox_step(T0 + 127)
    b = [json.loads(m) for m in anchor.messages if json.loads(m)["type"] == "batch"]
    assert len(b) == 2 and b[1]["prev"] == b[0]["root"]


def test_outbox_retries_when_hedera_and_neo4j_down(settings, devices):
    anchor, graph = FakeAnchor(fail=2), FakeGraph(down=True)
    gw = Gateway(settings, anchor, graph, now=T0)
    feed(gw, devices, T0)
    gw.tick(T0 + 66)
    bid = f"site1:{int(T0)}"

    st = json.loads(gw.outbox_step(T0 + 67)[-1][1])
    assert st["state"] == "retrying" and st["neo4j"] == "pending"
    item = gw.store.db.execute("SELECT * FROM outbox WHERE kind='hedera_batch'").fetchone()
    assert item["attempts"] == 1 and item["next_at"] == pytest.approx(T0 + 67 + backoff(1))
    assert "unreachable" in item["last_error"]

    assert gw.outbox_step(T0 + 68) == []                    # not due yet: no hammering
    gw.outbox_step(T0 + 67 + backoff(1))                    # 2nd attempt fails too
    gw.outbox_step(T0 + 300)                                # 3rd succeeds
    assert gw.store.batch(bid)["state"] == "anchored"
    assert graph.batches == {}                              # neo4j still down: still queued

    graph.down = False
    for t in (T0 + 600, T0 + 601):
        gw.outbox_step(t)
    assert bid in graph.batches and bid in graph.anchors
    assert gw.store.pending_outbox() == []
    st = json.loads(gw._proof(bid, T0 + 602)[1])
    assert st == {**st, "state": "anchored", "neo4j": "written"}


def test_outbox_survives_restart(settings, devices):
    gw = Gateway(settings, FakeAnchor(fail=99), FakeGraph(down=True), now=T0)
    feed(gw, devices, T0)
    gw.tick(T0 + 66)
    gw.outbox_step(T0 + 67)
    gw.store.close()
    anchor = FakeAnchor()
    gw2 = Gateway(settings, anchor, FakeGraph(), now=T0 + 1000)
    gw2.outbox_step(T0 + 1000)
    assert gw2.store.batch(f"site1:{int(T0)}")["state"] == "anchored"


def test_offline_after_15s_without_heartbeat(settings, devices):
    gw = Gateway(settings, FakeAnchor(), FakeGraph(), now=T0)
    gw.on_message(tsubj("heater_1", "heartbeat"), devices.env("esp32-01", "heater_1", T0), now=T0)
    assert gw.liveness.online["heater_1"]
    early = [json.loads(p) for s, p in gw.tick(T0 + 14.9) if s == "argonauts.site1.heater_1.status"]
    assert all(st["online"] for st in early)
    pubs = gw.tick(T0 + 15.1)
    st = [json.loads(p) for s, p in pubs if s == "argonauts.site1.heater_1.status"]
    assert st and st[0]["online"] is False


def test_rejects_published(settings, devices):
    gw = Gateway(settings, FakeAnchor(), FakeGraph(), now=T0)
    raw = devices.env("esp32-01", "heater_1", T0, {"T_out": 1})
    gw.on_message(tsubj("heater_1"), raw, now=T0)
    pubs = gw.on_message(tsubj("heater_1"), raw, now=T0)
    assert pubs[0][0] == "argonauts.site1.security.reject"
    assert json.loads(pubs[0][1])["reason"] == "replay" and gw.rejected == {"replay": 1}


def test_refuses_to_start_with_invalid_site(settings):
    from argosec.siteconfig import CONTRACT_DIR
    settings.site_path = CONTRACT_DIR / "site.invalid.example.json"
    with pytest.raises(SystemExit, match="chiller_1"):
        Gateway(settings, FakeAnchor(), FakeGraph(), now=T0)
