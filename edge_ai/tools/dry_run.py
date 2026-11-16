"""Dry run of the Makeathon data path, no network: fake publisher -> rig_logger -> replay.

    python tools/dry_run.py [--hours 6] [--out results/C3_dry_run]

* Fake publisher: the simulation twin (edge_ai.sim.Twin, 3 layers, contract v3 names)
  wrapped in the gateway's envelope format (docs/aas-feed.md): every 5 s window per
  machine on ``*.verified`` (with the ``verified`` block) AND on raw ``*.telemetry``, plus a
  heartbeat, an unknown machine (``ina226_1``), an unknown variable (``pump_1.vib_rms``), a
  ``record`` message and a binary payload, to check that nothing is dropped.
  A trust-layer outage is injected: no ``*.verified`` for 30 min, raw only.
* Logger: the REAL ``tools/rig_logger.run()``, with an in-process bus (NATS wildcard
  semantics) in place of nats.connect. There is no nats-server binary on this machine;
  the TLS/auth path is checked live on the rig network.
* Replay: ``edge_ai.replay`` through ThreeStageState; plot with the twin's truth overlaid.

The twin is NOT rig_model.py (Mayssam's stack simulator): this checks the data path,
not the plant model.
"""

from __future__ import annotations

import argparse
import asyncio
import fnmatch
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import rig_logger  # noqa: E402
from edge_ai.config import DEFAULT_SITE  # noqa: E402
from edge_ai.replay import load_windows, plot_replay, replay, summary  # noqa: E402
from edge_ai.riglog import load_contract_table  # noqa: E402
from edge_ai.sim import RuleController, Twin, TwinConfig  # noqa: E402

T0_UNIX = 1794800000.0  # fixed epoch for the fake session (16 Nov 2026)
START_H = 10.0  # simulated time of day the session starts
OUTAGE = ((START_H + 2) * 3600.0, (START_H + 2.5) * 3600.0)  # trust layer down: raw only


def _match(pattern: str, subject: str) -> bool:
    p, s = pattern.split("."), subject.split(".")
    for i, tok in enumerate(p):
        if tok == ">":
            return len(s) > i
        if i >= len(s) or (tok != "*" and tok != s[i]):
            return False
    return len(p) == len(s)


class FakeBus:
    def __init__(self):
        self.subs: list[tuple[str, object]] = []
        self.published = 0

    async def publish(self, subject: str, data: bytes) -> None:
        self.published += 1
        for pat, cb in list(self.subs):
            if _match(pat, subject):
                await cb(SimpleNamespace(subject=subject, data=data))


class FakeConn:
    def __init__(self, bus: FakeBus, user: str):
        self.bus, self.user = bus, user

    async def subscribe(self, subject, cb):
        self.bus.subs.append((subject, cb))

    async def drain(self):
        pass


