"""Neo4j proof graph. Every write is a MERGE, so outbox retries are idempotent.

(:Deployment)-[:HAS_SITE]->(:Site {source})-[:HAS_MACHINE]->(:Machine)-[:FEEDS {carrier}]->(:Machine)
(:Machine meter)-[:PIPE {id, carrier, kind}]->(:Machine meter)     (between sites)
(:Machine twin)-[:TWIN_OF]->(:Machine)                             (site3 -> site1/2)
(:Machine)-[:HAS_RECORD]->(:Record)<-[:CONTAINS {index}]-(:Batch)-[:PREV]->(:Batch)
(:Batch)-[:ANCHORED_IN]->(:HederaReceipt)<-[:ANCHORED_IN]-(:Config)
(:Deployment)-[:HAS_CONFIG]->(:Config)
(:Device {kid, pubkey})-[:SIGNS_FOR]->(:Machine), (:Device)-[:REGISTERED_IN {hash}]->(:HederaReceipt)
(:Machine meter)-[:SENT]->(:Settlement {status, mismatch})-[:RECEIVED_BY]->(:Machine meter)
(:Settlement)-[:ANCHORED_IN]->(:HederaReceipt)            (status ok only)
:SimSettlement instead of :Settlement for the digital twin (never mixed)
"""
from __future__ import annotations

import json
import logging
from typing import Any, Protocol

log = logging.getLogger("argogw.graph")

CONSTRAINTS = [
    "CREATE CONSTRAINT deployment_id IF NOT EXISTS FOR (n:Deployment) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT site_id IF NOT EXISTS FOR (n:Site) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT machine_id IF NOT EXISTS FOR (n:Machine) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT record_id IF NOT EXISTS FOR (n:Record) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT batch_id IF NOT EXISTS FOR (n:Batch) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT hedera_receipt_tx IF NOT EXISTS FOR (n:HederaReceipt) REQUIRE n.tx_id IS UNIQUE",
    "CREATE CONSTRAINT config_hash IF NOT EXISTS FOR (n:Config) REQUIRE n.hash IS UNIQUE",
    "CREATE CONSTRAINT device_kid IF NOT EXISTS FOR (n:Device) REQUIRE n.kid IS UNIQUE",
    "CREATE CONSTRAINT settlement_id IF NOT EXISTS FOR (n:Settlement) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT simsettlement_id IF NOT EXISTS FOR (n:SimSettlement) REQUIRE n.id IS UNIQUE",
]
INDEXES = [
    "CREATE INDEX machine_site IF NOT EXISTS FOR (n:Machine) ON (n.site)",
    "CREATE INDEX record_machine_period IF NOT EXISTS FOR (n:Record) ON (n.machine, n.period_start)",
    "CREATE INDEX batch_site_period IF NOT EXISTS FOR (n:Batch) ON (n.site, n.period_start)",
    "CREATE INDEX batch_state IF NOT EXISTS FOR (n:Batch) ON (n.state)",
    "CREATE INDEX receipt_topic_seq IF NOT EXISTS FOR (n:HederaReceipt) ON (n.topic, n.seq)",
    "CREATE INDEX settlement_pipe_period IF NOT EXISTS FOR (n:Settlement) ON (n.pipe, n.period_start)",
    "CREATE INDEX settlement_status IF NOT EXISTS FOR (n:Settlement) ON (n.status)",
    "CREATE INDEX simsettlement_pipe_period IF NOT EXISTS FOR (n:SimSettlement) ON (n.pipe, n.period_start)",
]
SETTLEMENT_LABELS = {"settlement": "Settlement", "settlement_sim": "SimSettlement"}

