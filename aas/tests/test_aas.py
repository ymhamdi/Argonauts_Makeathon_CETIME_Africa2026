"""Contrat v4 -> AAS -> OPC UA, alimente par de VRAIS messages de la gateway (docs/dashboard-api.md).
Tests by Ons Sassi (nouvelle-version), moved to aas/ and extended for contract v4."""
import asyncio
import copy
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest
from asyncua import Client, ua
from basyx.aas import model
from basyx.aas.adapter.json import read_aas_json_file

from aas import aas_builder, contract as c3
from aas.nats_feed import read_password, subjects
from aas.opcua_server import run_server

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
DEP = c3.load()                                     # contract/site.example.json, no copy
FX = json.loads((HERE / "fixtures/feed_examples.json").read_text())
V4_INSTANCES = {"heater_1", "tank_hot_1", "pump_1", "meter_out_1", "ambient_1", "teg_1",
                "chiller_1", "tank_cold_1", "pump_2", "meter_in_2", "ambient_2",
                "twin_heater_1", "twin_tank_hot_1", "twin_chiller_1", "twin_tank_cold_1", "meter_in_3", "ambient_3"}


def test_contract_v4_valid_and_hash_matches_gateway():
    assert DEP["version"] == 4 and c3.validate(DEP).ok
    # meme hash que verified.contract_hash des messages reels de la gateway
    assert c3.contract_hash(DEP) == FX["verified_heater_1"]["verified"]["contract_hash"]


@pytest.mark.parametrize("name, needle", [               # the gateway's own config check (argosec.siteconfig)
    ("site.invalid.example.json", "chiller_1 needs heat at >= 75 degC but tank_hot_1 delivers 55 degC"),  # demo 5
    ("site.invalid-pipe.example.json", "carrier mismatch"),
    ("site.invalid-units.example.json", "unit 'L/min' but type tank declares 'm3'"),
])
def test_contract_invalid_examples_rejected(name, needle):
    rep = c3.validate(c3.load(c3.DEFAULT_SITE.parent / name))
    assert not rep.ok and any(needle in e for e in rep.errors), rep.errors


def test_simulated_pipe_must_be_virtual():
    bad = copy.deepcopy(DEP)
    next(p for p in bad["pipes"] if p["id"] == "pipe_13")["kind"] = "physical"
    assert any("virtual" in e for e in c3.validate(bad).errors)


def _store():
    return aas_builder.build(DEP)


def _sm(store, owner, name):
    return store.get_item(aas_builder.sm_id(owner, name))


def test_aas_types_instances_and_derived_from(tmp_path):
    store = _store()
    assert aas_builder.summary(store) == {"type_shells": 7, "instance_shells": 17, "submodels": 116}
    shells = [o for o in store if isinstance(o, model.AssetAdministrationShell)]
    assert {s.id_short for s in shells if s.asset_information.asset_kind == model.AssetKind.INSTANCE} == V4_INSTANCES
    assert {s.id_short for s in shells if s.asset_information.asset_kind == model.AssetKind.TYPE} == {
        "Type_heater", "Type_tank", "Type_pump", "Type_chiller", "Type_pipe_meter", "Type_ambient", "Type_teg"}
    inst = store.get_item(aas_builder.aas_id("instance", "twin_chiller_1"))
    assert inst.derived_from.key[0].value == aas_builder.aas_id("type", "chiller")
    aas_builder.export_json(store, str(tmp_path / "a.json"))
    with open(tmp_path / "a.json", encoding="utf-8") as f:
        assert len(list(read_aas_json_file(f))) == len(list(store))


def _q(el, t):
    return next((q.value for q in el.qualifier if q.type == t), None)


