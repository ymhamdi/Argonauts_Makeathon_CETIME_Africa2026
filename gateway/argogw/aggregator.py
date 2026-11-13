"""Close finished periods: one record per machine, one Merkle batch per period."""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from typing import Any

from argosec.merkle import merkle_root
from argosec.records import rebuild_period, record_bytes, record_leaf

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
    root: str
    records: list[dict[str, Any]]
    leaves: list[str]


class Aggregator:
    def __init__(self, store: Store, site: dict[str, Any], period_s: int, close_grace_s: float = 10.0):
        self.store = store
        self.site = site
        self.period_s = period_s
        self.grace = close_grace_s

    def close_due(self, now: float | None = None) -> list[ClosedBatch]:
        now = time.time() if now is None else now
        # a period [s, s+P) can close once now >= s + P + grace
        until = int((now - self.grace - self.period_s) // self.period_s * self.period_s)
        last_closed = int(self.store.get_meta("last_closed_period", "-1"))
        out = []
        for start in self.store.periods_to_close(last_closed, until):
            out.append(self._close(start, now))
        if until > last_closed:
            # also advance over empty periods so late data for them is rejected
            self.store.set_meta("last_closed_period", str(until))
        return out

    def _close(self, start: int, now: float) -> ClosedBatch:
        site_id = self.site["site"]
        bid = batch_id_for(site_id, start)
        with self.store.tx():
            rows = self.store.readings_for_period(start)
            records = rebuild_period(rows, self.site, start, self.period_s)
            leaves = [record_leaf(r) for r in records]
            root = merkle_root(leaves).hex()
            prev = self.store.last_batch()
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
            self.store.set_meta("last_closed_period", str(start))
            self.store.enqueue("neo4j_batch", bid, now)
            self.store.enqueue("hedera_batch", bid, now)
        log.info("closed %s: %d records, root %s", bid, len(records), root[:16])
        return ClosedBatch(bid, root, records, [x.hex() for x in leaves])
