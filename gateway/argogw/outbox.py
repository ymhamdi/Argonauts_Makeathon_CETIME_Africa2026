"""Outbox: every Hedera / Neo4j write goes through SQLite first and is retried with
exponential backoff until it succeeds. Nothing is lost if either is down; the
gateway keeps ingesting meanwhile.

Each backend ("hedera", "neo4j") can be drained by its own worker thread, so a Hedera
call hanging on a dead internet link never delays the local Neo4j. When a backend
fails, all its pending items wait for the same backoff (one probe per backoff, not one
timeout per item); when it answers again, everything it owes becomes due at once and is
sent oldest first. A batch anchored late carries its original period (start/end are
in the anchored message), so verification is unchanged."""
from __future__ import annotations

import json
import logging
import time
from typing import Any, Callable

from argosec.settlement import settlement_anchor_message

from .aggregator import anchor_message
from .anchor import Anchor
from .graph import Graph
from .store import Store

log = logging.getLogger("argogw.outbox")

BACKOFF_BASE_S = 5.0
BACKOFF_MAX_S = 300.0
BACKENDS = ("hedera", "neo4j")


def backoff(attempts: int, max_s: float = BACKOFF_MAX_S) -> float:
    # the exponent is capped: after ~1000 failed tries (Hedera down for days) 2.0 ** 1023
    # overflowed a float and crashed the gateway; the delay is at the ceiling long before
    return min(BACKOFF_BASE_S * 2.0 ** min(max(attempts - 1, 0), 60), max_s)


def backend_of(kind: str) -> str:
    return kind.split("_", 1)[0]


def config_message(cfg) -> bytes:
    """Hedera message for a deployment config (site.json) fingerprint."""
    return json.dumps({"v": 1, "type": "config", "kind": "site", "deployment": cfg["site"],
                       "sha256": cfg["hash"]}, separators=(",", ":")).encode()


