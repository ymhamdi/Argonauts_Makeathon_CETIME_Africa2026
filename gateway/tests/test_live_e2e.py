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
    assert "argonauts.site1.heater_1.verified" in subs                      # dashboard reads verified
    assert "argonauts.site1.heater_1.telemetry" not in subs                 # ... never raw packets
    seqs = [d["seq"] for s, d in seen if s == "argonauts.site1.heater_1.verified"]
    assert len(seqs) == len(set(seqs)) == 4                                 # the replays are not there
    assert "argonauts.site1.heater_1.record" in subs
    assert any(d.get("online") for s, d in seen if s == "argonauts.site1.heater_1.status")
    assert any(d["reason"] == "replay" for s, d in seen if s == "argonauts.site1.security.reject")
    anchored = [d for s, d in seen if s == "argonauts.site1.proof.status" and d["state"] == "anchored"]
    assert anchored and anchored[0]["hedera"]["topic"] == "0.0.4242"
    batch_roots = [json.loads(m)["root"] for m in anchor.messages if json.loads(m)["type"] == "batch"]
    assert all(d["root"] in batch_roots for d in anchored)


def _gateway(tmp_path, period="6"):
    env = load_env()
    s = Settings.from_env(env={**env, "GATEWAY_PERIOD_S": period, "GATEWAY_CLOSE_GRACE_S": "1",
                               "GATEWAY_DB": str(tmp_path / "gw.db")})
    return env, Gateway(s, FakeAnchor(), FakeGraph())


def test_three_simulated_nodes_end_to_end(server, tmp_path, monkeypatch):
    """sim_nodes (3 boards, own MQTT logins) -> gateway: real records for site1/site2 only,
    pipe_12 settled + anchored, pipe_13 only as settlement_sim on site3."""
    import nats
    import sim_nodes

    monkeypatch.setenv("ARGONAUTS_DEV", "1")
    env, gw = _gateway(tmp_path)

    async def run():
        stop = asyncio.Event()
        gw_task = asyncio.create_task(gw.run(stop))
        ctx = ssl.create_default_context(cafile=str(ROOT / env["NATS_CA"]))
        dash = await nats.connect("tls://localhost:4222", tls=ctx, user="dashboard",
                                  password=env["NATS_PASS_DASHBOARD"])
        seen = []

        async def cb(m):
            seen.append((m.subject, json.loads(m.data)))
        await dash.subscribe("argonauts.>", cb=cb)
        await asyncio.sleep(1)
        args = sim_nodes.parser(env).parse_args(["--interval", "1", "--count", "16", "--seed", "7"])
        await asyncio.to_thread(sim_nodes.Simulator(args, env).run)
        for _ in range(150):
            if any(s == "argonauts.site1.proof.status" and d.get("kind") == "settlement"
                   and d["state"] == "anchored" for s, d in seen):
                break
            await asyncio.sleep(0.1)
        stop.set()
        await gw_task
        await dash.close()
        return seen

    seen = asyncio.run(run())
    subs = {s for s, _ in seen}
    assert {"argonauts.site1.meter_out_1.record", "argonauts.site2.meter_in_2.record"} <= subs
    assert not any(s.startswith("argonauts.site3.") and s.endswith(".record") for s in subs)
    real = [d["settlement"] for s, d in seen if s == "argonauts.site1.settlement"]
    sim = [d["settlement"] for s, d in seen if s == "argonauts.site3.settlement_sim"]
    assert real and all(r["pipe"] == "pipe_12" and r["type"] == "settlement" for r in real)
    assert any(r["status"] == "ok" for r in real)
    assert sim and all(r["pipe"] == "pipe_13" and r["type"] == "settlement_sim" for r in sim)
    assert not any(d.get("reason") for s, d in seen if s.endswith("security.reject"))


