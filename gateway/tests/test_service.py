import json

import pytest

from argogw.config import PERIOD_DEV_S, PERIOD_PROD_S, Settings
from argogw.outbox import backoff, backend_of
from argogw.service import Gateway
from argogw.store import SchemaError, Store
from argosec.merkle import merkle_proof, merkle_root, verify_proof
from argosec.records import record_leaf
from gwfakes import T0, FakeAnchor, FakeGraph, tsubj

S1, S2 = f"site1:{int(T0)}", f"site2:{int(T0)}"


def feed(gw, devices, start, seconds=60, step=5, twin=True):
    """Telemetry + heartbeat for heater_1 (site1), chiller_1 (site2) and the twin of heater_1 (site3)."""
    out = []
    machines = [("esp32-01", "heater_1", {"P_heater": 300.0, "duty": 0.9, "cutoff_tripped": False}),
                ("esp32-02", "chiller_1", {"P_peltier": 60.0, "duty": 1.0, "Q_cold": 42.0})]
    if twin:
        machines.append(("esp32-03", "twin_heater_1", {"P_heater": 298.0, "duty": 0.9, "cutoff_tripped": False}))
    for i in range(0, seconds, step):
        t = start + i
        for kid, m, vals in machines:
            out += gw.on_message(tsubj(m), devices.env(kid, m, t, vals), now=t)
            out += gw.on_message(tsubj(m, "heartbeat"), devices.env(kid, m, t), now=t)
    return out


def subjects(pubs):
    return [s for s, _ in pubs]


def test_dev_mode_period():
    assert Settings.from_env(dev=True, env={}).period_s == PERIOD_DEV_S == 60
    assert Settings.from_env(dev=False, env={}).period_s == PERIOD_PROD_S == 900
    assert Settings.from_env(env={"ARGONAUTS_DEV": "1"}).period_s == 60


def test_one_batch_per_measured_site_and_twin_never_batched(settings, devices):
    anchor, graph = FakeAnchor(), FakeGraph()
    gw = Gateway(settings, anchor, graph, now=T0)
    pubs = feed(gw, devices, T0)
    assert {"argonauts.site1.heater_1.status", "argonauts.site2.chiller_1.status",
            "argonauts.site3.twin_heater_1.status"} <= set(subjects(pubs))

    pubs = gw.tick(T0 + 64)                                           # within 5 s grace: nothing closes
    assert not any(s.endswith(".record") for s in subjects(pubs))
    pubs = gw.tick(T0 + 66)
    recs = {s: json.loads(p) for s, p in pubs if s.endswith(".record")}
    assert set(recs) == {"argonauts.site1.heater_1.record", "argonauts.site2.chiller_1.record"}
    heater = recs["argonauts.site1.heater_1.record"]
    assert heater["batch"] == S1 and heater["record"]["site"] == "site1"
    assert heater["record"]["n"] == 12 and heater["record"]["avg"]["P_heater"] == 300.0
    assert heater["record"]["avg"]["cutoff_tripped"] == 0.0      # bool -> fraction of the period tripped
    assert heater["record"]["kwh"]["P_heater"] == pytest.approx(300 * 55 / 3600 / 1000, abs=1e-6)
    # the twin is stored (signed, simulated) but is in no batch
    assert gw.store.db.execute("SELECT COUNT(*) FROM readings WHERE source='simulated'").fetchone()[0] == 12
    assert [r["site"] for r in gw.store.db.execute("SELECT site FROM batches ORDER BY site")] == ["site1", "site2"]
    assert gw.store.db.execute("SELECT COUNT(*) FROM records WHERE machine LIKE 'twin_%'").fetchone()[0] == 0

    proofs = {s: json.loads(p) for s, p in pubs if s.endswith("proof.status")}
    assert set(proofs) == {"argonauts.site1.proof.status", "argonauts.site2.proof.status"}
    p1 = proofs["argonauts.site1.proof.status"]
    leaf = record_leaf(heater["record"])
    assert p1["kind"] == "batch" and p1["site"] == "site1" and p1["state"] == "pending"
    assert p1["root"] == merkle_root([leaf]).hex()
    assert verify_proof(leaf, merkle_proof([leaf], 0), bytes.fromhex(p1["root"]))

    pubs = gw.outbox_step(T0 + 67)
    states = {json.loads(p)["batch"]: json.loads(p)["state"] for s, p in pubs if s.endswith("proof.status")}
    assert states == {S1: "anchored", S2: "anchored"}
    msgs = [json.loads(m) for m in anchor.messages]
    assert sorted(m["site"] for m in msgs if m["type"] == "batch") == ["site1", "site2"]
    assert any(m["type"] == "config" and m["kind"] == "site" for m in msgs)  # running config anchored
    gw.outbox_step(T0 + 68)
    assert S1 in graph.batches and S2 in graph.anchors
    assert json.loads(gw._proof(S1, T0 + 68)[1])["neo4j"] == "written"