def proof_status(store: Store, batch_id: str, now: float | None = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    b = store.batch(batch_id)
    pending_graph = store.db.execute(
        "SELECT COUNT(*) FROM outbox WHERE done_at IS NULL AND ref=? AND kind LIKE 'neo4j_%'",
        (batch_id,)).fetchone()[0]
    return {
        "kind": "batch", "site": b["site"],
        "batch": batch_id, "root": b["root"], "n": b["n"], "state": b["state"],
        "warming_up": store.warming_up(b["site"], b["period_start"]),
        "hedera": ({"topic": b["hedera_topic"], "seq": b["hedera_seq"], "tx": b["hedera_tx"]}
                   if b["hedera_tx"] else None),
        "neo4j": "pending" if pending_graph else "written",
        "attempts": b["attempts"], "ts": int(now * 1000),
    }


def settlement_status(store: Store, sid: str, now: float | None = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    s = store.settlement(sid)
    pending_graph = store.db.execute(
        "SELECT COUNT(*) FROM outbox WHERE done_at IS NULL AND ref=? AND kind='neo4j_settlement'",
        (sid,)).fetchone()[0]
    return {
        "kind": "settlement", "type": s["type"], "id": sid, "pipe": s["pipe"],
        "from": s["from_site"], "to": s["to_site"], "status": s["status"],
        "mismatch": s["status"] == "mismatch", "unmetered": s["status"] == "unmetered",
        "warming_up": s["status"] == "warming_up",
        "state": s["state"], "sha256": s["sha256"],
        "hedera": ({"topic": s["hedera_topic"], "seq": s["hedera_seq"], "tx": s["hedera_tx"]}
                   if s["hedera_tx"] else None),
        "neo4j": "pending" if pending_graph else "written",
        "attempts": s["attempts"], "ts": int(now * 1000),
    }


class OutboxWorker:
    def __init__(self, store: Store, anchor: Anchor | None, graph: Graph | None,
                 site: dict[str, Any], network: str = "testnet", retry_max_s: float = BACKOFF_MAX_S,
                 backend: str | None = None):
        self.store = store
        self.retry_max_s = retry_max_s
        self.backend = backend          # None = drain every backend (tests, one-shot tools)
        self.anchor = anchor
        self.graph = graph
        self.site = site
        self.network = network
        self._now = time.time()
        self.handlers: dict[str, Callable[[str], None]] = {
            "hedera_batch": self._hedera_batch,
            "neo4j_batch": self._neo4j_batch,
            "neo4j_anchor": self._neo4j_anchor,
            "neo4j_site": self._neo4j_site,
            "hedera_config": self._hedera_config,
            "neo4j_config": self._neo4j_config,
            "hedera_key": self._hedera_key,
            "neo4j_key": self._neo4j_key,
            "hedera_settlement": self._hedera_settlement,
            "neo4j_settlement": self._neo4j_settlement,
        }

    # ------------------------------------------------------------------ loop
    def run_due(self, now: float | None = None) -> list[tuple[str, str]]:
        """Process due items once. Returns (kind, id) whose proof status changed,
        kind = "batch" | "settlement"."""
        now = time.time() if now is None else now
        self._now = now
        changed: list[tuple[str, str]] = []
        down: set[str] = set()
        for item in self.store.due(now, backend=self.backend):
            kind, ref = item["kind"], item["ref"]
            be = backend_of(kind)
            if be in down:                    # its backend failed in this pass: held, not probed
                if kind == "hedera_batch" and self.store.batch(ref)["state"] == "pending":
                    self.store.update_batch(ref, state="retrying")
                    changed.append(("batch", ref))
                elif kind == "hedera_settlement" and self.store.settlement(ref)["state"] == "pending":
                    self.store.update_settlement(ref, state="retrying")
                    changed.append(("settlement", ref))
                continue
            try:
                self.handlers[kind](ref)
            except Exception as e:  # noqa: BLE001 - any failure => retry later
                attempts = item["attempts"] + 1
                wait = backoff(attempts, self.retry_max_s)
                err = f"{type(e).__name__}: {e}"
                self.store.outbox_failed(item["id"], attempts, now + wait, err)
                self.store.defer_backend(be, now + wait)
                down.add(be)
                log.warning("outbox %s %s failed (attempt %d, %s held for %.0fs): %s",
                            kind, ref, attempts, be, wait, err)
                if kind == "hedera_batch":
                    self.store.update_batch(ref, state="retrying", attempts=attempts)
                    changed.append(("batch", ref))
                elif kind == "hedera_settlement":
                    self.store.update_settlement(ref, state="retrying", attempts=attempts)
                    changed.append(("settlement", ref))
                continue
            self.store.outbox_done(item["id"], now)
            if item["attempts"]:
                n = self.store.wake_backend(be, now)
                log.info("outbox: %s is back (%s %s done after %d failed attempts); %d queued item(s) now due",
                         be, kind, ref, item["attempts"], n)
            if kind in ("hedera_batch", "neo4j_batch", "neo4j_anchor"):
                changed.append(("batch", ref))
            elif kind in ("hedera_settlement", "neo4j_settlement"):
                changed.append(("settlement", ref))
        return list(dict.fromkeys(changed))

    # ------------------------------------------------------------------ handlers
    def _need_anchor(self) -> Anchor:
        if self.anchor is None:
            raise RuntimeError("Hedera not configured")
        return self.anchor

    def _need_graph(self) -> Graph:
        if self.graph is None:
            raise RuntimeError("Neo4j not configured")
        return self.graph

    def _hedera_batch(self, bid: str) -> None:
        b = self.store.batch(bid)
        if b["state"] == "anchored":
            return
        res = self._need_anchor().submit(anchor_message(dict(b)))
        with self.store.tx():
            self.store.update_batch(bid, state="anchored", hedera_topic=res.topic, hedera_seq=res.seq,
                                    hedera_tx=res.tx_id, attempts=b["attempts"] + 1)
            self.store.enqueue("neo4j_anchor", bid, self._now)

    def _neo4j_batch(self, bid: str) -> None:
        b = dict(self.store.batch(bid))
        recs = [{"idx": r["idx"], "leaf": r["leaf"], "record": json.loads(r["record"])}
                for r in self.store.batch_records(bid)]
        self._need_graph().write_batch(b, recs)

    def _neo4j_anchor(self, bid: str) -> None:
        b = self.store.batch(bid)
        self._need_graph().write_anchor(bid, b["hedera_topic"], b["hedera_seq"], b["hedera_tx"], self.network)

    def _neo4j_site(self, _site_id: str) -> None:
        self._need_graph().write_site(self.site)

    def _hedera_config(self, h: str) -> None:
        c = self.store.config(h)
        if c["state"] == "anchored":
            return
        res = self._need_anchor().submit(config_message(c))
        with self.store.tx():
            self.store.update_config(h, state="anchored", hedera_topic=res.topic, hedera_seq=res.seq,
                                     hedera_tx=res.tx_id)
            self.store.enqueue("neo4j_config", h, self._now)

    def _neo4j_config(self, h: str) -> None:
        c = dict(self.store.config(h))
        c["network"] = self.network
        self._need_graph().write_config(c)

    def _hedera_key(self, h: str) -> None:
        k = self.store.key_entry(h)
        if k["state"] == "anchored":
            return
        res = self._need_anchor().submit(k["entry"].encode())
        with self.store.tx():
            self.store.update_key_entry(h, state="anchored", hedera_topic=res.topic, hedera_seq=res.seq,
                                        hedera_tx=res.tx_id)
            self.store.enqueue("neo4j_key", h, self._now)

    def _neo4j_key(self, h: str) -> None:
        k = self.store.key_entry(h)
        anchor = ({"topic": k["hedera_topic"], "seq": k["hedera_seq"], "tx": k["hedera_tx"],
                   "network": self.network} if k["hedera_tx"] else None)
        self._need_graph().write_key(json.loads(k["entry"]), h, anchor)

    def _hedera_settlement(self, sid: str) -> None:
        s = self.store.settlement(sid)
        if s["state"] == "anchored" or s["status"] != "ok":
            return  # a mismatch (flagged) or an unmetered period is never anchored as a settlement
        res = self._need_anchor().submit(settlement_anchor_message(json.loads(s["record"])))
        with self.store.tx():
            self.store.update_settlement(sid, state="anchored", hedera_topic=res.topic, hedera_seq=res.seq,
                                         hedera_tx=res.tx_id, attempts=s["attempts"] + 1)
            self.store.enqueue("neo4j_settlement", sid, self._now)

    def _neo4j_settlement(self, sid: str) -> None:
        s = dict(self.store.settlement(sid))
        s["record"] = json.loads(s["record"])
        s["network"] = self.network
        self._need_graph().write_settlement(s)