def fake_messages(hours: float, seed: int = 7):
    """Yield (subject, payload bytes) for the whole session, plus the truth trajectory."""
    site = DEFAULT_SITE
    contract = load_contract_table()
    tw = Twin(site, TwinConfig(seed=seed), t0=START_H * 3600.0)  # starts 10:00: afternoon demand step included
    ctl = RuleController(seed=seed)
    seq: dict[str, int] = {}
    truth = {"t": [], "T": [], "d_cold": []}
    msgs = []
    for _ in range(int(hours * 3600 / 5.0)):
        tel = tw.step(ctl(site, tw.T, tw.t), 5.0)
        t_unix = T0_UNIX + tw.t
        ts = int(t_unix * 1000)
        truth["t"].append(t_unix)
        truth["T"].append(tw.T.copy())
        truth["d_cold"].append(tw.d_cold)
        tel = {m: dict(v) for m, v in tel.items()}
        tel[site.pump_1.machine_id]["vib_rms"] = 0.01  # ADXL345-like extra variable
        tel["ina226_1"] = {"P_bus": 12.3}  # machine not in the contract
        for machine, values in tel.items():
            c = contract.get(machine, {"site": "site1", "device": "esp32-01", "source": "measured"})
            s, kid = c["site"], c["device"]
            seq[machine] = seq.get(machine, 0) + 1
            body = json.dumps({"device": kid, "machine": machine, "seq": seq[machine], "ts": ts,
                               "source": c["source"], "values": values})
            raw = {"v": 1, "kid": kid, "body": body, "sig": "ZmFrZQ=="}
            msgs.append((f"argonauts.{s}.{machine}.telemetry", json.dumps(raw).encode()))
            if not (OUTAGE[0] <= tw.t < OUTAGE[1]) and machine in contract:
                ver = {**raw, "site": s, "machine": machine, "source": c["source"], "seq": seq[machine], "ts": ts,
                       "verified": {"at": ts + 16, "gateway_version": "fake", "contract_hash": "fake"}}
                msgs.append((f"argonauts.{s}.{machine}.verified", json.dumps(ver).encode()))
        if int(tw.t) % 60 == 0:
            msgs.append(("argonauts.site1.heater_1.heartbeat", json.dumps(
                {"v": 1, "kid": "esp32-01", "body": json.dumps({"device": "esp32-01", "machine": "heater_1",
                 "seq": 0, "ts": ts, "source": "measured", "values": {"mode": "remote"}}), "sig": "x"}).encode()))
    msgs.append(("argonauts.site1.heater_1.record", json.dumps({"period": 1, "kWh": 0.1}).encode()))
    msgs.append(("argonauts.site1.pump_1.telemetry", b"\xff\xfe not utf-8"))
    truth["T"] = np.array(truth["T"])
    th = tw.theta_true()
    truth.update(UA_hot=th.UA_hot, UA_cold=th.UA_cold)
    return msgs, truth


async def _dry(out: Path, hours: float, seed: int):
    bus = FakeBus()
    msgs, truth = fake_messages(hours, seed)

    async def fake_connect(url, user, password, ctx, tls_hostname, log, name):
        assert password, "password must come from the environment"
        conn = FakeConn(bus, user)
        if name == "raw":  # last connection: start the publisher once everyone subscribed
            async def pump():
                await asyncio.sleep(0.01)
                for sub, data in msgs:
                    await bus.publish(sub, data)
            asyncio.get_running_loop().create_task(pump())
        return conn

    args = rig_logger.parse_args(["--url", "nats://fake:4222", "--raw-user", "devwatch", "--out", str(out),
                                  "--duration", "2"])
    log = await rig_logger.run(args, connect=fake_connect)
    return log, bus, msgs, truth


def dry_run(out: str | Path, hours: float = 6.0, seed: int = 7) -> dict:
    out = Path(out)
    log, bus, msgs, truth = asyncio.run(_dry(out, hours, seed))
    rec = replay(load_windows(log.dir / "values.csv", "prefer_verified"), DEFAULT_SITE)
    s = summary(rec)
    a = rec.arrays()
    tt = np.asarray(truth["t"])
    Ttrue = np.array([np.interp(a["t"], tt, truth["T"][:, i]) for i in range(truth["T"].shape[1])]).T
    s["rmse_kf_vs_truth"] = [round(float(v), 4) for v in np.sqrt(np.mean((a["x"] - Ttrue) ** 2, 0))]
    s["published"], s["logged"] = len(msgs), log.stats.messages
    s["by_stream"] = log.stats.by_stream
    s["unknown_machines"] = sorted(log.stats.unknown_machines)
    s["unknown_variables"] = sorted(log.stats.unknown_variables)
    plot_replay(rec, log.dir / "replay.png", title="C3 dry run: fake publisher -> logger -> replay (twin truth dashed)",
                truth=truth)
    (log.dir / "replay_summary.json").write_text(json.dumps(s, indent=1))
    s["session_dir"] = str(log.dir)
    return s


if __name__ == "__main__":
    import os

    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=float, default=6.0)
    ap.add_argument("--out", default="results/C3_dry_run")
    a = ap.parse_args()
    os.environ.setdefault("NATS_PASS_PLANNER", "dry-run-not-a-secret")
    os.environ.setdefault("NATS_PASS_DEVWATCH", "dry-run-not-a-secret")
    print(json.dumps(dry_run(a.out, a.hours), indent=1))
