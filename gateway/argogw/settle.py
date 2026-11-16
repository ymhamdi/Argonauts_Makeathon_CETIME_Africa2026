"""Per period and pipe: compare E_sent (meter of the sending site) with E_received
(meter of the receiving site) and record a settlement.

* status ok        -> anchored on Hedera as type "settlement" (or "settlement_sim")
* status mismatch  -> state "flagged": NOT anchored as a settlement; flag on
                      argonauts.<site>.proof.status, an alert, and a Neo4j node with
                      mismatch = true.
* status warming_up -> state "warming_up": a board of either end was in boot_safe in the
                      period (no setpoint yet): not a metering result, NOT anchored, no alert.
* status unmetered -> state "unmetered": a meter read below its flowmeter's range
                      (site.json flow_range_min) in the period, so the energy is not
                      trusted: NOT anchored, NOT a mismatch (no alert); shown on
                      proof.status and written to Neo4j.
Virtual pipes to the digital twin always produce type "settlement_sim" and are only
published on the twin site's subjects.
"""
from __future__ import annotations

import logging
from typing import Any

from argosec.settlement import build_settlement, settlement_bytes, settlement_hash
from argosec.siteconfig import pipes, site_index

from .store import Store

log = logging.getLogger("argogw.settle")
STATE_OF = {"ok": "pending", "mismatch": "flagged", "unmetered": "unmetered",   # initial state per status
            "warming_up": "warming_up"}


class Settler:
    def __init__(self, store: Store, dep: dict[str, Any], period_s: int, margin_pct: float = 5.0):
        self.store = store
        self.dep = dep
        self.period_s = period_s
        self.pipes = pipes(dep, margin_pct)
        self.source = {s: x["source"] for s, x in site_index(dep).items()}

    def subject_sites(self, row) -> list[str]:
        """Sites whose subjects carry this settlement: both ends for a real one, only the
        simulated end(s) for settlement_sim (never mixed into a real site's feed)."""
        ends = [row["from_site"], row["to_site"]]
        if row["type"] == "settlement":
            return ends
        return [s for s in ends if self.source[s] == "simulated"]

    def close_period(self, start: int, now: float) -> list[dict[str, Any]]:
        out = []
        for p in self.pipes:
            sid = f"{p.id}:{start}"
            if self.store.settlement(sid) is not None:
                continue  # idempotent across restarts
            sent = self.store.readings_for_period(start, machine=p.from_meter)
            recv = self.store.readings_for_period(start, machine=p.to_meter)
            warm = [s for s in (p.from_site, p.to_site) if self.store.warming_up(s, start)]
            rec = build_settlement(p, self.dep, start, self.period_s, sent, recv, warming_up=warm)
            if rec is None:
                continue
            row = {
                "id": sid, "type": rec["type"], "pipe": p.id, "from_site": p.from_site, "to_site": p.to_site,
                "period_start": start, "record": settlement_bytes(rec).decode(), "sha256": settlement_hash(rec),
                "status": rec["status"], "state": STATE_OF[rec["status"]],
                "created": int(now),
            }
            with self.store.tx():
                self.store.insert_settlement(row)
                if rec["status"] == "ok":
                    self.store.enqueue("hedera_settlement", sid, now)
                self.store.enqueue("neo4j_settlement", sid, now)
            lvl = logging.WARNING if rec["status"] == "mismatch" else logging.INFO
            log.log(lvl, "%s %s %s: sent %.4f kWh, received %.4f kWh, loss %s %%%s", rec["type"], sid,
                    rec["status"].upper(), rec["e_sent_kwh"], rec["e_received_kwh"], rec["loss_pct"],
                    f" ({rec['reason']})" if rec["reason"] else "")
            out.append({**row, "rec": rec})
        return out
