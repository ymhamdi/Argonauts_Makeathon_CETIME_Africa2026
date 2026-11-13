"""End-to-end over a real nats-server (opt-in), Hedera + Neo4j mocked.

    sh infra/gen-certs.sh && python infra/gen_auth.py
    ARGO_NATS_SERVER=/path/to/nats-server pytest gateway/tests/test_live_e2e.py

fake_device (MQTT/TLS, real esp32-01 key, --attack replay) -> NATS -> Gateway.run()
(5 s periods) -> record + proof.status + security.reject seen by the read-only
dashboard user.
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

from argogw.config import Settings
from argogw.service import Gateway
from argosec.envfile import load_env
from gwfakes import FakeAnchor, FakeGraph

NATS_BIN = os.environ.get("ARGO_NATS_SERVER")
ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(
    not NATS_BIN or not (ROOT / "security/keys/esp32-01.key").exists(),
    reason="ARGO_NATS_SERVER not set or dev device keys missing")
sys.path.insert(0, str(ROOT / "security" / "tools"))


@pytest.fixture
def server(tmp_path):
    p = subprocess.Popen([NATS_BIN, "-c", "nats.conf", "-sd", str(tmp_path / "js")],
                         cwd=ROOT / "infra" / "nats", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    t0 = time.time()
    while time.time() - t0 < 10:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", 8883)) == 0:
                break
        time.sleep(0.1)
    yield
    p.terminate()
    p.wait(10)


def test_device_to_gateway_to_dashboard(server, tmp_path):
    import nats
    import fake_device

    env = load_env()
    s = Settings.from_env(env={**env, "GATEWAY_PERIOD_S": "5", "GATEWAY_CLOSE_GRACE_S": "1",
                               "GATEWAY_DB": str(tmp_path / "gw.db")})
    anchor = FakeAnchor()
    gw = Gateway(s, anchor, FakeGraph())

    async def run():
        stop = asyncio.Event()
        gw_task = asyncio.create_task(gw.run(stop))
        ctx = ssl.create_default_context(cafile=str(ROOT / env["NATS_CA"]))
        dash = await nats.connect("tls://localhost:4222", tls=ctx, user="dashboard",
                                  password=env["NATS_PASS_DASHBOARD"])
        seen = []

        async def cb(m):
            seen.append((m.subject, json.loads(m.data)))
        await dash.subscribe("argonauts.site1.>", cb=cb)
        await asyncio.sleep(1)
        rc = await asyncio.to_thread(fake_device.main, ["--kid", "esp32-01", "--machines", "heater_1",
                                                        "--interval", "1", "--count", "4", "--attack", "replay"])
        assert rc == 0
        for _ in range(150):  # wait for the period to close and be anchored
            if any(s == "argonauts.site1.proof.status" and d["state"] == "anchored" for s, d in seen):
                break
            await asyncio.sleep(0.1)
        stop.set()
        await gw_task
        await dash.close()
        return seen

    seen = asyncio.run(run())
    subs = {s for s, _ in seen}
    assert "argonauts.site1.heater_1.telemetry" in subs                     # dashboard reads raw
    assert "argonauts.site1.heater_1.record" in subs
    assert any(d.get("online") for s, d in seen if s == "argonauts.site1.heater_1.status")
    assert any(d["reason"] == "replay" for s, d in seen if s == "argonauts.site1.security.reject")
    anchored = [d for s, d in seen if s == "argonauts.site1.proof.status" and d["state"] == "anchored"]
    assert anchored and anchored[0]["hedera"]["topic"] == "0.0.4242"
    batch_roots = [json.loads(m)["root"] for m in anchor.messages if json.loads(m)["type"] == "batch"]
    assert all(d["root"] in batch_roots for d in anchored)
