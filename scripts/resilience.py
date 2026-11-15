#!/usr/bin/env python3
"""Venue resilience, tested for real against the running demo stack (PASS/FAIL lines).

    python scripts/resilience.py neo4j      # kill Neo4j mid-run -> outbox holds, uploads later, nothing lost
    python scripts/resilience.py hedera     # Hedera unreachable -> roots queue, anchor later with their period
    python scripts/resilience.py internet   # no internet at all -> everything but Hedera/AuraDB keeps working

Needs `python scripts/demo.py start` and `sim` first (gateway + 3 simulated nodes).

  neo4j     `docker kill` on the Neo4j container for 2 periods, then start it again and
            compare every batch / record / settlement id in SQLite with Neo4j.
  hedera    the gateway is restarted with every HTTP(S)/gRPC connection forced through a
            dead proxy (127.0.0.1:9): Hedera and its mirror node are unreachable for the
            gateway process only. After 2 periods it is restarted normally; the queued
            roots must reach Hedera with their ORIGINAL period (checked on the mirror node).
  internet  the gateway runs in a container attached ONLY to an internal Docker network
            (no route, no DNS outside: like a venue WiFi without internet) that still
            reaches NATS and Neo4j. After 2 periods the container is connected to the
            internet at runtime; the queue must drain without a restart. The gateway's
            database is copied into the container and back, so the proof chain goes on.
"""
from __future__ import annotations

import argparse
import base64
import json
import sqlite3
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import demolib as L  # noqa: E402

L.ensure_venv()
PY = str(L.VENV_PY if L.VENV_PY.exists() else sys.executable)
DEAD_PROXY = "http://127.0.0.1:9"
IMAGE = "argonauts-gateway:demo"
NET = "argonauts-offline"
CTR = "argonauts-gw-offline"
VOL = "argonauts-gw-offline-data"


