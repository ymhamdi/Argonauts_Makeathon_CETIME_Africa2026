#!/usr/bin/env python3
"""Create the Neo4j constraints/indexes and check the proof graph the gateway wrote.

    python gateway/scripts/neo4j_check.py            # init schema + check (PASS/FAIL per path)
    python gateway/scripts/neo4j_check.py --init     # constraints + indexes only

Works the same on a local Neo4j (NEO4J_URI=bolt://localhost:7687) and on AuraDB
(NEO4J_URI=neo4j+s://<id>.databases.neo4j.io): only infra/.env changes.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "security"), str(ROOT / "gateway")]
from argogw.graph import CONSTRAINTS, INDEXES, Neo4jGraph  # noqa: E402
from argosec.envfile import load_env  # noqa: E402

# (what, Cypher returning one count) - the relationships of argogw/graph.py
PATHS = [
    ("Deployment -> Site -> Machine",
     "MATCH (:Deployment)-[:HAS_SITE]->(s:Site)-[:HAS_MACHINE]->(m:Machine) RETURN count(m)"),
    ("Machine -FEEDS-> Machine (inside a site)", "MATCH (:Machine)-[f:FEEDS]->(:Machine) RETURN count(f)"),
    ("meter -PIPE-> meter (pipe_12, pipe_13)", "MATCH (:Machine)-[p:PIPE]->(:Machine) RETURN count(p)"),
    ("twin -TWIN_OF-> real machine", "MATCH (:Machine)-[t:TWIN_OF]->(:Machine) RETURN count(t)"),
    ("Device -SIGNS_FOR-> Machine", "MATCH (:Device)-[r:SIGNS_FOR]->(:Machine) RETURN count(r)"),
    ("Machine -HAS_RECORD-> Record <-CONTAINS- Batch",
     "MATCH (:Machine)-[:HAS_RECORD]->(r:Record)<-[:CONTAINS]-(:Batch) RETURN count(r)"),
    ("Batch -ANCHORED_IN-> HederaReceipt", "MATCH (:Batch)-[a:ANCHORED_IN]->(:HederaReceipt) RETURN count(a)"),
    ("Batch -PREV-> Batch (root chain)", "MATCH (:Batch)-[p:PREV]->(:Batch) RETURN count(p)"),
    ("meter -SENT-> Settlement -RECEIVED_BY-> meter",
     "MATCH (:Machine)-[:SENT]->(s:Settlement)-[:RECEIVED_BY]->(:Machine) RETURN count(s)"),
    ("Settlement (ok) -ANCHORED_IN-> HederaReceipt",
     "MATCH (:Settlement {status:'ok'})-[a:ANCHORED_IN]->(:HederaReceipt) RETURN count(a)"),
    ("Config -ANCHORED_IN-> HederaReceipt", "MATCH (:Config)-[a:ANCHORED_IN]->(:HederaReceipt) RETURN count(a)"),
]
CHAIN = """
MATCH (s:Site)-[:HAS_MACHINE]->(m:Machine)-[:HAS_RECORD]->(r:Record)<-[c:CONTAINS]-(b:Batch)-[:ANCHORED_IN]->(h:HederaReceipt)
RETURN s.id AS site, m.id AS machine, r.id AS record, b.id AS batch, b.root AS root, h.topic AS topic, h.seq AS seq,
       h.tx_id AS tx ORDER BY b.period_start DESC LIMIT 1
"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--init", action="store_true", help="only create constraints and indexes")
    a = ap.parse_args(argv)
    env = load_env()
    uri = env.get("NEO4J_URI", "bolt://localhost:7687")
    g = Neo4jGraph(uri, env.get("NEO4J_USER", "neo4j"), env.get("NEO4J_PASSWORD", ""))
    try:
        g.init_schema()
        print(f"PASS  schema on {uri.split('://')[0]}://...: {len(CONSTRAINTS)} constraints, {len(INDEXES)} indexes")
        if a.init:
            return 0
        counts = g.counts()
        print("      nodes: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items()) if not k.startswith("-")))
        ok = True
        for what, q in PATHS:
            n = g.driver.execute_query(q).records[0][0]
            ok &= n > 0
            print(f"{'PASS' if n else 'FAIL'}  {what}: {n}")
        rec = g.driver.execute_query(CHAIN).records
        if rec:
            r = rec[0]
            print(f"      chain: Site {r['site']} -> Machine {r['machine']} -> Record {r['record']} <- Batch {r['batch']}"
                  f" (root {r['root'][:16]}...) -> HederaReceipt topic {r['topic']} seq {r['seq']} tx {r['tx']}")
        return 0 if ok and rec else 1
    except Exception as e:  # noqa: BLE001
        print(f"FAIL  Neo4j at {uri.split('://')[0]}://...: {type(e).__name__}: {str(e)[:160]}")
        return 2
    finally:
        g.close()


if __name__ == "__main__":
    sys.exit(main())