def test_each_site_has_its_own_hash_chain(settings, devices):
    anchor = FakeAnchor()
    gw = Gateway(settings, anchor, FakeGraph(), now=T0)
    feed(gw, devices, T0)
    gw.tick(T0 + 66)
    feed(gw, devices, T0 + 66, seconds=50)
    gw.tick(T0 + 126)
    gw.outbox_step(T0 + 127)
    b = [json.loads(m) for m in anchor.messages if json.loads(m)["type"] == "batch"]
    by_site = {s: [m for m in b if m["site"] == s] for s in ("site1", "site2")}
    for s, chain in by_site.items():
        assert len(chain) == 2 and chain[0]["prev"] is None and chain[1]["prev"] == chain[0]["root"], s


def test_outbox_retries_when_hedera_and_neo4j_down(settings, devices):
    anchor, graph = FakeAnchor(), FakeGraph(down=True)
    gw = Gateway(settings, anchor, graph, now=T0)
    gw.outbox_step(T0)            # config + key registry anchored while Hedera is up
    anchor.fail = 3               # then Hedera goes down for 3 probes
    feed(gw, devices, T0, twin=False)
    gw.tick(T0 + 66)

    calls = anchor.calls
    pubs = gw.outbox_step(T0 + 67)
    st = {json.loads(p)["batch"]: json.loads(p) for _, p in pubs}
    assert st[S1]["state"] == st[S2]["state"] == "retrying" and st[S1]["neo4j"] == "pending"
    assert anchor.calls == calls + 1                        # one probe, not one timeout per batch
    item = {r["ref"]: r for r in gw.store.db.execute("SELECT * FROM outbox WHERE kind='hedera_batch'")}
    assert item[S1]["attempts"] == 1 and item[S1]["next_at"] == pytest.approx(T0 + 67 + backoff(1))
    assert item[S2]["attempts"] == 0 and item[S2]["next_at"] == item[S1]["next_at"]   # held with it
    assert "unreachable" in item[S1]["last_error"]

    assert gw.outbox_step(T0 + 68) == []                    # not due yet: no hammering
    t = T0 + 67
    for n in (1, 2):
        t += backoff(n)
        gw.outbox_step(t)                                   # probes 2 and 3 fail
    assert gw.store.batch(S1)["state"] == "retrying" and anchor.calls == calls + 3
    gw.outbox_step(t + backoff(3))                          # Hedera back: the whole queue flushes
    assert gw.store.batch(S1)["state"] == "anchored" and gw.store.batch(S2)["state"] == "anchored"
    msgs = [json.loads(m) for m in anchor.messages if json.loads(m)["type"] == "batch"]
    assert [(m["batch"], m["start"]) for m in msgs[-2:]] == [(S1, int(T0)), (S2, int(T0))]  # original period, in order
    assert graph.batches == {}                              # neo4j still down: still queued

    graph.down = False
    for t in (T0 + 600, T0 + 601):
        gw.outbox_step(t)
    assert {S1, S2} <= set(graph.batches) and {S1, S2} <= set(graph.anchors)
    assert gw.store.pending_outbox() == []
    st = json.loads(gw._proof(S1, T0 + 602)[1])
    assert st == {**st, "state": "anchored", "neo4j": "written"}


def test_status_shows_the_control_mode_and_publishes_its_changes(settings, devices):
    gw = Gateway(settings, FakeAnchor(), FakeGraph(), now=T0)

    def hb(t, values=None, m="heater_1", kid="esp32-01"):
        return {s: json.loads(p) for s, p in gw.on_message(tsubj(m, "heartbeat"), devices.env(kid, m, t, values), now=t)}
    st = hb(T0, {"mode": "boot_safe"})["argonauts.site1.heater_1.status"]
    assert (st["online"], st["mode"]) == (True, "boot_safe")
    assert hb(T0 + 5, {"mode": "boot_safe"}) == {}                      # no change: no extra message
    assert hb(T0 + 10, {"mode": "remote"})["argonauts.site1.heater_1.status"]["mode"] == "remote"
    assert hb(T0 + 15, {}) == {}                                         # no mode: keeps the last one
    st = hb(T0 + 80, {"mode": "local_fallback"})["argonauts.site1.heater_1.status"]
    assert (st["online"], st["mode"]) == (True, "local_fallback")
    twin = hb(T0, None, "twin_heater_1", "esp32-03")["argonauts.site3.twin_heater_1.status"]
    assert twin["mode"] is None                                          # the twin has no STM32


