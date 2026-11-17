"""The edge-AI planner on the live stack ("live NATS stack" track).

    python -m edge_ai.planner                 # run: verified telemetry in, setpoint requests out
    python -m edge_ai.planner --dry-run       # decide and log, send nothing
    python -m edge_ai.planner --once          # one decision (after a short warm-up), then exit

NATS user ``planner`` over TLS (infra/nats/certs/ca.pem). Reads
``argonauts.<site>.*.verified`` (packets that passed every gateway check) and
``*.heartbeat`` (the STM32 mode), never raw telemetry. Every
``control.decision_period_s`` (300 s) it asks the setpoint keeper with
``argonauts.<site>.<machine>.setpoint_request`` = {"value", "ttl_s", "ts", "plan_id"} for
heater_1, pump_1, chiller_1 and pump_2 and checks each reply (docs/models.md section 1).
No decision (no state yet, solver failure) = nothing sent: the keeper keeps the last plan
for at most 15 min, then the STM32 falls back to its local schedule.
State checkpoint (JSON) every 15 min and on shutdown. Settings: infra/.env (NATS_URL,
NATS_CA, NATS_PASS_PLANNER: the password is never printed or logged).
Start the stack with ``python scripts/demo.py start --no-planner`` so the stand-in
planner does not compete with this one.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
import ssl
import sys
import time
from pathlib import Path
from typing import Any, Optional

from .planner_core import Planner
from .rig import EDGE_ROOT, REPO_ROOT, RigSpec

log = logging.getLogger("edge_ai.planner")
CHECKPOINT = EDGE_ROOT / "data" / "planner_checkpoint.json"


# ---------------------------------------------------------------------------- pure helpers (tested)
def parse_verified(data: bytes) -> Optional[tuple[str, str, int, dict[str, Any]]]:
    """(site, machine, ts_ms, values) from a ``*.verified`` message, or None."""
    try:
        d = json.loads(data)
        body = json.loads(d["body"])
        return str(d.get("site") or ""), str(body["machine"]), int(body["ts"]), dict(body["values"])
    except (ValueError, KeyError, TypeError):
        return None


def parse_heartbeat_mode(data: bytes) -> Optional[tuple[str, Optional[str]]]:
    """(machine, mode) from a signed heartbeat (values {"mode": ...}; the twin sends {})."""
    try:
        body = json.loads(json.loads(data)["body"])
        return str(body["machine"]), body.get("values", {}).get("mode")
    except (ValueError, KeyError, TypeError):
        return None


def request_body(value: float, ttl_s: float, ts_ms: int, plan_id: str) -> bytes:
    return json.dumps({"value": round(float(value), 4), "ttl_s": int(ttl_s), "ts": int(ts_ms),
                       "plan_id": plan_id[:64]}).encode()


class WindowBuffer:
    """Latest verified values per machine; ``flush()`` returns what arrived since the last
    flush as one window ``{machine: values}`` stamped with the newest packet time (s)."""

    def __init__(self) -> None:
        self.latest: dict[str, tuple[int, dict]] = {}
        self.fresh: set[str] = set()

    def add(self, machine: str, ts_ms: int, values: dict) -> None:
        prev = self.latest.get(machine)
        if prev is None or ts_ms > prev[0]:
            self.latest[machine] = (ts_ms, values)
            self.fresh.add(machine)

    def flush(self) -> Optional[tuple[dict, float]]:
        if not self.fresh:
            return None
        win = {m: self.latest[m][1] for m in self.fresh}
        t = max(self.latest[m][0] for m in self.fresh) / 1000.0
        self.fresh.clear()
        return win, t


# ---------------------------------------------------------------------------- service
class PlannerService:
    def __init__(self, planner: Planner, env: dict, dry_run: bool = False, once: bool = False,
                 checkpoint: Path = CHECKPOINT, warmup_s: float = 30.0, publish_alerts: bool = False):
        self.p, self.env, self.dry_run, self.once = planner, env, dry_run, once
        self.publish_alerts = publish_alerts
        self.ckpt, self.warmup_s = checkpoint, warmup_s
        self.buf = WindowBuffer()
        self.modes: dict[str, Optional[str]] = {}
        self.stop = asyncio.Event()
        self.sites = sorted({planner.spec.site_of[m] for m in planner.spec.actuators})

    async def _connect(self):
        import nats

        ca = self.env.get("NATS_CA", "infra/nats/certs/ca.pem")
        ca_path = Path(ca) if Path(ca).is_absolute() else REPO_ROOT / ca
        ctx = ssl.create_default_context(cafile=str(ca_path))
        url = self.env.get("NATS_URL", "tls://localhost:4222")
        nc = await nats.connect(url, tls=ctx, user="planner", password=self.env.get("NATS_PASS_PLANNER", ""),
                                name="edge-ai-planner", max_reconnect_attempts=-1, reconnect_time_wait=2)
        log.info("connected to %s as planner", url)
        return nc

    async def _decide_and_send(self, nc) -> None:
        now = time.time()
        d = self.p.decide(now)
        sp = self.p.spec
        if d is None:
            log.warning("no decision (no state yet or solver failure): nothing sent, the keeper keeps the last plan")
            return
        log.info("plan %s duties %s solve %.2f s slack %s rules %s modes %s", d.plan_id,
                 {m: round(v, 3) for m, v in d.duties.items()}, d.plan.solve_time_s, d.plan.slack_K, d.plan.rules,
                 self.modes)
        if self.dry_run:
            return
        for m, v in d.duties.items():
            subj = f"argonauts.{sp.site_of[m]}.{m}.setpoint_request"
            body = request_body(v, sp.setpoint_request_stale_s, int(now * 1000), d.plan_id)
            try:
                r = json.loads((await nc.request(subj, body, timeout=3)).data)
            except Exception as e:  # noqa: BLE001 - keeper down: logged, retried next period
                r = {"ok": False, "reason": f"no answer ({type(e).__name__})"}
            if r.get("ok"):
                log.info("  %-10s %.3f accepted (setpoint_id %s)", m, v, r.get("setpoint_id"))
            else:
                log.warning("  %-10s %.3f REJECTED %s %s", m, v, r.get("reason"), r.get("detail", ""))

    async def _alerts(self, nc) -> None:
        """Health alerts (edge_ai.health): always logged; published on argonauts.<site>.alert only with
        --publish-alerts, which needs a NATS permission the planner user does not have yet
        (infra/gen_auth.py: the planner may publish only setpoint_request)."""
        for a in self.p.pop_alerts():
            log.warning("ALERT %s", json.dumps(a))
            if self.publish_alerts and not self.dry_run:
                await nc.publish(f"argonauts.{a['site']}.alert", json.dumps(a).encode())

    async def run(self) -> None:
        nc = await self._connect()

        async def on_verified(msg):
            p = parse_verified(msg.data)
            if p:
                self.buf.add(p[1], p[2], p[3])

        async def on_heartbeat(msg):
            h = parse_heartbeat_mode(msg.data)
            if h:
                self.modes[self.p.spec.site_of.get(h[0], "?")] = h[1]

        for s in self.sites:
            await nc.subscribe(f"argonauts.{s}.*.verified", cb=on_verified)
            await nc.subscribe(f"argonauts.{s}.*.heartbeat", cb=on_heartbeat)
        t_start = time.time()
        next_decision = t_start + self.warmup_s
        next_ckpt = t_start + float(self.p.cfg.get("checkpoint_every_s", 900))
        try:
            while not self.stop.is_set():
                w = self.buf.flush()
                if w:
                    self.p.ingest(*w)
                    await self._alerts(nc)
                now = time.time()
                if now >= next_decision:
                    await self._decide_and_send(nc)
                    next_decision = now + self.p.period_s
                    if self.once:
                        break
                if now >= next_ckpt:
                    self.p.save_checkpoint(self.ckpt)
                    next_ckpt = now + float(self.p.cfg.get("checkpoint_every_s", 900))
                try:
                    await asyncio.wait_for(self.stop.wait(), timeout=5.0)
                except asyncio.TimeoutError:
                    pass
        finally:
            self.p.save_checkpoint(self.ckpt)
            log.info("checkpoint saved to %s; draining NATS", self.ckpt)
            await nc.drain()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="decide and log, send nothing")
    ap.add_argument("--once", action="store_true", help="one decision after the warm-up, then exit")
    ap.add_argument("--warmup", type=float, default=30.0, help="seconds of telemetry before the first decision")
    ap.add_argument("--checkpoint", type=Path, default=CHECKPOINT)
    ap.add_argument("--restore", action="store_true", help="start from the checkpoint file if it exists")
    ap.add_argument("--forecaster", choices=("persistence", "seasonal_naive", "seasonal_damped", "gru"), default=None,
                    help="Stage 3 for the room temperatures (default: planner.json forecaster)")
    ap.add_argument("--publish-alerts", action="store_true",
                    help="also publish health alerts on argonauts.<site>.alert (needs that NATS permission for "
                         "the planner user; default: logged only)")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    for noisy in ("nats", "cvxpy"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    from argosec.envfile import load_env

    env = load_env()
    if not env.get("NATS_PASS_PLANNER"):
        print("no NATS_PASS_PLANNER in infra/.env: run python infra/gen_auth.py (and restart NATS)", file=sys.stderr)
        return 1
    planner = Planner(RigSpec.from_contract(), forecaster=a.forecaster)
    if a.restore and a.checkpoint.exists():
        planner.restore(json.loads(a.checkpoint.read_text(encoding="utf-8")))
        log.info("restored state from %s", a.checkpoint)
    svc = PlannerService(planner, env, dry_run=a.dry_run, once=a.once, checkpoint=a.checkpoint, warmup_s=a.warmup,
                         publish_alerts=a.publish_alerts)

    async def amain():
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, svc.stop.set)
            except (NotImplementedError, RuntimeError):  # Windows: KeyboardInterrupt handled below
                pass
        await svc.run()

    try:
        asyncio.run(amain())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
