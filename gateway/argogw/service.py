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
from argosec.records import period_start
from argosec.registry import entry_bytes, entry_hash, registry_entries
from argosec.siteconfig import below_range, load_site, machine_index, site_hash, validate_site

from . import __version__
from .aggregator import Aggregator
from .anchor import Anchor, HederaAnchor
from .config import Settings
from .graph import Graph, Neo4jGraph
from .ingest import Ingestor
from .liveness import Liveness
from .outbox import BACKENDS, OutboxWorker, proof_status, settlement_status
from .settle import Settler
from .twin import TwinMonitor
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
        self.dep = load_site(s.site_path)
        self.keyring = Keyring.from_devices_json(s.devices_path)
        errors = validate_site(self.dep, known_kids=self.keyring.keys.keys())
        if errors:
            raise SystemExit("refusing to start, invalid site config:\n  " + "\n  ".join(errors))
        self.sites = [x["id"] for x in self.dep["sites"]]
        self.machines = machine_index(self.dep)
        self.store = Store(s.db_path)
        self.ingestor = Ingestor(self.store, self.keyring, self.dep, s.period_s, s.max_skew_s)
        self.settler = Settler(self.store, self.dep, s.period_s, s.settlement_margin_pct)
        self.aggregator = Aggregator(self.store, self.dep, s.period_s, s.close_grace_s, self.settler)
        self.liveness = Liveness(list(self.machines), s.heartbeat_timeout_s, now)
        self.twin = TwinMonitor(self.dep, s.twin_freshness_s)
        self.anchor, self.graph = anchor, graph
        self.worker = OutboxWorker(self.store, anchor, graph, self.dep, s.hedera_network, s.retry_max_s)
        self.rejected: dict[str, int] = {}
        self.safe_sites: dict[str, str] = {}      # site -> trip reason, while its STM32 is in mode safe
        self._last_status_push = 0.0
        # the running config is fingerprinted and anchored too
        h = self.contract_hash = site_hash(self.dep)
        with self.store.tx():
            self.store.upsert_config(hash=h, site=self.dep["deployment"], path=s.site_path, valid=True)
            self.store.enqueue("neo4j_site", self.dep["deployment"], now)
            self.store.enqueue("neo4j_config", h, now)
            self.store.enqueue("hedera_config", h, now)
        log.info("deployment %s (%s) config %s period %ss%s", self.dep["deployment"], ", ".join(self.sites),
                 h[:16], s.period_s, " (DEV MODE)" if s.dev else "")
        self.register_keys(now)

    def register_keys(self, now: float) -> list[str]:
        """Key registry: queue every new (kid, pubkey, site, machines, date) entry for
        Hedera + Neo4j. Idempotent: an unchanged key is not anchored again; a rotated
        key or a new binding produces a new entry."""
        new = []
        with self.store.tx():
            for e in registry_entries(self.s.devices_path, self.dep):
                h = entry_hash(e)
                if self.store.upsert_key_entry(hash=h, kid=e["kid"], entry=entry_bytes(e).decode(), now=now):
                    self.store.enqueue("hedera_key", h, now)
                    self.store.enqueue("neo4j_key", h, now)
                    new.append(e["kid"])
        if new:
            log.info("key registry: queued %s", ", ".join(new))
        return new

    def subject(self, site: str, *parts: str) -> str:
        return ".".join(("argonauts", site, *parts))

    # ------------------------------------------------------------------ inbound
    def on_message(self, subject: str, data: bytes, now: float | None = None) -> list[Pub]:
        now = time.time() if now is None else now
        try:
            acc = self.ingestor.handle(subject, data, int(now * 1000))
        except EnvelopeError as e:
            self.rejected[e.reason] = self.rejected.get(e.reason, 0) + 1
            log.warning("REJECT %s kid=%s subject=%s %s", e.reason, e.kid, subject, e.detail)
            parts = subject.split(".")
            site = parts[1] if len(parts) > 1 and parts[1] in self.sites else self.sites[0]
            return [(self.subject(site, "security", "reject"),
                     _j({"kid": e.kid, "subject": subject, "reason": e.reason, "ts": int(now * 1000)}))]
        # the live verified feed first (aas, dashboard, planner): nothing queued before it
        out: list[Pub] = [self._verified(acc, now)] if acc.kind == "telemetry" else []
        came_online = self.liveness.seen(acc.machine, now)
        hb = acc.verified.values if acc.kind == "heartbeat" else {}
        mode_changed = acc.kind == "heartbeat" and self.liveness.set_mode(acc.machine, hb.get("mode"), hb.get("trip"))
        if acc.kind == "heartbeat" and acc.verified.values.get("mode") == "boot_safe":
            # the board is warming up (no setpoint yet): its periods are not a metering result
            with self.store.tx():
                self.store.mark_warmup(acc.site, period_start(acc.verified.ts, self.s.period_s))
        if came_online:
            log.info("%s online", acc.machine)
        if mode_changed:
            mode = self.liveness.mode[acc.machine]
            (log.info if mode == "remote" else log.warning)("%s control mode %s", acc.machine, mode)
        if came_online or mode_changed:
            out.append(self._status(acc.machine, now))
        if hb.get("mode"):
            out += self._safety(acc.site, acc.machine, hb["mode"], hb.get("trip"), now)
        if acc.kind == "telemetry":
            for a in self.twin.observe(acc.machine, acc.verified.values, acc.verified.ts, int(now * 1000)):
                log.warning("%s %s: %s.%s twin %.3f vs measured %.3f (threshold %s %s%s)", a["type"], a["state"],
                            a["machine"], a["variable"], a["simulated"], a["measured"], a["threshold"], a["unit"],
                            f", CUSUM {a['cusum']}" if "cusum" in a else "")
                for site in dict.fromkeys((a["site"], a["twin_site"])):
                    out.append((self.subject(site, "alert"), _j(a)))
        return out

    def _safety(self, site: str, machine: str, mode: str, trip: str | None, now: float) -> list[Pub]:
        """`safety_trip` alert: raised once when a node's STM32 reports mode safe (its signed
        heartbeat, with the latched reason `trip`: leak | overheat), cleared once when it reports
        another mode again (after the explicit reset). One per site, not one per machine."""
        if mode == "safe" and site not in self.safe_sites:
            self.safe_sites[site] = reason = trip or "unknown"
            state, sev = "raised", "critical"
            log.warning("SAFETY TRIP %s: STM32 in mode safe (%s), every actuator of the node at 0", site, reason)
        elif mode != "safe" and site in self.safe_sites:
            reason = self.safe_sites.pop(site)
            state, sev = "cleared", "info"
            log.info("%s left mode safe (reset), now %s", site, mode)
        else:
            return []
        dev = self.machines[machine]["device"]
        return [(self.subject(site, "alert"), _j({
            "type": "safety_trip", "state": state, "severity": sev, "site": site, "device": dev,
            "reason": reason, "mode": mode, "ts": int(now * 1000)}))]

    def _verified(self, acc, now: float) -> Pub:
        """argonauts.<site>.<machine>.verified: a telemetry packet that passed EVERY check
        (signature, kid-machine binding, source, values, clock, replay/seq, period), with
        the exact signed body and signature as received, so anyone can re-verify it.
        `verified.below_range` lists the variables read below their sensor's range (a pipe
        meter's flow under flow_range_min): valid, but its settlement period is unmetered."""
        v = acc.verified
        return (self.subject(acc.site, acc.machine, "verified"), _j({
            "v": 1, "kid": v.kid, "site": acc.site, "machine": acc.machine, "source": v.source,
            "seq": v.seq, "ts": v.ts, "body": v.body_str, "sig": v.sig_b64,
            "verified": {"at": int(now * 1000), "gateway_version": __version__, "contract_hash": self.contract_hash,
                         "below_range": below_range(self.machines[acc.machine], v.values)},
        }))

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
        closed = self.aggregator.close_due(now)
        for b in closed.batches:
            for i, rec in enumerate(b.records):
                out.append((self.subject(b.site, rec["machine"], "record"),
                            _j({"record": rec, "leaf": b.leaves[i], "batch": b.batch_id, "index": i,
                                "warming_up": self.store.warming_up(b.site, rec["period_start"])})))
            out.append(self._proof(b.batch_id, now))
        for st in closed.settlements:
            out += self._settlement_pubs(st, now)
        return out

    def _settlement_pubs(self, st: dict[str, Any], now: float) -> list[Pub]:
        """Settlement message + proof status (+ mismatch alert) on the right sites."""
        rec, out = st["rec"], []
        for site in self.settler.subject_sites(st):
            out.append((self.subject(site, st["type"]),
                        _j({"settlement": rec, "sha256": st["sha256"], "state": st["state"]})))
            out.append((self.subject(site, "proof", "status"), _j(settlement_status(self.store, st["id"], now))))
            if rec["status"] == "mismatch":
                out.append((self.subject(site, "alert"), _j({
                    "type": "settlement_mismatch",
                    "severity": "critical" if st["type"] == "settlement" else "info",
                    "settlement": st["id"], "settlement_type": st["type"], "pipe": st["pipe"],
                    "from": st["from_site"], "to": st["to_site"], "period_start": rec["period_start"],
                    "e_sent_kwh": rec["e_sent_kwh"], "e_received_kwh": rec["e_received_kwh"],
                    "loss_pct": rec["loss_pct"], "tolerance_pct": rec["tolerance_pct"],
                    "reason": rec["reason"], "ts": int(now * 1000)})))
        return out

    def outbox_step(self, now: float | None = None) -> list[Pub]:
        return self._changed(self.worker.run_due(now), now)

    def _changed(self, changed: list[tuple[str, str]], now: float | None) -> list[Pub]:
        out: list[Pub] = []
        for kind, ref in changed:
            if kind == "batch":
                out.append(self._proof(ref, now))
            elif kind == "settlement":
                row = self.store.settlement(ref)
                st = _j(settlement_status(self.store, ref, now))
                out += [(self.subject(site, "proof", "status"), st) for site in self.settler.subject_sites(row)]
        return out

    def _status(self, machine: str, now: float) -> Pub:
        site = self.machines[machine]["site"]
        return (self.subject(site, machine, "status"), _j(self.liveness.status(machine, now)))

    def _proof(self, batch_id: str, now: float | None) -> Pub:
        st = proof_status(self.store, batch_id, now)
        return (self.subject(st["site"], "proof", "status"), _j(st))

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

        for site in self.sites:
            await nc.subscribe(self.subject(site, "*", "telemetry"), cb=on_msg)
            await nc.subscribe(self.subject(site, "*", "heartbeat"), cb=on_msg)

        # One outbox thread PER BACKEND, each with its own SQLite connection (Hedera/Neo4j
        # calls block; sqlite3 connections are bound to their thread). A Hedera call stuck
        # on a dead internet link never delays the local Neo4j, and neither delays ingest.
        loop = asyncio.get_running_loop()
        pools, sides = {}, {}
        for be in BACKENDS:
            pools[be] = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"outbox-{be}")
            sides[be] = await loop.run_in_executor(pools[be], Store, self.s.db_path)

        async def outbox_loop(be: str):
            w = OutboxWorker(sides[be], self.anchor, self.graph, self.dep, self.s.hedera_network,
                             self.s.retry_max_s, backend=be)
            while not stop.is_set():
                try:
                    changed = await loop.run_in_executor(pools[be], w.run_due)
                    await publish(self._changed(changed, None))
                except Exception:  # noqa: BLE001
                    log.exception("outbox loop %s", be)
                await asyncio.sleep(2)

        async def tick_loop():
            while not stop.is_set():
                try:
                    await publish(self.tick())
                except Exception:  # noqa: BLE001
                    log.exception("tick loop")
                await asyncio.sleep(1)

        tasks = [*(asyncio.create_task(outbox_loop(be)) for be in BACKENDS), asyncio.create_task(tick_loop())]
        try:
            await stop.wait()
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await nc.drain()
            for be in BACKENDS:
                await loop.run_in_executor(pools[be], sides[be].close)
                pools[be].shutdown(wait=True)
