import asyncio
import json
from pathlib import Path

import pytest
from asyncua import Client, ua

from argonauts_aas import aas_builder_v1 as aas_builder, certs, validator
from argonauts_aas.opcua_legacy import run_server

ROOT = Path(__file__).resolve().parents[1]
CFG = json.loads((ROOT / "contract/legacy/site.v1.json").read_text())


def load(name):
    return json.loads((ROOT / "examples" / name).read_text())


def test_site_json_valid():
    assert validator.validate(CFG).ok


def test_demo5_valid_accepted():
    assert validator.validate(validator.merge(CFG, load("add_machine_valid.json"))).ok


def test_demo5_invalid_rejected_with_reason():
    rep = validator.validate(validator.merge(CFG, load("add_machine_invalid.json")))
    assert not rep.ok
    assert "75.0" in rep.errors[0] and "55.0" in rep.errors[0]


def test_carrier_mismatch():
    bad = validator.merge(CFG, {"links": [{"id": "x", "from": "chiller_2", "to": "tank_hot_1",
                                            "carrier": "cold", "kind": "pipe"}]})
    assert any("porteurs incompatibles" in e for e in validator.validate(bad).errors)


def test_wrong_unit_and_range():
    import copy
    c = copy.deepcopy(CFG)
    c["machines"][1]["params"]["volume_L"]["unit"] = "m3"
    c["machines"][1]["params"]["SOC_max"]["value"] = 1.7
    errs = validator.validate(c).errors
    assert any("attendu 'L'" in e for e in errs) and any("hors plage" in e for e in errs)


def test_virtual_link_required_for_simulated_site():
    patch = {"links": [{"id": "p13", "from": "tank_hot_1", "to": "chiller_twin_3",
                        "carrier": "heat", "kind": "pipe", "loss_tolerance_pct": 5}]}
    assert not validator.validate(validator.merge(CFG, patch)).ok
    patch["links"][0]["virtual"] = True
    assert validator.validate(validator.merge(CFG, patch)).ok


def test_aas_build_and_derived_from(tmp_path):
    store = aas_builder.build(CFG)
    s = aas_builder.summary(store)
    assert s["instance_shells"] == len(CFG["machines"])
    inst = store.get_identifiable(aas_builder.aas_id("instance", "chiller_2"))
    assert inst.derived_from is not None
    aas_builder.export_json(store, str(tmp_path / "a.json"))
    assert (tmp_path / "a.json").stat().st_size > 1000


async def _client_roundtrip(url, secure_args=None):
    c = Client(url)
    if secure_args:
        await c.set_security_string(secure_args)
    async with c:
        idx = await c.get_namespace_index("urn:argonauts:opcua")
        node = await c.nodes.objects.get_child([f"{idx}:Argonauts", f"{idx}:site2", f"{idx}:chiller_2",
                                                f"{idx}:TechnicalData", f"{idx}:T_in_min_C"])
        assert await node.read_value() == 45.0
        with pytest.raises(Exception):
            await node.write_value(ua.DataValue(ua.Variant(10.0, ua.VariantType.Double)))
        tele = await c.nodes.objects.get_child([f"{idx}:Argonauts", f"{idx}:site3", f"{idx}:chiller_twin_3",
                                                f"{idx}:Telemetry", f"{idx}:Simulated"])
        assert await tele.read_value() is True


async def _with_server(url, secure, certs_dir, client_args=None):
    stop, ready = asyncio.Event(), asyncio.Event()
    task = asyncio.create_task(run_server(CFG, url, secure, certs_dir, stop, 0.2, ready))
    await asyncio.wait_for(ready.wait(), 10)
    try:
        await _client_roundtrip(url, client_args)
    finally:
        stop.set()
        await task


def test_opcua_read_only_insecure():
    asyncio.run(_with_server("opc.tcp://127.0.0.1:48401/argonauts", False, "certs"))


def test_opcua_secure(tmp_path):
    d = certs.generate(str(tmp_path))
    args = (f"Basic256Sha256,SignAndEncrypt,{d/'client_cert.der'},{d/'client_key.pem'},{d/'server_cert.der'}")
    asyncio.run(_with_server("opc.tcp://127.0.0.1:48402/argonauts", True, str(d), args))


# ---------------------------------------------------------------- dashboard (API HTTP lecture seule)
def _http(port, path, method="GET"):
    import urllib.error
    import urllib.request
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b""