Q_SITE = """
MERGE (d:Deployment {id: $deployment})
WITH d
UNWIND $sites AS s
MERGE (x:Site {id: s.id})
SET x.source = s.source, x.name = s.name, x.hardware = s.hardware
MERGE (d)-[:HAS_SITE]->(x)
WITH x, s
UNWIND s.machines AS m
MERGE (y:Machine {id: m.id})
SET y.type = m.type, y.variant = m.variant, y.device = m.device, y.site = s.id, y.source = s.source,
    y.params = m.params, y.variables = m.variables
MERGE (x)-[:HAS_MACHINE]->(y)
"""
Q_PIPES = """
UNWIND $pipes AS p
MATCH (a:Machine {id: p.from_meter}), (b:Machine {id: p.to_meter})
MERGE (a)-[r:PIPE {id: p.id}]->(b)
SET r.carrier = p.carrier, r.kind = p.kind, r.from_site = p.from_site, r.to_site = p.to_site,
    r.expected_loss_pct = p.expected_loss_pct, r.tolerance_pct = p.tolerance_pct,
    r.settles_to = p.settles_to
"""
Q_TWINS = """
UNWIND $twins AS t
MATCH (a:Machine {id: t.twin}), (b:Machine {id: t.of})
MERGE (a)-[:TWIN_OF]->(b)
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
MERGE (t:HederaReceipt {tx_id: $tx_id})
SET t.topic = $topic, t.seq = $seq, t.network = $network
MERGE (b)-[:ANCHORED_IN]->(t)
"""
Q_CONFIG = """
MERGE (c:Config {hash: $hash})
SET c.deployment = $site, c.valid = $valid, c.path = $path, c.created = $created
MERGE (d:Deployment {id: $site})
MERGE (d)-[:HAS_CONFIG]->(c)
"""
Q_CONFIG_ANCHOR = """
MERGE (c:Config {hash: $hash})
MERGE (t:HederaReceipt {tx_id: $tx_id})
SET t.topic = $topic, t.seq = $seq, t.network = $network
MERGE (c)-[:ANCHORED_IN]->(t)
"""

Q_KEY = """
MERGE (d:Device {kid: $kid})
SET d.pubkey = $pubkey, d.alg = $alg, d.site = $site, d.source = $source, d.created = $date,
    d.registry_hash = $hash
WITH d
UNWIND $machines AS mid
MATCH (m:Machine {id: mid})
MERGE (d)-[:SIGNS_FOR]->(m)
"""
Q_KEY_ANCHOR = """
MERGE (d:Device {kid: $kid})
MERGE (t:HederaReceipt {tx_id: $tx_id})
SET t.topic = $topic, t.seq = $seq, t.network = $network
MERGE (d)-[r:REGISTERED_IN {hash: $hash}]->(t)
SET r.pubkey = $pubkey
"""

# {label} is a whitelisted constant (SETTLEMENT_LABELS), never user input
Q_SETTLEMENT = """
MERGE (s:{label} {{id: $id}})
SET s += $props
WITH s
MATCH (a:Machine {{id: $from_meter}}), (b:Machine {{id: $to_meter}})
MERGE (a)-[:SENT]->(s)
MERGE (s)-[:RECEIVED_BY]->(b)
WITH s, a, b
MATCH (a)-[p:PIPE {{id: $pipe}}]->(b)
SET p.last_settlement = $id, p.last_status = $status
"""
Q_SETTLEMENT_ANCHOR = """
MATCH (s:{label} {{id: $id}})
MERGE (t:HederaReceipt {{tx_id: $tx_id}})
SET t.topic = $topic, t.seq = $seq, t.network = $network
MERGE (s)-[:ANCHORED_IN]->(t)
"""


