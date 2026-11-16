"""Live test of infra/nats against a real nats-server (opt-in).

    sh infra/gen-certs.sh && python infra/gen_auth.py
    ARGO_NATS_SERVER=/path/to/nats-server pytest infra/tests/test_nats_integration.py

Checks TLS, MQTT->NATS subject mapping and the least-privilege permissions.
"""
import asyncio
import json
import os
import socket
import ssl
import subprocess
import sys
import time
from pathlib import Path

import pytest

NATS_BIN = os.environ.get("ARGO_NATS_SERVER")
pytestmark = pytest.mark.skipif(not NATS_BIN, reason="ARGO_NATS_SERVER not set")

ROOT = Path(__file__).resolve().parents[2]
NATS_DIR = ROOT / "infra" / "nats"
sys.path.insert(0, str(ROOT / "security"))
from argosec.envfile import load_env  # noqa: E402

nats = pytest.importorskip("nats")
mqtt = pytest.importorskip("paho.mqtt.client")


def _wait_port(port, timeout=10):
    t0 = time.time()
    while time.time() - t0 < timeout:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.1)
    raise RuntimeError(f"port {port} not open")


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    store = tmp_path_factory.mktemp("js")
    p = subprocess.Popen([NATS_BIN, "-c", "nats.conf", "-sd", str(store)], cwd=NATS_DIR,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        _wait_port(4222)
        _wait_port(8883)
        yield
    finally:
        p.terminate()
        p.wait(10)


@pytest.fixture(scope="module")
def env():
    return load_env()


def tls_ctx(env):
    ctx = ssl.create_default_context(cafile=str(ROOT / env["NATS_CA"]))
    return ctx


async def nconnect(env, user, errors=None):
    async def err_cb(e):
        if errors is not None:
            errors.append(e)
    return await nats.connect(servers=["tls://localhost:4222"], tls=tls_ctx(env), user=user,
                              password=env[f"NATS_PASS_{user.upper().replace('-', '_')}"],
                              error_cb=err_cb, allow_reconnect=False, connect_timeout=5)


def mqtt_client(env, kid, password=None):
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"{kid}-it-{time.time_ns()}",
                    protocol=mqtt.MQTTv311)
    c.username_pw_set(kid, password or env[f"NATS_PASS_{kid.upper().replace('-', '_')}"])
    c.tls_set(ca_certs=str(ROOT / env["NATS_CA"]))
    result = {}
    c.on_connect = lambda cl, ud, flags, rc, props=None: result.setdefault("rc", rc)
    c.connect("localhost", 8883, keepalive=10)
    c.loop_start()
    for _ in range(50):
        if "rc" in result:
            break
        time.sleep(0.1)
    return c, result.get("rc")


async def collect(nc, subject, seconds=1.5):
    got = []

    async def cb(m):
        got.append(m)
    sub = await nc.subscribe(subject, cb=cb)
    await nc.flush()
    return got, sub


def test_device_publishes_own_machine_only(server, env):
    async def run():
        gw = await nconnect(env, "gateway")
        got, _ = await collect(gw, "argonauts.site1.*.telemetry")
        c, rc = mqtt_client(env, "esp32-01")
        assert rc == 0
        c.publish("argonauts/site1/heater_1/telemetry", b"own", qos=1).wait_for_publish(5)
        c.publish("argonauts/site1/chiller_1/telemetry", b"foreign", qos=0)  # not esp32-01's
        await asyncio.sleep(1.5)
        c.loop_stop(); c.disconnect()
        await gw.close()
        return got
    got = asyncio.run(run())
    assert [(m.subject, m.data) for m in got] == [("argonauts.site1.heater_1.telemetry", b"own")]


def test_device_cannot_use_nats_port(server, env):
    async def run():
        with pytest.raises(Exception):
            await nconnect(env, "esp32-01")
    asyncio.run(run())


def test_wrong_mqtt_password_refused(server, env):
    c, rc = mqtt_client(env, "esp32-01", password="wrong-password")
    c.loop_stop()
    assert rc != 0


def test_dashboard_is_read_only(server, env):
    async def run():
        errors = []
        ctl = await nconnect(env, "planner")             # may read setpoints
        got, _ = await collect(ctl, "argonauts.site1.*.setpoint")
        dash = await nconnect(env, "dashboard", errors)
        await dash.publish("argonauts.site1.heater_1.setpoint", b"evil")
        await dash.flush()
        await asyncio.sleep(1)
        await dash.close(); await ctl.close()
        return got, errors
    got, errors = asyncio.run(run())
    assert got == []
    assert any("permissions violation" in str(e).lower() for e in errors)


def test_controller_setpoint_reaches_device(server, env):
    received = []
    c, rc = mqtt_client(env, "esp32-01")
    assert rc == 0
    c.on_message = lambda cl, ud, msg: received.append((msg.topic, msg.payload))
    c.subscribe("argonauts/site1/heater_1/setpoint", qos=1)
    time.sleep(0.5)

    async def run():
        ctl = await nconnect(env, "controller")
        await ctl.publish("argonauts.site1.heater_1.setpoint", b'{"T_set":50}')
        await ctl.flush()
        await ctl.close()
    asyncio.run(run())
    time.sleep(1)
    c.loop_stop(); c.disconnect()
    assert received == [("argonauts/site1/heater_1/setpoint", b'{"T_set":50}')]