def test_overclaim_demo_script(server, tmp_path, monkeypatch, capsys):
    """security/tools/demo_overclaim.py against a live gateway: ok, then MISMATCH."""
    import demo_overclaim

    monkeypatch.setenv("ARGONAUTS_DEV", "1")
    env, gw = _gateway(tmp_path)

    async def run():
        stop = asyncio.Event()
        gw_task = asyncio.create_task(gw.run(stop))
        await asyncio.sleep(1)
        rc = await asyncio.to_thread(demo_overclaim.main, ["--interval", "1", "--overclaim", "30",
                                                           "--timeout", "90", "--seed", "11"])
        stop.set()
        await gw_task
        return rc

    rc = asyncio.run(run())
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "-> OK" in out and "-> MISMATCH" in out and "ALERT       CRITICAL pipe_12" in out
    assert "DEMO PASSED" in out
    assert gw.store.db.execute("SELECT COUNT(*) FROM settlements WHERE pipe='pipe_12' AND status='mismatch' "
                               "AND state='flagged'").fetchone()[0] >= 1


def test_verified_feed_live_attacks_and_latency(server, tmp_path):
    """Real NATS + gateway: a board sends genuine packets plus every attack fake_device
    knows. *.verified carries exactly the genuine ones (each re-verifies against
    devices.json), and the republish adds little latency (raw seen by devwatch ->
    verified seen by the dashboard, same clock)."""
    import statistics

    import nats
    import fake_device
    from argosec.envelope import verify_envelope
    from argosec.keys import Keyring

    env, gw = _gateway(tmp_path, period="60")
    ring = Keyring.from_devices_json(ROOT / env.get("DEVICES_JSON", "security/devices.json"))

    async def run():
        stop = asyncio.Event()
        gw_task = asyncio.create_task(gw.run(stop))
        ctx = ssl.create_default_context(cafile=str(ROOT / env["NATS_CA"]))
        raw, ver, rej = {}, [], []
        dev = await nats.connect("tls://localhost:4222", tls=ctx, user="devwatch", password=env["NATS_PASS_DEVWATCH"])
        dash = await nats.connect("tls://localhost:4222", tls=ctx, user="dashboard",
                                  password=env["NATS_PASS_DASHBOARD"])

        async def on_raw(m):
            try:
                b = json.loads(json.loads(m.data)["body"])
                raw.setdefault((b["device"], b["seq"]), time.perf_counter())
            except (ValueError, KeyError, TypeError):
                pass

        async def on_dash(m):
            if m.subject.endswith(".verified"):
                ver.append((time.perf_counter(), m.subject, json.loads(m.data)))
            elif m.subject.endswith("security.reject"):
                rej.append(json.loads(m.data)["reason"])
        for site in ("site1", "site2"):
            await dev.subscribe(f"argonauts.{site}.*.telemetry", cb=on_raw)
        await dash.subscribe("argonauts.>", cb=on_dash)
        await asyncio.sleep(1)
        for attack in ("badsig", "replay", "wrongkey", "lie-source", "foreign", None):
            argv = ["--kid", "esp32-01", "--interval", "0.2", "--count", "5"] + (
                ["--machines", "heater_1", "--attack", attack] if attack else [])   # one machine: replay = same subject
            assert await asyncio.to_thread(fake_device.main, argv) == 0
        await asyncio.sleep(2)
        stop.set()
        await gw_task
        await dev.close()
        await dash.close()
        return raw, ver, rej

    raw, ver, rej = asyncio.run(run())
    stored = gw.store.db.execute("SELECT kid, seq FROM readings").fetchall()
    assert ver and len(ver) == len(stored)                                   # exactly what the gateway accepted
    assert {(d["kid"], d["seq"]) for _, _, d in ver} == {(k, s) for k, s in stored}
    for _, subj, d in ver:
        v = verify_envelope(json.dumps({k: d[k] for k in ("v", "kid", "body", "sig")}).encode(), ring)
        assert v.kid == "esp32-01" and subj == f"argonauts.site1.{v.machine}.verified" and d["source"] == "measured"
    assert len({(d["kid"], d["seq"]) for _, _, d in ver}) == len(ver)        # no replay twice
    assert {"bad_sig", "replay", "source_mismatch"} <= set(rej), rej
    lat = sorted((t - raw[(d["kid"], d["seq"])]) * 1000 for t, _, d in ver if (d["kid"], d["seq"]) in raw)
    assert len(lat) >= len(ver) * 0.9
    p95 = lat[int(len(lat) * 0.95) - 1]
    print(f"\nverified republish latency (raw -> verified, {len(lat)} packets): median "
          f"{statistics.median(lat):.1f} ms, p95 {p95:.1f} ms, max {lat[-1]:.1f} ms")
    assert p95 < 250
