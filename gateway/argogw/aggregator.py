"""Close finished periods: one record per machine, one Merkle batch per measured site
and period (each site has its own `prev` hash chain), then one settlement per pipe.
Simulated (twin) readings never enter a batch."""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from argosec.merkle import merkle_root
from argosec.records import rebuild_period, record_bytes, record_leaf
from argosec.siteconfig import measured_sites

from .store import Store

log = logging.getLogger("argogw.aggregator")


def batch_id_for(site: str, start: int) -> str:
    return f"{site}:{start}"


def anchor_message(batch: dict[str, Any]) -> bytes:
    """Hedera topic message for a batch (contract/README.md section 9)."""
    msg = {
        "v": 1, "type": "batch", "site": batch["site"], "batch": batch["batch_id"],
        "start": batch["period_start"], "end": batch["period_end"], "n": batch["n"],
        "root": batch["root"], "prev": batch["prev_root"],
    }
    return json.dumps(msg, separators=(",", ":")).encode()


@dataclass
class ClosedBatch:
    batch_id: str
    site: str
    root: str
    records: list[dict[str, Any]]
    leaves: list[str]


@dataclass
class Closed:
    batches: list[ClosedBatch] = field(default_factory=list)
    settlements: list[dict[str, Any]] = field(default_factory=list)


class Aggregator:
    def __init__(self, store: Store, dep: dict[str, Any], period_s: int, close_grace_s: float = 10.0,
                 settler=None):
        self.store = store
        self.dep = dep
        self.measured = set(measured_sites(dep))
        self.period_s = period_s
        self.grace = close_grace_s
        self.settler = settler

    def due_periods(self, now: float | None = None) -> tuple[list[int], int]:
        """Periods with readings that can close now, and the new last-closed mark."""
        now = time.time() if now is None else now
        # a period [s, s+P) can close once now >= s + P + grace
        until = int((now - self.grace - self.period_s) // self.period_s * self.period_s)
        last_closed = int(self.store.get_meta("last_closed_period", "-1"))
        return self.store.periods_to_close(last_closed, until), max(until, last_closed)

    def close_due(self, now: float | None = None) -> Closed:
        now = time.time() if now is None else now
        periods, until = self.due_periods(now)
        out = Closed()
        for start in periods:
            out.batches += self.close_period(start, now)
            if self.settler is not None:
                out.settlements += self.settler.close_period(start, now)
        self.mark_closed(until)
        return out

    def mark_closed(self, until: int) -> None:
        # also advance over empty periods so late data for them is rejected
        if until > int(self.store.get_meta("last_closed_period", "-1")):
            self.store.set_meta("last_closed_period", str(until))

    def close_period(self, start: int, now: float) -> list[ClosedBatch]:
        out = []
        for site in self.store.sites_with_readings(start, "measured"):
            # idempotent: a crash between two sites' batches must not re-close the first one
            if site in self.measured and self.store.batch(batch_id_for(site, start)) is None:
                out.append(self._close_site(site, start, now))
        with self.store.tx():
            self.store.set_meta("last_closed_period", str(start))
        return out

    def _close_site(self, site_id: str, start: int, now: float) -> ClosedBatch:
        bid = batch_id_for(site_id, start)
        with self.store.tx():
            rows = self.store.readings_for_period(start, site=site_id, source="measured")
            records = rebuild_period(rows, self.dep, site_id, start, self.period_s)
            leaves = [record_leaf(r) for r in records]
            root = merkle_root(leaves).hex()
            prev = self.store.last_batch(site_id)
            batch = {
                "batch_id": bid, "site": site_id, "period_start": start, "period_end": start + self.period_s,
                "root": root, "prev_batch_id": prev["batch_id"] if prev else None,
                "prev_root": prev["root"] if prev else None, "n": len(records), "state": "pending",
                "created": int(now),
            }
            self.store.insert_batch(batch, [
                {"machine": r["machine"], "period_start": start, "batch_id": bid, "idx": i,
                 "record": record_bytes(r).decode(), "leaf": leaves[i].hex()}
                for i, r in enumerate(records)])
            self.store.enqueue("neo4j_batch", bid, now)
            self.store.enqueue("hedera_batch", bid, now)
        log.info("closed %s: %d records, root %s", bid, len(records), root[:16])
        return ClosedBatch(bid, site_id, root, records, [x.hex() for x in leaves])