def test_twin_device_cannot_publish_for_real_sites(server, env):
    async def run():
        gw = await nconnect(env, "gateway")
        got = []
        for s in ("site1", "site2", "site3"):  # the gateway may only subscribe per site
            g, _ = await collect(gw, f"argonauts.{s}.*.telemetry")
            got.append(g)
        c, rc = mqtt_client(env, "esp32-03")
        assert rc == 0
        c.publish("argonauts/site3/twin_heater_1/telemetry", b"twin", qos=1).wait_for_publish(5)
        c.publish("argonauts/site1/heater_1/telemetry", b"fake-real", qos=0)    # real site: denied
        c.publish("argonauts/site2/meter_in_2/telemetry", b"fake-meter", qos=0)  # real meter: denied
        await asyncio.sleep(1.5)
        c.loop_stop(); c.disconnect()
        await gw.close()
        return [m for g in got for m in g]
    got = asyncio.run(run())
    assert [(m.subject, m.data) for m in got] == [("argonauts.site3.twin_heater_1.telemetry", b"twin")]


def test_planner_may_only_request_and_the_keeper_feeds_the_board(server, env):
    """planner -> setpoint_request -> keeper (controller user) -> setpoint -> esp32-01 (MQTT);
    the planner cannot publish a setpoint itself, the reply says accepted / why not."""
    sys.path.insert(0, str(ROOT / "gateway"))
    from argogw.keeper import SetpointKeeper, run as keeper_run
    from argosec.siteconfig import load_site
    received = []
    c, rc = mqtt_client(env, "esp32-01")
    assert rc == 0
    c.on_message = lambda cl, ud, msg: received.append((msg.topic, msg.payload))
    c.subscribe("argonauts/site1/heater_1/setpoint", qos=0)
    time.sleep(0.5)

    async def run():
        dep = load_site(ROOT / "contract" / "site.example.json")
        stop = asyncio.Event()
        task = asyncio.create_task(keeper_run(SetpointKeeper(dep), env, ["site1", "site2", "site3"], stop))
        await asyncio.sleep(1.0)
        errors = []
        pl = await nconnect(env, "planner", errors)
        await pl.publish("argonauts.site1.heater_1.setpoint", b'{"value":1.0}')     # denied
        ok = await pl.request("argonauts.site1.heater_1.setpoint_request", b'{"value":0.7,"plan_id":"it"}', timeout=3)
        bad = await pl.request("argonauts.site1.heater_1.setpoint_request", b'{"value":7}', timeout=3)
        await pl.flush()
        await asyncio.sleep(1.0)
        await pl.close()
        stop.set()
        await task
        return json.loads(ok.data), json.loads(bad.data), errors
    ok, bad, errors = asyncio.run(run())
    c.loop_stop(); c.disconnect()
    assert ok["ok"] is True and ok["value"] == 0.7
    assert bad == {"ok": False, "reason": "out_of_range", "detail": "value 7 outside 0..1"}
    assert any("permissions violation" in str(e).lower() for e in errors)
    msgs = [json.loads(p) for _, p in received]
    assert msgs and all(m["value"] == 0.7 and m["plan_id"] == "it" for m in msgs)   # never the planner's 1.0


def test_verified_feed_permissions(server, env):
    """Raw *.telemetry: gateway and devwatch only. aas and dashboard read *.verified, which
    only the gateway may publish; nobody else (aas, dashboard, planner, a board) can."""
    VERIFIED = "argonauts.site1.heater_1.verified"

    async def run():
        aas_err, dash_err, pl_err = [], [], []
        dev = await nconnect(env, "devwatch")
        dev_raw, _ = await collect(dev, "argonauts.site1.*.telemetry")
        aas = await nconnect(env, "aas", aas_err)
        aas_raw, _ = await collect(aas, "argonauts.site1.*.telemetry")       # denied
        aas_ver, _ = await collect(aas, "argonauts.site1.*.verified")
        dash = await nconnect(env, "dashboard", dash_err)
        dash_all, _ = await collect(dash, "argonauts.>")                     # raw telemetry filtered out
        pl = await nconnect(env, "planner", pl_err)
        pl_ver, _ = await collect(pl, "argonauts.site1.*.verified")
        gw = await nconnect(env, "gateway")
        await asyncio.sleep(0.3)
        c, rc = mqtt_client(env, "esp32-01")
        assert rc == 0
        c.publish("argonauts/site1/heater_1/telemetry", b"raw", qos=1).wait_for_publish(5)
        c.publish("argonauts/site1/heater_1/verified", b"board-forged", qos=0)   # not in its pub list
        await gw.publish(VERIFIED, b"from-gateway")
        for nc in (aas, dash, pl):
            await nc.publish(VERIFIED, b"forged")
            await nc.flush(timeout=5)
        await gw.flush()
        await asyncio.sleep(1.5)
        c.loop_stop(); c.disconnect()
        for nc in (dev, aas, dash, pl, gw):
            try:     # nats-py can take its 30 s timeout to close a client that hit a permissions violation
                await asyncio.wait_for(nc.close(), 3)
            except asyncio.TimeoutError:
                pass
        return dev_raw, aas_raw, aas_ver, dash_all, pl_ver, aas_err, dash_err, pl_err
    dev_raw, aas_raw, aas_ver, dash_all, pl_ver, aas_err, dash_err, pl_err = asyncio.run(run())
    assert [m.data for m in dev_raw] == [b"raw"]                              # bring-up tools still see it
    assert aas_raw == [] and any('subscription to "argonauts.site1.*.telemetry"' in str(e) for e in aas_err)
    assert not [m for m in dash_all if m.subject.endswith(".telemetry")]      # dashboard: argonauts.> minus raw
    for got in (aas_ver, pl_ver, [m for m in dash_all if m.subject == VERIFIED]):
        assert [m.data for m in got] == [b"from-gateway"]                      # only the gateway's
    for errs in (aas_err, dash_err, pl_err):
        assert any("permissions violation" in str(e).lower() for e in errs)