def test_aas_parameters_v4_names_units_and_origin():
    store = _store()
    td = _sm(store, "tank_hot_1", "TechnicalData")
    names = {e.id_short for e in td.submodel_element}
    assert {"volume_m3", "UA_loss", "T_out_nominal"} <= names
    assert not names & {"volume_L", "UA_W_per_K", "T_out_C", "P_nom_W"}
    ua_loss = td.get_referable("UA_loss")
    assert (ua_loss.value, _q(ua_loss, "unit"), _q(ua_loss, "estimated_by")) == (0.5, "W/K", "rls")
    vol = td.get_referable("volume_m3")
    assert (_q(vol, "unit"), _q(vol, "source"), _q(vol, "to_measure")) == ("m3", "datasheet", "True")
    cold = _sm(store, "tank_cold_1", "TechnicalData").get_referable("volume_m3")
    assert (_q(cold, "source"), _q(cold, "to_measure")) == ("design", "True")
    heater = _sm(store, "heater_1", "TechnicalData")
    assert heater.get_referable("P_nominal").value == 300
    assert (heater.get_referable("T_clamp").value, heater.get_referable("T_max").value) == (59, 60)
    assert _q(_sm(store, "meter_in_2", "TechnicalData").get_referable("flow_range_min"), "note") == "YF-S201"
    assert _sm(store, "heater_1", "EnergyModel").get_referable("ModelVersion").value == "site.json-v4"


def test_aas_energy_model_identified_iff_estimated_by():
    store = _store()
    em = _sm(store, "chiller_1", "EnergyModel")
    assert em.get_referable("Identified").value is True
    assert em.get_referable("theta").get_referable("COP_nominal").value == 0.7
    assert _sm(store, "heater_1", "EnergyModel").get_referable("Identified").value is False


def test_aas_simulated_site3_and_twin_of():
    store = _store()
    for mid in V4_INSTANCES:
        np_ = _sm(store, mid, "Nameplate")
        assert np_.get_referable("Simulated").value == (np_.get_referable("SiteId").value == "site3")
    assert _sm(store, "twin_heater_1", "Nameplate").get_referable("TwinOf").value == "heater_1"
    assert _sm(store, "twin_heater_1", "Nameplate").get_referable("Source").value == "simulated"


def test_aas_topology_pipes():
    store = _store()
    pipes = _sm(store, "tank_hot_1", "Topology").get_referable("Pipes")
    p12, p13 = pipes.get_referable("pipe_12"), pipes.get_referable("pipe_13")
    assert p12.get_referable("Virtual").value is False and p12.get_referable("Kind").value == "physical"
    assert p12.get_referable("ToMachine").value == "chiller_1"
    assert p12.get_referable("ExpectedLossPct").value == 5.0
    assert p12.get_referable("LossTolerancePct").value == 10.0      # expected + marge gateway (5)
    assert p13.get_referable("Virtual").value is True
    assert p13.get_referable("Settlement").value == "settlement_sim"
    # le compteur du site2 voit pipe_12 mais pas pipe_13
    assert {e.id_short for e in _sm(store, "meter_in_2", "Topology").get_referable("Pipes").value} == {"pipe_12"}
    feeds = _sm(store, "heater_1", "Topology").get_referable("Feeds")
    assert {e.id_short for e in feeds.value} == {"to_tank_hot_1"}


def test_aas_provenance_and_operational_data():
    store = _store()
    prov = _sm(store, "heater_1", "Provenance")
    assert prov.get_referable("HederaTopic").value == "0.0.11444106"
    assert prov.get_referable("ContractHash").value == c3.contract_hash(DEP)
    assert prov.get_referable("NatsSubject").value == "argonauts.site1.heater_1.verified"
    od = _sm(store, "chiller_1", "OperationalData")
    assert _q(od.get_referable("Q_cold"), "kind") == "estimated"
    assert _q(_sm(store, "pump_1", "OperationalData").get_referable("flow_rate"), "shared_from") == "meter_out_1.flow"
    p2 = _sm(store, "pump_2", "OperationalData").get_referable("flow_rate")
    assert (_q(p2, "kind"), _q(p2, "optional")) == ("estimated", "True")


