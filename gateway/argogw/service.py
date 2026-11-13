"""Gateway service: NATS in, SQLite/Hedera/Neo4j out.

The logic is synchronous and returns the messages to publish, so it can be tested
without NATS; `run()` is the thin asyncio/NATS shell around it.
"""
from __future__ import annotations

import asyncio
import json
import logging
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from argosec.envelope import EnvelopeError
from argosec.keys import Keyring
from argosec.siteconfig import load_site, site_hash, validate_site

from .aggregator import Aggregator
from .anchor import Anchor, HederaAnchor
from .config import Settings
from .graph import Graph, Neo4jGraph
from .ingest import Ingestor
from .liveness import Liveness
from .outbox import OutboxWorker, proof_status
from .store import Store

log = logging.getLogger("argogw.service")
Pub = tuple[str, bytes]


def _j(obj: Any) -> bytes:
    return json.dumps(obj, separators=(",", ":")).encode()


def build_backends(s: Settings) -> tuple[Anchor | None, Graph | None]:
    anchor = graph = None
    if s.hedera_operator_id and s.hedera_operator_key and s.hedera_topic_id:
        anchor = HederaAnchor(s.hedera_network, s.hedera_operator_id, s.hedera_operator_key, s.hedera_topic_id)
    else:
        log.warning("Hedera not configured: batches stay queued in the outbox")
    if s.neo4j_password:
        graph = Neo4jGraph(s.neo4j_uri, s.neo4j_user, s.neo4j_password)
    else:
        log.warning("Neo4j not configured: graph writes stay queued in the outbox")
    return anchor, graph