def _batches_closed(obs: L.Observer, since: int, n: int, timeout: float) -> list[dict]:
    """Wait until `n` new batches (per real site) were closed; returns their proof statuses."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        seen: dict[str, dict] = {}
        for _, s, d in obs.find(lambda s, d: s.endswith("proof.status") and isinstance(d, dict)
                                and d.get("kind") == "batch", since):
            seen[d["batch"]] = d
        per_site: dict[str, int] = {}
        for b in seen.values():
            per_site[b["site"]] = per_site.get(b["site"], 0) + 1
        if per_site and min(per_site.values()) >= n and len(per_site) >= 2:
            return list(seen.values())
        time.sleep(2)
    return []


def _wait_anchored(obs: L.Observer, ids: set[str], since: int, timeout: float) -> dict[str, dict]:
    deadline = time.time() + timeout
    done: dict[str, dict] = {}
    while time.time() < deadline and set(done) < ids:
        for _, s, d in obs.find(lambda s, d: s.endswith("proof.status") and isinstance(d, dict)
                                and d.get("kind") == "batch" and d.get("state") == "anchored" and d.get("hedera"), since):
            if d["batch"] in ids:
                done[d["batch"]] = d
        time.sleep(2)
    return done


def _mirror_check(R: L.Results, anchored: dict[str, dict]) -> None:
    """The late anchors carry their original period (and were really submitted later)."""
    mirror = L.ENV.get("HEDERA_MIRROR_URL", "https://testnet.mirrornode.hedera.com")
    ok, lines = True, []
    for bid, d in sorted(anchored.items()):
        url = f"{mirror}/api/v1/topics/{d['hedera']['topic']}/messages/{d['hedera']['seq']}"
        msg = None
        for _ in range(10):
            try:
                with urllib.request.urlopen(url, timeout=10) as r:
                    msg = json.loads(r.read())
                break
            except Exception:  # noqa: BLE001
                time.sleep(2)
        if msg is None:
            ok = False
            lines.append(f"{bid}: not on the mirror node")
            continue
        body = json.loads(base64.b64decode(msg["message"]))
        cons = float(msg["consensus_timestamp"])
        row = L.db_query("SELECT period_start, period_end FROM batches WHERE batch_id=?", (bid,))
        start = row[0]["period_start"] if row else int(bid.split(":")[1])
        good = body.get("batch") == bid and body.get("start") == start
        ok &= good
        lines.append(f"{bid}: message start={body.get('start')} (period {time.strftime('%H:%M:%S', time.localtime(start))}),"
                     f" consensus {time.strftime('%H:%M:%S', time.localtime(cons))} = {cons - start - 60:.0f} s after the period ended")
    R.check(ok and bool(anchored), "queued roots anchored with their ORIGINAL period (mirror node)", "")
    for ln in lines:
        R.info(ln)
    if anchored:
        d = next(iter(sorted(anchored.items())))[1]
        R.info(L.hashscan_message(d["hedera"]["topic"], d["hedera"]["seq"]))


def _in_neo4j(ids: set[str], timeout: float = 30) -> set[str]:
    """Batch ids present in Neo4j (written while Hedera was unreachable)."""
    from argogw.graph import Neo4jGraph
    g = Neo4jGraph(L.ENV["NEO4J_URI"], L.ENV.get("NEO4J_USER", "neo4j"), L.ENV.get("NEO4J_PASSWORD", ""))
    found: set[str] = set()
    try:
        deadline = time.time() + timeout
        while time.time() < deadline and found < ids:
            found = {r["id"] for r in g.driver.execute_query(
                "MATCH (b:Batch) WHERE b.id IN $ids RETURN b.id AS id", ids=list(ids)).records}
            time.sleep(2)
    finally:
        g.close()
    return found


def _restart_gateway(extra_env: dict[str, str] | None = None) -> bool:
    L.kill("gateway")
    since = L.log_size("gateway")
    L.spawn("gateway", [PY, "-m", "argogw.main", "--dev"], {"ARGONAUTS_DEV": "1", "PYTHONUNBUFFERED": "1",
                                                            **(extra_env or {})})
    return L.wait_log("gateway", "connected to tls://", 45, since)


def _need_running(R: L.Results) -> bool:
    ok = all(L.pid_of(f"sim-{s}") for s in ("site1", "site2", "site3"))
    return R.check(ok, "3 simulated nodes running", "" if ok else "run: python scripts/demo.py start && python scripts/demo.py sim")


# ============================================================================= neo4j
def scen_neo4j(a, R: L.Results) -> None:
    if not (_need_running(R) and L.pid_of("gateway")):
        return
    from argogw.graph import Neo4jGraph
    obs = L.Observer()
    mark = obs.mark()
    r = L.docker("kill", "argonauts-neo4j-1")
    R.check(r.returncode == 0, "Neo4j container KILLED mid-run", "docker kill argonauts-neo4j-1")
    t0 = time.time()
    closed = _batches_closed(obs, mark, 2, 200)
    st = {d["batch"]: d for d in closed}
    pending = L.db_query("SELECT COUNT(*) AS n FROM outbox WHERE done_at IS NULL AND kind LIKE 'neo4j%'")[0]["n"]
    anchored = sum(1 for d in st.values() if d.get("state") == "anchored")
    R.check(bool(closed) and pending > 0, "gateway kept going without Neo4j",
            f"{len(st)} batches closed in {time.time() - t0:.0f} s ({anchored} already on Hedera), "
            f"{pending} Neo4j writes held in the outbox")
    r = L.compose("up", "-d", "--wait", "neo4j")
    R.check(r.returncode == 0, "Neo4j started again", L.container_health("neo4j"))
    t1 = time.time()
    while time.time() - t1 < 180:
        if not L.db_query("SELECT 1 FROM outbox WHERE done_at IS NULL AND kind LIKE 'neo4j%' AND next_at < ?",
                          (time.time() + 3600,)):
            break
        time.sleep(3)
    left = L.db_query("SELECT COUNT(*) AS n FROM outbox WHERE done_at IS NULL AND kind LIKE 'neo4j%'")[0]["n"]
    R.check(left == 0, "outbox drained into Neo4j", f"{time.time() - t1:.0f} s after restart" if not left else f"{left} left")
    time.sleep(4)   # the batches closing right now may still be in flight
    g = Neo4jGraph(L.ENV["NEO4J_URI"], L.ENV.get("NEO4J_USER", "neo4j"), L.ENV.get("NEO4J_PASSWORD", ""))
    try:
        nb = {r["id"] for r in g.driver.execute_query("MATCH (b:Batch) RETURN b.id AS id").records}
        nr = {r["id"] for r in g.driver.execute_query("MATCH (:Batch)-[:CONTAINS]->(r:Record) RETURN r.id AS id").records}
        ns = {r["id"] for r in g.driver.execute_query("MATCH (s) WHERE s:Settlement OR s:SimSettlement RETURN s.id AS id").records}
    finally:
        g.close()
    sb = {r["batch_id"] for r in L.db_query("SELECT batch_id FROM batches")}
    rec_batch = {f"{r['machine']}:{r['period_start']}": r["batch_id"]
                 for r in L.db_query("SELECT machine, period_start, batch_id FROM records")}
    ss = {r["id"] for r in L.db_query("SELECT id FROM settlements")}
    # a batch closing right now may legitimately still be queued: those are not "lost"
    queued = {r["ref"] for r in L.db_query("SELECT ref FROM outbox WHERE done_at IS NULL AND kind LIKE 'neo4j%'")}
    sr = set(rec_batch)
    miss = (sb - nb - queued) | {r for r in sr - nr if rec_batch[r] not in queued} | (ss - ns - queued)
    R.check(not miss, "NOTHING LOST: every SQLite batch, record and settlement is in Neo4j",
            f"{len(sb)} batches, {len(sr)} records, {len(ss)} settlements" + (f"; missing {sorted(miss)[:5]}" if miss else ""))
    obs.close()


# ============================================================================= hedera
def scen_hedera(a, R: L.Results) -> None:
    if not _need_running(R):
        return
    obs = L.Observer()
    mark = obs.mark()
    dead = {"grpc_proxy": DEAD_PROXY, "https_proxy": DEAD_PROXY, "http_proxy": DEAD_PROXY,
            "HTTPS_PROXY": DEAD_PROXY, "HTTP_PROXY": DEAD_PROXY, "no_proxy": "localhost,127.0.0.1,::1",
            "NO_PROXY": "localhost,127.0.0.1,::1", "no_grpc_proxy": "localhost,127.0.0.1"}
    R.check(_restart_gateway(dead), "gateway restarted with Hedera UNREACHABLE",
            "all its HTTP(S)/gRPC traffic goes to a dead proxy; NATS and Neo4j are local")
    t0 = time.time()
    closed = _batches_closed(obs, mark, 2, 200)
    st = {d["batch"]: d for d in closed}
    queued = {b for b, d in st.items() if d.get("state") in ("pending", "retrying")}
    recs = obs.find(lambda s, d: s.endswith(".record"), mark)
    neo = bool(queued) and _in_neo4j(queued) >= queued
    R.check(len(queued) >= 4, "roots QUEUED while Hedera is down",
            f"{len(queued)} batches retrying after {time.time() - t0:.0f} s: {', '.join(sorted(queued))}")
    R.check(bool(recs) and neo, "records, Neo4j, NATS kept working",
            f"{len(recs)} records published, batches written to Neo4j: {neo}")
    err = [ln for ln in L.log_tail("gateway", 200) if "hedera_" in ln and "failed" in ln][-1:]
    if err:
        R.info("gateway log: " + err[0].split("argogw.outbox: ")[-1][:150])
    mark2 = obs.mark()
    R.check(_restart_gateway(), "Hedera reachable again (gateway restarted normally; outbox kept in SQLite)")
    done = _wait_anchored(obs, queued, mark2, 180)
    R.check(set(done) >= queued, "queue drained", f"{len(done)}/{len(queued)} anchored")
    _mirror_check(R, done)
    obs.close()


# ============================================================================= internet
def _sh(*args: str, timeout: float = 600) -> subprocess.CompletedProcess:
    return L.docker(*args, timeout=timeout)


def _backup(src: Path, dst: Path) -> None:
    s = sqlite3.connect(str(src), timeout=30)
    d = sqlite3.connect(str(dst))
    s.backup(d)
    d.close()
    s.close()


def scen_internet(a, R: L.Results) -> None:
    if not _need_running(R):
        return
    root_wsl = L.wsl_path(L.ROOT)
    state_wsl = L.wsl_path(L.STATE)
    t = time.time()
    r = L.docker("build", "-q", "-f", f"{root_wsl}/gateway/Dockerfile", "-t", IMAGE, root_wsl, timeout=900)
    if not R.check(r.returncode == 0, "gateway image built", f"{time.time() - t:.0f} s" if r.returncode == 0 else r.stderr[-300:]):
        return
    obs = L.Observer()
    # hand the gateway's database over to the container (host gateway stopped first)
    L.kill("gateway")
    export = L.STATE / "gw-export.db"
    export.unlink(missing_ok=True)
    _backup(L.gateway_db(), export)
    for args in (("rm", "-f", CTR), ("volume", "rm", "-f", VOL)):
        _sh(*args)
    _sh("network", "create", "--internal", NET)
    for svc, alias in (("nats", "nats"), ("neo4j", "neo4j")):
        _sh("network", "connect", "--alias", alias, NET, f"argonauts-{svc}-1")
    _sh("volume", "create", VOL)
    r = _sh("run", "--rm", "--user", "0", "--entrypoint", "sh", "-v", f"{VOL}:/data", "-v", f"{state_wsl}:/src:ro", IMAGE,
            "-c", "cp /src/gw-export.db /data/argonauts.db && chown -R 10001 /data")
    R.check(r.returncode == 0, "database handed to the container", "")
    run = ["run", "-d", "--name", CTR, "--network", NET, "--env-file", f"{root_wsl}/infra/.env",
           "-e", "NATS_URL=tls://nats:4222", "-e", "NATS_CA=/certs/ca.pem", "-e", "NEO4J_URI=bolt://neo4j:7687",
           "-e", "GATEWAY_DB=/data/argonauts.db", "-e", "ARGONAUTS_DEV=1",
           "-e", "SITE_JSON=contract/site.example.json", "-e", "DEVICES_JSON=security/devices.json",
           "-v", f"{root_wsl}/infra/nats/certs/ca.pem:/certs/ca.pem:ro", "-v", f"{root_wsl}/contract:/app/contract:ro",
           "-v", f"{root_wsl}/security/devices.json:/app/security/devices.json:ro", "-v", f"{VOL}:/data",
           IMAGE, "python", "-m", "argogw.main", "--dev"]
    mark = obs.mark()
    r = _sh(*run)
    if not R.check(r.returncode == 0, "gateway container started on an INTERNAL network only", r.stderr[-200:]):
        return
    probe = ("import socket\ntry:\n    socket.create_connection(('testnet.mirrornode.hedera.com', 443), 5)\n"
             "    print('ONLINE')\nexcept OSError as e:\n    print('OFFLINE', type(e).__name__)\n")
    time.sleep(8)
    r = _sh("exec", CTR, "python", "-c", probe)
    R.check("OFFLINE" in r.stdout, "no internet inside (DNS/route to Hedera fail)", r.stdout.strip())
    t0 = time.time()
    closed = _batches_closed(obs, mark, 2, 220)
    st = {d["batch"]: d for d in closed}
    queued = {b for b, d in st.items() if d.get("state") in ("pending", "retrying")}
    recs = obs.find(lambda s, d: s.endswith(".record"), mark)
    status = obs.find(lambda s, d: s.endswith(".status") and isinstance(d, dict) and "online" in d, mark)
    neo = bool(queued) and _in_neo4j(queued) >= queued
    R.check(len(queued) >= 4, "roots QUEUED, internet down",
            f"{len(queued)} batches retrying after {time.time() - t0:.0f} s")
    R.check(bool(recs) and neo and bool(status), "ingest, records, local Neo4j, NATS status all working offline",
            f"{len(recs)} records, {len(status)} status messages, Neo4j written: {neo}")
    mark2 = obs.mark()
    r = _sh("network", "connect", "bridge", CTR)
    R.check(r.returncode == 0, "internet back (container connected at runtime, no restart)", "")
    done = _wait_anchored(obs, queued, mark2, 240)
    R.check(set(done) >= queued, "queue drained without a restart", f"{len(done)}/{len(queued)} anchored")
    _mirror_check(R, done)
    # hand the database back to the host gateway (the proof chain continues there)
    _sh("stop", "-t", "15", CTR)
    back = L.STATE / "gw-back.db"
    back.unlink(missing_ok=True)
    py = ("import sqlite3; s=sqlite3.connect('/data/argonauts.db'); d=sqlite3.connect('/dst/gw-back.db'); "
          "s.backup(d); d.close(); s.close()")
    r = _sh("run", "--rm", "--user", "0", "-v", f"{VOL}:/data", "-v", f"{state_wsl}:/dst", IMAGE, "python", "-c", py)
    if R.check(r.returncode == 0 and back.exists(), "database handed back to the host gateway", ""):
        db = L.gateway_db()
        for suffix in ("-wal", "-shm"):
            Path(str(db) + suffix).unlink(missing_ok=True)
        _backup(back, db)
    for args in (("rm", "-f", CTR), ("network", "disconnect", NET, "argonauts-nats-1"),
                 ("network", "disconnect", NET, "argonauts-neo4j-1"), ("network", "rm", NET), ("volume", "rm", "-f", VOL)):
        _sh(*args)
    R.check(_restart_gateway(), "host gateway running again", "")
    obs.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("scenario", choices=["neo4j", "hedera", "internet"])
    a = ap.parse_args(argv)
    R = L.Results()
    t = time.time()
    {"neo4j": scen_neo4j, "hedera": scen_hedera, "internet": scen_internet}[a.scenario](a, R)
    print(f"{'PASS' if R.ok else 'FAIL'}  {a.scenario} ({time.time() - t:.0f} s)", flush=True)
    return 0 if R.ok else 1


if __name__ == "__main__":
    sys.exit(main())