def test_aas_v4_variables():
    """4 hot-tank layers, shared T_drive, estimated P_peltier, optional vib_rms and V_teg."""
    store = _store()
    names = lambda mid: [e.id_short for e in _sm(store, mid, "OperationalData").submodel_element]  # noqa: E731
    assert names("tank_hot_1") == names("twin_tank_hot_1") == ["T_top", "T_upper", "T_lower", "T_bot"]
    od = _sm(store, "chiller_1", "OperationalData")
    assert _q(od.get_referable("T_drive"), "shared_from") == "meter_in_2.T_supply"
    assert _q(od.get_referable("P_peltier"), "kind") == "estimated"
    vib = _sm(store, "pump_1", "OperationalData").get_referable("vib_rms")
    assert (_q(vib, "unit"), _q(vib, "optional")) == ("m/s2", "True")
    v = _sm(store, "teg_1", "OperationalData").get_referable("V_teg")
    assert (_q(v, "unit"), _q(v, "optional")) == ("V", "True")


def test_aas_build_is_deterministic(tmp_path):
    """Two builds in two interpreters (different hash seeds): the same bytes."""
    outs = []
    for seed in ("1", "2"):
        out = tmp_path / f"a{seed}.json"
        subprocess.run([sys.executable, "-m", "aas", "build", "--out", str(out)], cwd=REPO, check=True,
                       env={**os.environ, "PYTHONHASHSEED": seed}, capture_output=True)
        outs.append(out.read_bytes())
    assert outs[0] == outs[1]