class Graph(Protocol):
    def write_site(self, site: dict[str, Any]) -> None: ...
    def write_batch(self, batch: dict[str, Any], records: list[dict[str, Any]]) -> None: ...
    def write_anchor(self, batch_id: str, topic: str, seq: int, tx_id: str, network: str) -> None: ...
    def write_config(self, cfg: dict[str, Any]) -> None: ...
    def write_key(self, entry: dict[str, Any], h: str, anchor: dict[str, Any] | None) -> None: ...
    def write_settlement(self, s: dict[str, Any]) -> None: ...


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
    """Local Neo4j (bolt://localhost:7687) or AuraDB (neo4j+s://<id>.databases.neo4j.io):
    only NEO4J_URI / NEO4J_USER / NEO4J_PASSWORD differ, the driver picks TLS and routing
    from the URI scheme."""

    def __init__(self, uri: str, user: str, password: str):
        from neo4j import GraphDatabase

        # short timeouts: a dead Neo4j must fail fast so the outbox can hold its items
        self.driver = GraphDatabase.driver(uri, auth=(user, password), connection_timeout=5,
                                           max_transaction_retry_time=5)
        self._ready = False

    def close(self) -> None:
        self.driver.close()

    def init_schema(self) -> None:
        """Constraints (unique ids, MERGE keys) and lookup indexes. Idempotent."""
        for c in CONSTRAINTS + INDEXES:
            self.driver.execute_query(c)
        self._ready = True

    def counts(self) -> dict[str, int]:
        """Nodes per label and relationships per type (for checks and the demo)."""
        out: dict[str, int] = {}
        for r in self.driver.execute_query("MATCH (n) UNWIND labels(n) AS l RETURN l, count(*) AS c").records:
            out[r["l"]] = r["c"]
        for r in self.driver.execute_query("MATCH ()-[r]->() RETURN type(r) AS t, count(*) AS c").records:
            out[f"-[:{r['t']}]->"] = r["c"]
        return out

    def _run(self, query: str, **params) -> None:
        if not self._ready:
            self.init_schema()
        self.driver.execute_query(query, **params)

    def write_site(self, dep: dict[str, Any]) -> None:
        from argosec.siteconfig import pipes, resolve_machine, twins

        def machine(m):
            r = resolve_machine(dep, m)
            return {"id": m["id"], "type": m["type"], "variant": m.get("variant"), "device": m["device"],
                    "params": json.dumps(m["params"], sort_keys=True),
                    "variables": json.dumps(r["variables"], sort_keys=True)}

        sites = [{"id": s["id"], "source": s["source"], "name": s.get("name"), "hardware": s.get("hardware"),
                  "machines": [machine(m) for m in s["machines"]]}
                 for s in dep["sites"]]
        self._run(Q_SITE, deployment=dep["deployment"], sites=sites)
        self._run(Q_LINKS, links=[link for s in dep["sites"] for link in s["links"]])
        self._run(Q_PIPES, pipes=[{**p.__dict__, "settles_to": p.settlement_type} for p in pipes(dep)])
        self._run(Q_TWINS, twins=[{"twin": a, "of": b} for a, b in twins(dep).items()])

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

    def write_key(self, entry: dict[str, Any], h: str, anchor: dict[str, Any] | None) -> None:
        self._run(Q_KEY, kid=entry["kid"], pubkey=entry["pubkey"], alg=entry["alg"], site=entry["site"],
                  source=entry["source"], date=entry["date"], machines=entry["machines"], hash=h)
        if anchor:
            self._run(Q_KEY_ANCHOR, kid=entry["kid"], hash=h, pubkey=entry["pubkey"], tx_id=anchor["tx"],
                      topic=anchor["topic"], seq=anchor["seq"], network=anchor["network"])

    def write_settlement(self, s: dict[str, Any]) -> None:
        rec = s["record"]
        label = SETTLEMENT_LABELS[s["type"]]
        props = {"type": s["type"], "pipe": s["pipe"], "from_site": s["from_site"], "to_site": s["to_site"],
                 "period_start": rec["period_start"], "period_end": rec["period_end"],
                 "e_sent_kwh": rec["e_sent_kwh"], "e_received_kwh": rec["e_received_kwh"],
                 "loss_pct": rec["loss_pct"], "tolerance_pct": rec["tolerance_pct"], "status": s["status"],
                 "mismatch": s["status"] == "mismatch", "unmetered": s["status"] == "unmetered",
                 "warming_up": s["status"] == "warming_up",
                 "reason": rec["reason"], "state": s["state"],
                 "sha256": s["sha256"], "record": json.dumps(rec, sort_keys=True)}
        self._run(Q_SETTLEMENT.format(label=label), id=s["id"], props=props, pipe=s["pipe"], status=s["status"],
                  from_meter=rec["sent"]["meter"], to_meter=rec["received"]["meter"])
        if s.get("hedera_tx"):
            self._run(Q_SETTLEMENT_ANCHOR.format(label=label), id=s["id"], tx_id=s["hedera_tx"],
                      topic=s["hedera_topic"], seq=s["hedera_seq"], network=s.get("network", "testnet"))