def test_dashboard_api_and_static():
    import threading
    from argonauts_aas.dashboard_server import make_server

    httpd = make_server(CFG, "127.0.0.1", 0)
    port = httpd.server_address[1]
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    try:
        st, body = _http(port, "/api/site")
        site = json.loads(body)
        assert st == 200 and len(site["machines"]) == len(CFG["machines"])
        assert all(l["ok"] for l in site["links"])

        st, body = _http(port, "/api/telemetry")
        tele = json.loads(body)
        assert st == 200 and set(tele["machines"]) == {m["id"] for m in CFG["machines"]}
        assert tele["machines"]["chiller_twin_3"]["Simulated"] is True
        assert tele["machines"]["heater_1"]["Simulated"] is False

        st, body = _http(port, "/")
        assert st == 200 and b"ARGONAUTS" in body
        assert _http(port, "/store.js")[0] == 200
        assert _http(port, "/api/inconnu")[0] == 404
        assert _http(port, "/api/site", "POST")[0] == 405          # lecture seule
        assert _http(port, "/../contract/site.json")[0] == 404     # pas de sortie du dossier dashboard/
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_dashboard_site_flags_rejected_link():
    from argonauts_aas.dashboard_server import site_payload

    bad = validator.merge(CFG, load("add_machine_invalid.json"))
    links = {l["id"]: l for l in site_payload(bad)["links"]}
    assert links["tank1_to_chiller75"]["ok"] is False
    assert "75.0" in links["tank1_to_chiller75"]["errors"][0]
    assert links["pipe_12"]["ok"] is True


# ---------------------------------------------------------------- API FastAPI (edition)
def _client(tmp_path, opcua=False, port=48410):
    import shutil
    from fastapi.testclient import TestClient
    from argonauts_aas.api import create_app
    shutil.copy(ROOT / "contract/legacy/site.v1.json", tmp_path / "site.json")
    app = create_app(tmp_path / "site.json", tmp_path / "aas.json", f"opc.tcp://127.0.0.1:{port}/argonauts", opcua=opcua)
    return TestClient(app)


def test_api_crud_validates_and_persists(tmp_path):
    with _client(tmp_path) as c:
        assert c.get("/api/site").json()["rev"] == 1
        r = c.post("/api/machines", json={"id": "pump_extra_2", "site": "site2", "type": "pump"})
        assert r.status_code == 201 and r.json()["params"]["flow_max_L_per_min"]["unit"] == "L/min"
        saved = json.loads((tmp_path / "site.json").read_text())
        assert any(m["id"] == "pump_extra_2" for m in saved["machines"])
        assert (tmp_path / "aas.json").exists() and c.get("/api/site").json()["rev"] == 2
        # doublon et valeur hors plage : rejetes, rien d'ecrit
        assert c.post("/api/machines", json={"id": "pump_extra_2", "site": "site2", "type": "pump"}).status_code == 422
        bad = c.patch("/api/machines/tank_hot_1", json={"params": {"SOC_max": 1.7}})
        assert bad.status_code == 422 and "hors plage" in bad.json()["detail"]["errors"][0]
        assert c.get("/api/site").json()["rev"] == 2
        # le lien chaleur 55 -> chiller 75 est refuse avec la raison (demo 5)
        c.post("/api/machines", json={"id": "chiller_75", "site": "site2", "type": "chiller_peltier", "params": {"T_in_min_C": 75, "T_out_C": 10}})
        r = c.post("/api/links", json={"id": "bad", "from": "tank_hot_1", "to": "chiller_75", "carrier": "heat", "kind": "pipe", "loss_tolerance_pct": 5})
        assert r.status_code == 422 and "75" in r.json()["detail"]["errors"][0]


def test_api_delete_cascade_and_layout(tmp_path):
    with _client(tmp_path) as c:
        r = c.delete("/api/machines/tank_hot_1").json()
        assert "h1_to_tank1" in r["links_deleted"]
        assert c.delete("/api/sites/site2").status_code == 409            # contient des machines
        assert c.delete("/api/sites/site2?cascade=true").status_code == 200
        ids = {m["id"] for m in c.get("/api/site").json()["machines"]}
        assert "chiller_2" not in ids and "heater_1" in ids
        assert c.put("/api/layout", json={"machines": {"heater_1": {"x": 5, "y": 6, "evil": 1}}}).json()["machines"]["heater_1"] == {"x": 5.0, "y": 6.0}
        assert c.get("/api/layout").json()["machines"]["heater_1"]["x"] == 5.0


def test_api_refuses_cross_origin_write(tmp_path):
    with _client(tmp_path) as c:
        r = c.post("/api/sites", json={"id": "x"}, headers={"Origin": "http://evil.example"})
        assert r.status_code == 403 and c.get("/api/site").json()["rev"] == 1


def test_api_telemetry_via_opcua_and_hot_reload(tmp_path):
    import time
    with _client(tmp_path, opcua=True, port=48410) as c:
        def tele(want):
            for _ in range(60):
                t = c.get("/api/telemetry").json()
                if want in t["machines"]:
                    return t
                time.sleep(0.25)
            raise AssertionError(f"{want} absent de la telemetrie OPC UA")
        t = tele("chiller_2")
        assert t["transport"] == "opcua" and t["machines"]["chiller_twin_3"]["Simulated"] is True
        c.post("/api/machines", json={"id": "pump_extra_2", "site": "site2", "type": "pump"})
        assert "T_C" in tele("pump_extra_2")["machines"]["pump_extra_2"]   # nouvel espace d'adresses apres relance