def test_demo5_valid_accepted_invalid_rejected_with_reason():
    r = subprocess.run([sys.executable, "-m", "aas", "demo5"], cwd=REPO, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "ACCEPTED" in r.stdout and "REJECTED" in r.stdout and "75 degC" in r.stdout and "DEMO 5 PASSED" in r.stdout


def test_nats_subjects_site_by_site_never_raw():
    s = subjects(DEP)
    assert "argonauts.site1.*.verified" in s and "argonauts.site3.settlement_sim" in s
    assert "argonauts.site3.settlement" not in s and "argonauts.site1.settlement_sim" not in s
    assert not any(x.endswith("telemetry") or x.startswith("argonauts.*") or ">" in x for x in s)


def test_read_password_env_then_file(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text("NATS_PASS_DASHBOARD=x\nNATS_PASS_AAS=from-file\n")
    monkeypatch.delenv("NATS_PASS_AAS", raising=False)
    assert read_password("NATS_PASS_AAS", str(f)) == "from-file"
    monkeypatch.setenv("NATS_PASS_AAS", "from-env")
    assert read_password("NATS_PASS_AAS", str(f)) == "from-env"


# --- OPC UA alimente par les messages reels -----------------------------------------------------------

def _port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


async def _with_server(fn):
    port = _port()
    ep = f"opc.tcp://127.0.0.1:{port}/argonauts"
    stop, ready, box = asyncio.Event(), asyncio.Event(), {}
    task = asyncio.create_task(run_server(DEP, ep, stop=stop, ready=ready, on_ready=lambda s: box.update(s=s)))
    await asyncio.wait_for(ready.wait(), 20)
    try:
        async with Client(ep, timeout=5) as c:
            idx = await c.get_namespace_index("urn:argonauts:opcua")
            root = await c.nodes.objects.get_child(f"{idx}:Argonauts")

            async def node(path):
                return await root.get_child([f"{idx}:{p}" for p in path.split("/")])

            async def dv(path):
                return await (await node(path)).read_data_value(raise_on_bad_status=False)

            await fn(box["s"], node, dv)
    finally:
        stop.set()
        await asyncio.wait_for(task, 10)


def _subj(msg_key, subject):
    return subject, json.dumps(FX[msg_key]).encode()


def test_opcua_live_values_from_verified_feed():
    async def body(space, node, dv):
        assert (await dv("site1/heater_1/Telemetry/P_heater")).StatusCode.is_bad()   # rien recu
        await space.dispatch(*_subj("verified_heater_1", "argonauts.site1.heater_1.verified"))
        v = await dv("site1/heater_1/Telemetry/P_heater")
        assert v.Value.Value == pytest.approx(215.915) and v.StatusCode.is_good()
        assert int(v.SourceTimestamp.timestamp() * 1000) == FX["verified_heater_1"]["ts"]
        assert int(v.ServerTimestamp.timestamp() * 1000) == FX["verified_heater_1"]["verified"]["at"]
        assert (await dv("site1/heater_1/Telemetry/cutoff_tripped")).Value.Value is False
        assert (await dv("site1/heater_1/Online")).Value.Value is True
        assert (await dv("site1/heater_1/Provenance/Kid")).Value.Value == "esp32-01"
        assert (await dv("site1/heater_1/Provenance/Seq")).Value.Value == 21087
        assert (await dv("site1/heater_1/Provenance/ContractHashMatches")).Value.Value is True
        assert (await dv("site3/twin_heater_1/Simulated")).Value.Value is True
        eu = await (await node("site1/heater_1/Telemetry/P_heater")).get_child("0:EngineeringUnits")
        assert (await eu.read_value()).DisplayName.Text == "W"
        # lecture seule
        with pytest.raises(ua.UaStatusCodeError):
            await (await node("site1/heater_1/Telemetry/P_heater")).write_value(
                ua.DataValue(ua.Variant(1.0, ua.VariantType.Double)))
    asyncio.run(_with_server(body))


def test_opcua_shared_sensor_null_and_unknown_machine():
    async def body(space, node, dv):
        msg = copy.deepcopy(FX["verified_heater_1"])
        b = json.loads(msg["body"])
        b.update(machine="meter_out_1", values={"flow": 1.2, "T_supply": 53.9, "T_return": None})
        msg.update(machine="meter_out_1", body=json.dumps(b))
        await space.dispatch("argonauts.site1.meter_out_1.verified", json.dumps(msg).encode())
        assert (await dv("site1/pump_1/Telemetry/flow_rate")).Value.Value == 1.2     # meme capteur
        assert (await dv("site1/meter_out_1/Telemetry/T_return")).StatusCode.name == "BadNoData"
        msg.update(machine="chiller_9")
        await space.dispatch("argonauts.site1.chiller_9.verified", json.dumps(msg).encode())
        msg.update(machine="heater_1", site="site2")        # mauvais site : ignore
        await space.dispatch("argonauts.site2.heater_1.verified", json.dumps(msg).encode())
        assert space.stats["ignored"] == 2
    asyncio.run(_with_server(body))


def test_opcua_datetime_nodes_start_valid_and_site3_proof_na():
    """Before any message every node reads (no BadInternalError): DateTimes carry a placeholder
    with BadWaitingForInitialData. The twin site is never batched: its Proof says so."""
    async def body(space, node, dv):
        for path in ("Contract/LastMessageAt", "site1/Proof/UpdatedAt", "Pipes/pipe_12/Settlement/PeriodStart",
                     "site1/heater_1/Provenance/VerifiedAt", "site1/heater_1/Record/PeriodStart"):
            v = await dv(path)            # a Bad status carries no value to the client (OPC UA Part 4)
            assert v.StatusCode.name == "BadWaitingForInitialData", (path, v.StatusCode)
        # the node is typed DateTime (created with a 1970 placeholder; an untyped empty one gave BadInternalError)
        assert await (await node("site1/Proof/UpdatedAt")).read_data_type_as_variant_type() == ua.VariantType.DateTime
        assert (await dv("site3/Proof/LatestRoot")).Value.Value == "n/a (simulated)"
        assert (await dv("site3/Proof/BatchState")).Value.Value == "n/a (simulated)"
        assert (await dv("site3/Proof/UpdatedAt")).StatusCode.name == "BadNotSupported"
        assert (await dv("site3/twin_heater_1/Provenance/LatestRoot")).Value.Value == "n/a (simulated)"
        assert (await dv("site1/Proof/LatestRoot")).Value.Value == ""
    asyncio.run(_with_server(body))


def test_opcua_v4_shared_t_drive_and_below_range():
    """chiller_1.T_drive is filled from meter_in_2.T_supply; a flow under the YF-S201 range
    (verified.below_range) is shown Uncertain, on the meter and on pump_1.flow_rate."""
    async def body(space, node, dv):
        msg = copy.deepcopy(FX["verified_heater_1"])
        b = json.loads(msg["body"])
        b.update(machine="meter_in_2", device="esp32-02", values={"flow": 1.2, "T_supply": 53.8, "T_return": 51.5})
        msg.update(machine="meter_in_2", site="site2", kid="esp32-02", body=json.dumps(b))
        await space.dispatch("argonauts.site2.meter_in_2.verified", json.dumps(msg).encode())
        assert (await dv("site2/chiller_1/Telemetry/T_drive")).Value.Value == pytest.approx(53.8)
        b.update(machine="meter_out_1", device="esp32-01", values={"flow": 0.6, "T_supply": 50.0, "T_return": 48.0})
        msg.update(machine="meter_out_1", site="site1", kid="esp32-01", body=json.dumps(b))
        msg["verified"] = dict(msg["verified"], below_range=["flow"])
        await space.dispatch("argonauts.site1.meter_out_1.verified", json.dumps(msg).encode())
        for path in ("site1/meter_out_1/Telemetry/flow", "site1/pump_1/Telemetry/flow_rate"):
            v = await dv(path)
            assert v.Value.Value == pytest.approx(0.6) and v.StatusCode.name == "UncertainSensorNotAccurate", path
        assert (await dv("site1/meter_out_1/Telemetry/T_supply")).StatusCode.is_good()
        assert (await dv("site1/meter_out_1/Provenance/BelowRange")).Value.Value == "flow"
    asyncio.run(_with_server(body))


def test_opcua_unmetered_settlement():
    async def body(space, node, dv):
        st = copy.deepcopy(FX["settlement_pipe_12"])
        st["settlement"].update(status="unmetered", reason="flow below the flowmeter range: 3 readings of meter_out_1 < 1.0 L/min")
        st["settlement"]["sent"]["below_range"] = 3
        st["state"] = "unmetered"
        await space.dispatch("argonauts.site1.settlement", json.dumps(st).encode())
        assert (await dv("Pipes/pipe_12/Settlement/Status")).Value.Value == "unmetered"
        assert (await dv("Pipes/pipe_12/Settlement/Unmetered")).Value.Value is True
        assert (await dv("Pipes/pipe_12/Settlement/BelowRangeSent")).Value.Value == 3
        assert (await dv("Pipes/pipe_12/Settlement/State")).Value.Value == "unmetered"
        proof = dict(FX["proof_settlement"], status="unmetered", unmetered=True, state="unmetered", hedera=None)
        await space.dispatch("argonauts.site1.proof.status", json.dumps(proof).encode())
        assert (await dv("Pipes/pipe_12/Settlement/Unmetered")).Value.Value is True
    asyncio.run(_with_server(body))


def test_opcua_record_proof_and_settlement():
    async def body(space, node, dv):
        await space.dispatch(*_subj("record_pump_1", "argonauts.site1.pump_1.record"))
        assert (await dv("site1/pump_1/Record/kWh_P_pump")).Value.Value == pytest.approx(5.5e-05)
        assert (await dv("site1/pump_1/Record/Batch")).Value.Value == "site1:1794821880"
        pending = dict(FX["proof_batch_anchored"], state="pending", hedera=None)
        await space.dispatch("argonauts.site1.proof.status", json.dumps(pending).encode())
        assert (await dv("site1/Proof/LatestRoot")).Value.Value == ""             # pas encore ancre
        await space.dispatch(*_subj("proof_batch_anchored", "argonauts.site1.proof.status"))
        root = FX["proof_batch_anchored"]["root"]
        assert (await dv("site1/Proof/LatestRoot")).Value.Value == root
        assert (await dv("site1/Proof/HederaSeq")).Value.Value == 175
        assert (await dv("site1/heater_1/Provenance/LatestRoot")).Value.Value == root
        assert (await dv("site2/chiller_1/Provenance/LatestRoot")).Value.Value == ""
        await space.dispatch(*_subj("settlement_pipe_12", "argonauts.site1.settlement"))
        assert (await dv("Pipes/pipe_12/Settlement/Status")).Value.Value == "ok"
        assert (await dv("Pipes/pipe_12/Settlement/Unmetered")).Value.Value is False
        assert (await dv("Pipes/pipe_12/Settlement/BelowRangeSent")).Value.Value == 0
        assert (await dv("Pipes/pipe_12/Settlement/LossPct")).Value.Value == pytest.approx(5.5298)
        await space.dispatch(*_subj("proof_settlement", "argonauts.site1.proof.status"))
        assert (await dv("Pipes/pipe_12/Settlement/State")).Value.Value == "anchored"
        assert (await dv("Pipes/pipe_13/Virtual")).Value.Value is True
    asyncio.run(_with_server(body))


@pytest.mark.skipif(not os.environ.get("ARGONAUTS_LIVE_NATS"),
                    reason="test live : ARGONAUTS_LIVE_NATS=tls://localhost:4222 + NATS_PASS_AAS + NATS_CA")
def test_live_nats_feed():
    from aas.nats_feed import NatsFeed

    async def main():
        feed = NatsFeed(DEP, os.environ["ARGONAUTS_LIVE_NATS"], "aas", read_password(), os.environ.get("NATS_CA"))
        port = _port()
        stop, box = asyncio.Event(), {}
        task = asyncio.create_task(run_server(DEP, f"opc.tcp://127.0.0.1:{port}/argonauts", feed=feed, stop=stop,
                                              on_ready=lambda s: box.update(s=s)))
        for _ in range(40):                     # un paquet toutes les 5 s par machine
            await asyncio.sleep(0.5)
            if box.get("s") and box["s"].stats["verified"] >= 17:
                break
        stop.set()
        await task
        assert box["s"].stats["verified"] >= 17
    asyncio.run(main())


def test_opcua_warming_up_and_estimated_p_pump():
    async def body(space, node, dv):
        rec = copy.deepcopy(FX["record_pump_1"])
        rec["warming_up"] = True
        await space.dispatch("argonauts.site1.pump_1.record", json.dumps(rec).encode())
        assert (await dv("site1/pump_1/Record/Estimated")).Value.Value == "P_pump"
        assert (await dv("site1/pump_1/Record/WarmingUp")).Value.Value is True
        st = copy.deepcopy(FX["settlement_pipe_12"])
        st["settlement"].update(status="warming_up", reason="site1 in boot_safe")
        st["state"] = "warming_up"
        await space.dispatch("argonauts.site1.settlement", json.dumps(st).encode())
        assert (await dv("Pipes/pipe_12/Settlement/WarmingUp")).Value.Value is True
        assert (await dv("Pipes/pipe_12/Settlement/Unmetered")).Value.Value is False
        batch = dict(FX["proof_batch_anchored"], warming_up=True)
        await space.dispatch("argonauts.site1.proof.status", json.dumps(batch).encode())
        assert (await dv("site1/Proof/WarmingUp")).Value.Value is True
    asyncio.run(_with_server(body))
