"""Neo4j proof graph. Every write is a MERGE, so outbox retries are idempotent.

(:Site)-[:HAS_MACHINE]->(:Machine)-[:FEEDS {carrier}]->(:Machine)
(:Machine)-[:HAS_RECORD]->(:Record)<-[:CONTAINS {index}]-(:Batch)-[:PREV]->(:Batch)
(:Batch)-[:ANCHORED_IN]->(:HederaTx)<-[:ANCHORED_IN]-(:Config)
"""
from __future__ import annotations

import json
import logging
from typing import Any, Protocol

log = logging.getLogger("argogw.graph")

CONSTRAINTS = [
    "CREATE CONSTRAINT site_id IF NOT EXISTS FOR (n:Site) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT machine_id IF NOT EXISTS FOR (n:Machine) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT record_id IF NOT EXISTS FOR (n:Record) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT batch_id IF NOT EXISTS FOR (n:Batch) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT hederatx_id IF NOT EXISTS FOR (n:HederaTx) REQUIRE n.tx_id IS UNIQUE",
    "CREATE CONSTRAINT config_hash IF NOT EXISTS FOR (n:Config) REQUIRE n.hash IS UNIQUE",
]

Q_SITE = """
MERGE (s:Site {id: $site})
WITH s
UNWIND $machines AS m
MERGE (x:Machine {id: m.id})
SET x.type = m.type, x.device = m.device, x.site = $site,
    x.params = m.params, x.variables = m.variables
MERGE (s)-[:HAS_MACHINE]->(x)
"""
Q_LINKS = """
UNWIND $links AS l
MATCH (a:Machine {id: l.from}), (b:Machine {id: l.to})
MERGE (a)-[f:FEEDS {carrier: l.carrier}]->(b)
"""
Q_BATCH = """
MERGE (b:Batch {id: $id})
SET b.site = $site, b.period_start = $period_start, b.period_end = $period_end,
    b.root = $root, b.prev_root = $prev_root, b.n = $n,
    b.state = CASE WHEN b.state = 'anchored' THEN b.state ELSE $state END
WITH b
UNWIND $records AS rec
MERGE (m:Machine {id: rec.machine})
MERGE (r:Record {id: rec.id})
SET r += rec.props
MERGE (m)-[:HAS_RECORD]->(r)
MERGE (b)-[c:CONTAINS]->(r)
SET c.index = rec.idx
"""
Q_PREV = """
MATCH (b:Batch {id: $id})
MERGE (p:Batch {id: $prev})
MERGE (b)-[:PREV]->(p)
"""
Q_ANCHOR = """
MERGE (b:Batch {id: $id})
SET b.state = 'anchored'
MERGE (t:HederaTx {tx_id: $tx_id})
SET t.topic = $topic, t.seq = $seq, t.network = $network
MERGE (b)-[:ANCHORED_IN]->(t)
"""
Q_CONFIG = """
MERGE (c:Config {hash: $hash})
SET c.site = $site, c.valid = $valid, c.path = $path, c.created = $created
MERGE (s:Site {id: $site})
MERGE (s)-[:HAS_CONFIG]->(c)
"""
Q_CONFIG_ANCHOR = """
MERGE (c:Config {hash: $hash})
MERGE (t:HederaTx {tx_id: $tx_id})
SET t.topic = $topic, t.seq = $seq, t.network = $network
MERGE (c)-[:ANCHORED_IN]->(t)
"""


class Graph(Protocol):
    def write_site(self, site: dict[str, Any]) -> None: ...
    def write_batch(self, batch: dict[str, Any], records: list[dict[str, Any]]) -> None: ...
    def write_anchor(self, batch_id: str, topic: str, seq: int, tx_id: str, network: str) -> None: ...
    def write_config(self, cfg: dict[str, Any]) -> None: ...


def record_props(rec: dict[str, Any], leaf: str) -> dict[str, Any]:
    """Neo4j has no map properties: keep JSON strings + flattened avg_/kwh_ numbers."""
    p = {k: rec[k] for k in ("machine", "device", "period_start", "period_end", "n",
                             "seq_first", "seq_last", "raw_digest")}
    p["leaf"] = leaf
    for k in ("avg", "min", "max", "kwh"):
        p[k] = json.dumps(rec[k], sort_keys=True)
    for name, v in rec["avg"].items():
        p[f"avg_{name}"] = v
    for name, v in rec["kwh"].items():
        p[f"kwh_{name}"] = v
    return p


class Neo4jGraph:
    def __init__(self, uri: str, user: str, password: str):
        from neo4j import GraphDatabase

        self.driver = GraphDatabase.driver(uri, auth=(user, password), connection_timeout=5)
        self._ready = False

    def close(self) -> None:
        self.driver.close()

    def _run(self, query: str, **params) -> None:
        if not self._ready:
            for c in CONSTRAINTS:
                self.driver.execute_query(c)
            self._ready = True
        self.driver.execute_query(query, **params)

    def write_site(self, site: dict[str, Any]) -> None:
        machines = [{"id": m["id"], "type": m["type"], "device": m["device"],
                     "params": json.dumps(m["params"], sort_keys=True),
                     "variables": json.dumps(m["variables"])} for m in site["machines"]]
        self._run(Q_SITE, site=site["site"], machines=machines)
        self._run(Q_LINKS, links=site["links"])

    def write_batch(self, batch: dict[str, Any], records: list[dict[str, Any]]) -> None:
        recs = [{"id": f"{r['record']['machine']}:{r['record']['period_start']}",
                 "machine": r["record"]["machine"], "idx": r["idx"],
                 "props": record_props(r["record"], r["leaf"])} for r in records]
        self._run(Q_BATCH, id=batch["batch_id"], site=batch["site"], period_start=batch["period_start"],
                  period_end=batch["period_end"], root=batch["root"], prev_root=batch["prev_root"],
                  n=batch["n"], state=batch["state"], records=recs)
        if batch.get("prev_batch_id"):
            self._run(Q_PREV, id=batch["batch_id"], prev=batch["prev_batch_id"])

    def write_anchor(self, batch_id: str, topic: str, seq: int, tx_id: str, network: str) -> None:
        self._run(Q_ANCHOR, id=batch_id, topic=topic, seq=seq, tx_id=tx_id, network=network)

    def write_config(self, cfg: dict[str, Any]) -> None:
        self._run(Q_CONFIG, hash=cfg["hash"], site=cfg["site"], valid=bool(cfg["valid"]),
                  path=cfg["path"], created=cfg["created"])
        if cfg.get("hedera_tx"):
            self._run(Q_CONFIG_ANCHOR, hash=cfg["hash"], tx_id=cfg["hedera_tx"], topic=cfg["hedera_topic"],
                      seq=cfg["hedera_seq"], network=cfg.get("network", "testnet"))
