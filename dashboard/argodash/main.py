"""python dashboard/serve.py [--host 127.0.0.1] [--port 8080]

Starts the ARGONAUTS dashboard backend: NATS (read-only `dashboard` user) -> state ->
WebSocket -> browser. docs/run.md section 2; screens: dashboard/README.md.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import time
from pathlib import Path

from argosec.envfile import load_env
from argosec.siteconfig import load_site

from . import sources as S
from .server import Hub, contract_view
from .state import DashState

ROOT = Path(__file__).resolve().parents[2]
WEB = Path(__file__).resolve().parents[1] / "web"
DEMO = ROOT / "gateway" / "data" / "demo"
log = logging.getLogger("argodash")


def _repo(p: str) -> Path:
    q = Path(p)
    return q if q.is_absolute() else ROOT / q


async def amain(a) -> None:
    env = load_env(a.env_file)
    dep = load_site(_repo(env.get("SITE_JSON", "contract/site.example.json")))
    state = DashState(dep)
    db = S.SqliteSource(_repo(env.get("GATEWAY_DB", "gateway/data/argonauts.db")))
    try:
        n = db.load_history(state, a.history)
        state.feed["db_at"] = int(time.time() * 1000) if n else None
        log.info("history from the gateway SQLite: %d verified readings (last %d s)", n, a.history)
    except Exception as e:  # noqa: BLE001 - locked / missing DB: live only
        log.warning("SQLite history: %s", e)
    aas_path = ROOT / "gateway" / "data" / "aas" / "aas.json"
    hub = Hub(state, WEB, contract_view(dep, env), lambda: S.load_aas(aas_path),
              loopback_only=a.host in ("127.0.0.1", "localhost", "::1"))
    server = await asyncio.start_server(hub.handle, a.host, a.port)
    log.info("dashboard on http://%s:%d", "localhost" if a.host in ("127.0.0.1", "0.0.0.0") else a.host, a.port)

    ca = _repo(env.get("NATS_CA", "infra/nats/certs/ca.pem"))
    password = env.get("NATS_PASS_DASHBOARD", "")
    tasks = [asyncio.create_task(hub.pusher()), asyncio.create_task(files_loop(state, hub)),
             asyncio.create_task(fallback_loop(state, db, hub)),
             asyncio.create_task(verify_loop(state, S.Verifier(ROOT, env), hub, a.verify_every))]
    if password:
        tasks.append(asyncio.create_task(S.run_nats(state, env.get("NATS_URL", "tls://localhost:4222"), ca,
                                                    password, hub.changed)))
    else:
        state.feed["nats_error"] = "NATS_PASS_DASHBOARD absent de infra/.env"
        log.warning("no NATS_PASS_DASHBOARD in infra/.env: SQLite only")
    async with server:
        await asyncio.gather(server.serve_forever(), *tasks)


async def files_loop(state: DashState, hub: Hub) -> None:
    while True:
        try:
            kind = (DEMO / "planner.kind").read_text(encoding="utf-8").strip() if (DEMO / "planner.kind").exists() else None
            state.planner_log(kind, S.read_planner_log(DEMO / "planner.log"))
            state.keeper_rejects(S.read_keeper_rejects(DEMO / "keeper.log"))
            state.demo_events_update(S.read_events(DEMO / "events.jsonl"))
            state.sim24 = S.read_sim24(ROOT / S.SIM24)
            hub.changed()
        except Exception as e:  # noqa: BLE001
            log.warning("local files: %s", e)
        await asyncio.sleep(3)


async def fallback_loop(state: DashState, db: S.SqliteSource, hub: Hub) -> None:
    while True:
        last = state.feed.get("last_msg")
        silent = last is None or time.time() * 1000 - last > S.SILENT_S * 1000
        mode = "nats" if not silent else ("sqlite" if db.available() and state.latest else "attente")
        if mode == "sqlite":
            try:
                await asyncio.to_thread(db.poll_new, state)
                state.feed["db_at"] = int(time.time() * 1000)
            except Exception as e:  # noqa: BLE001
                log.warning("SQLite: %s", e)
        elif mode == "nats":
            db.last_id = max(db.last_id, 0)
        if mode != state.feed["mode"]:
            state.feed["mode"] = mode
            state._touch()
        hub.changed()
        await asyncio.sleep(5)


async def verify_loop(state: DashState, v: S.Verifier, hub: Hub, every: float) -> None:
    last_seen = None
    while True:
        anchored = tuple(sorted((b["batch"], b.get("state")) for b in state.batches.values()
                                if b.get("state") == "anchored"))
        sett = tuple(sorted((s["id"], s.get("state")) for s in state.settlements.values()))
        key = (anchored, sett)
        if anchored and key != last_seen:
            last_seen = key
            starts = [b["period_start"] for b in state.batches.values() if b.get("period_start")]
            window = max(1800, time.time() - min(starts) + 120) if starts else 1800
            await asyncio.to_thread(v.run, state, window)
            hub.changed()
        await asyncio.sleep(every)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1", help="0.0.0.0 to open it from another device on the LAN")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--env-file", default=None, help="default infra/.env")
    ap.add_argument("--history", type=int, default=900, help="seconds of history loaded from SQLite at start")
    ap.add_argument("--verify-every", type=float, default=20.0, help="seconds between verifier runs")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        asyncio.run(amain(a))
    except KeyboardInterrupt:
        pass
    return 0