def test_outbox_per_backend_and_retry_ceiling(settings, devices):
    """Each backend drains on its own (a dead Hedera never holds Neo4j writes back), and
    the dev retry ceiling keeps a demo's recovery under 30 s."""
    assert backend_of("hedera_batch") == "hedera" and backend_of("neo4j_settlement") == "neo4j"
    assert backoff(10, 30) == 30 and backoff(10) == 300
    assert Settings.from_env(dev=True, env={}).retry_max_s == 30
    assert Settings.from_env(dev=False, env={}).retry_max_s == 300
    anchor, graph = FakeAnchor(fail=99), FakeGraph()
    gw = Gateway(settings, anchor, graph, now=T0)
    feed(gw, devices, T0, twin=False)
    gw.tick(T0 + 66)
    from argogw.outbox import OutboxWorker
    neo = OutboxWorker(gw.store, anchor, graph, gw.dep, backend="neo4j")
    hed = OutboxWorker(gw.store, anchor, graph, gw.dep, backend="hedera")
    calls = anchor.calls
    neo.run_due(T0 + 67)
    assert anchor.calls == calls and {S1, S2} <= set(graph.batches)   # Neo4j written, Hedera untouched
    hed.run_due(T0 + 67)
    assert anchor.calls == calls + 1 and gw.store.batch(S1)["state"] == "retrying"


def test_outbox_survives_restart(settings, devices):
    gw = Gateway(settings, FakeAnchor(fail=99), FakeGraph(down=True), now=T0)
    feed(gw, devices, T0)
    gw.tick(T0 + 66)
    gw.outbox_step(T0 + 67)
    gw.store.close()
    anchor = FakeAnchor()
    gw2 = Gateway(settings, anchor, FakeGraph(), now=T0 + 1000)
    gw2.outbox_step(T0 + 1000)
    assert gw2.store.batch(S1)["state"] == "anchored"


def test_offline_after_15s_without_heartbeat(settings, devices):
    gw = Gateway(settings, FakeAnchor(), FakeGraph(), now=T0)
    gw.on_message(tsubj("heater_1", "heartbeat"), devices.env("esp32-01", "heater_1", T0), now=T0)
    gw.on_message(tsubj("twin_heater_1", "heartbeat"), devices.env("esp32-03", "twin_heater_1", T0), now=T0)
    assert gw.liveness.online["heater_1"] and gw.liveness.online["twin_heater_1"]
    early = [json.loads(p) for s, p in gw.tick(T0 + 14.9) if s == "argonauts.site1.heater_1.status"]
    assert all(st["online"] for st in early)
    pubs = gw.tick(T0 + 15.1)
    st = {s: json.loads(p) for s, p in pubs if s.endswith(".status")}
    assert st["argonauts.site1.heater_1.status"]["online"] is False
    assert st["argonauts.site3.twin_heater_1.status"]["online"] is False


def test_rejects_published_on_the_site_of_the_subject(settings, devices):
    gw = Gateway(settings, FakeAnchor(), FakeGraph(), now=T0)
    raw = devices.env("esp32-02", "chiller_1", T0, {"P_peltier": 1.0})
    gw.on_message(tsubj("chiller_1"), raw, now=T0)
    pubs = gw.on_message(tsubj("chiller_1"), raw, now=T0)
    assert pubs[0][0] == "argonauts.site2.security.reject"
    assert json.loads(pubs[0][1])["reason"] == "replay"
    lie = devices.env("esp32-03", "twin_heater_1", T0, {"P_heater": 290.0}, source="measured")
    pubs = gw.on_message(tsubj("twin_heater_1"), lie, now=T0)
    assert pubs[0][0] == "argonauts.site3.security.reject"
    assert gw.rejected == {"replay": 1, "source_mismatch": 1}


def test_refuses_to_start_with_invalid_site(settings):
    from argosec.siteconfig import CONTRACT_DIR
    settings.site_path = CONTRACT_DIR / "site.invalid.example.json"
    with pytest.raises(SystemExit, match="chiller_1"):
        Gateway(settings, FakeAnchor(), FakeGraph(), now=T0)


def test_refuses_a_single_site_v1_database(tmp_path):
    import sqlite3
    db = tmp_path / "old.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE readings (id INTEGER PRIMARY KEY, kid TEXT, machine TEXT)")
    c.close()
    with pytest.raises(SchemaError, match="single-site"):
        Store(db)


def test_backoff_never_overflows_after_days_of_retries():
    """1024 failed tries (Hedera unreachable for days) crashed the gateway: 2 ** 1023 overflowed."""
    assert backoff(1) == 5.0 and backoff(3) == 20.0
    for n in (1024, 5000, 10**6):
        assert backoff(n) == 300.0 and backoff(n, max_s=30.0) == 30.0