class Gateway:
    def __init__(self, s: Settings, anchor: Anchor | None = None, graph: Graph | None = None,
                 now: float | None = None):
        now = time.time() if now is None else now
        self.s = s
        self.site = load_site(s.site_path)
        self.keyring = Keyring.from_devices_json(s.devices_path)
        errors = validate_site(self.site, known_kids=self.keyring.keys.keys())
        if errors:
            raise SystemExit("refusing to start, invalid site config:\n  " + "\n  ".join(errors))
        self.prefix = f"argonauts.{self.site['site']}"
        self.store = Store(s.db_path)
        self.ingestor = Ingestor(self.store, self.keyring, self.site, s.period_s, s.max_skew_s)
        self.aggregator = Aggregator(self.store, self.site, s.period_s, s.close_grace_s)
        self.liveness = Liveness([m["id"] for m in self.site["machines"]], s.heartbeat_timeout_s, now)
        self.anchor, self.graph = anchor, graph
        self.worker = OutboxWorker(self.store, anchor, graph, self.site, s.hedera_network)
        self.rejected: dict[str, int] = {}
        self._last_status_push = 0.0
        # the running config is fingerprinted and anchored too
        h = site_hash(self.site)
        with self.store.tx():
            self.store.upsert_config(hash=h, site=self.site["site"], path=s.site_path, valid=True)
            self.store.enqueue("neo4j_site", self.site["site"], now)
            self.store.enqueue("neo4j_config", h, now)
            self.store.enqueue("hedera_config", h, now)
        log.info("site %s config %s period %ss%s", self.site["site"], h[:16], s.period_s,
                 " (DEV MODE)" if s.dev else "")

    # ------------------------------------------------------------------ inbound
    def on_message(self, subject: str, data: bytes, now: float | None = None) -> list[Pub]:
        now = time.time() if now is None else now
        try:
            acc = self.ingestor.handle(subject, data, int(now * 1000))
        except EnvelopeError as e:
            self.rejected[e.reason] = self.rejected.get(e.reason, 0) + 1
            log.warning("REJECT %s kid=%s subject=%s %s", e.reason, e.kid, subject, e.detail)
            return [(f"{self.prefix}.security.reject",
                     _j({"kid": e.kid, "subject": subject, "reason": e.reason, "ts": int(now * 1000)}))]
        if self.liveness.seen(acc.machine, now):
            log.info("%s online", acc.machine)
            return [self._status(acc.machine, now)]
        return []

    # ------------------------------------------------------------------ periodic
    def tick(self, now: float | None = None) -> list[Pub]:
        now = time.time() if now is None else now
        out: list[Pub] = []
        for m in self.liveness.check(now):
            log.warning("%s OFFLINE (no heartbeat for %.0fs)", m, self.s.heartbeat_timeout_s)
            out.append(self._status(m, now))
        if now - self._last_status_push >= self.s.status_republish_s:
            self._last_status_push = now
            out += [self._status(m, now) for m in self.liveness.online]
        for b in self.aggregator.close_due(now):
            for i, rec in enumerate(b.records):
                out.append((f"{self.prefix}.{rec['machine']}.record",
                            _j({"record": rec, "leaf": b.leaves[i], "batch": b.batch_id, "index": i})))
            out.append(self._proof(b.batch_id, now))
        return out

    def outbox_step(self, now: float | None = None) -> list[Pub]:
        changed = self.worker.run_due(now)
        return [self._proof(bid, now) for bid in changed]

    def _status(self, machine: str, now: float) -> Pub:
        return (f"{self.prefix}.{machine}.status", _j(self.liveness.status(machine, now)))

    def _proof(self, batch_id: str, now: float | None) -> Pub:
        return (f"{self.prefix}.proof.status", _j(proof_status(self.store, batch_id, now)))

    # ------------------------------------------------------------------ NATS shell
    async def run(self, stop: asyncio.Event | None = None) -> None:
        import nats

        stop = stop or asyncio.Event()
        tls = None
        if self.s.nats_url.startswith("tls://"):
            tls = ssl.create_default_context(cafile=str(self.s.nats_ca) if self.s.nats_ca else None)

        async def on_err(e):
            log.error("NATS: %s", e)

        nc = await nats.connect(servers=[self.s.nats_url], tls=tls, user=self.s.nats_user,
                                password=self.s.nats_password, name="argonauts-gateway",
                                max_reconnect_attempts=-1, reconnect_time_wait=2, error_cb=on_err)
        log.info("connected to %s", self.s.nats_url)

        async def publish(pubs: list[Pub]):
            for subj, payload in pubs:
                await nc.publish(subj, payload)

        async def on_msg(msg):
            try:
                await publish(self.on_message(msg.subject, msg.data))
            except Exception:  # noqa: BLE001 - never let one message kill the subscription
                log.exception("internal error on %s", msg.subject)

        await nc.subscribe(f"{self.prefix}.*.telemetry", cb=on_msg)
        await nc.subscribe(f"{self.prefix}.*.heartbeat", cb=on_msg)

        # Outbox runs on ONE dedicated thread that owns its own SQLite connection
        # (Hedera/Neo4j calls block; sqlite3 connections are bound to their thread).
        loop = asyncio.get_running_loop()
        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="outbox")
        side = await loop.run_in_executor(pool, Store, self.s.db_path)
        side_worker = OutboxWorker(side, self.anchor, self.graph, self.site, self.s.hedera_network)

        async def outbox_loop():
            while not stop.is_set():
                try:
                    changed = await loop.run_in_executor(pool, side_worker.run_due)
                    await publish([self._proof(b, None) for b in changed])
                except Exception:  # noqa: BLE001
                    log.exception("outbox loop")
                await asyncio.sleep(2)

        async def tick_loop():
            while not stop.is_set():
                try:
                    await publish(self.tick())
                except Exception:  # noqa: BLE001
                    log.exception("tick loop")
                await asyncio.sleep(1)

        tasks = [asyncio.create_task(outbox_loop()), asyncio.create_task(tick_loop())]
        try:
            await stop.wait()
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await nc.drain()
            await loop.run_in_executor(pool, side.close)
            pool.shutdown(wait=True)
