#!/usr/bin/env python3
"""ARGONAUTS Makeathon demo runner: one command per demo, each ends with PASS/FAIL lines.

    python scripts/demo.py start        # NATS + Neo4j (Docker in WSL) + gateway (dev mode: 1-min periods)
    python scripts/demo.py sim          # the 3 simulated nodes -> first anchored batch + HashScan link
    python scripts/demo.py tamper       # forged / altered / replayed packets rejected; edited DB row detected
    python scripts/demo.py overclaim    # site1 over-claims the pipe heat -> settlement MISMATCH, flagged
    python scripts/demo.py netcut       # node 2 goes away and comes back: offline/online, no seq lost
    python scripts/demo.py divergence   # the twin drifts -> twin_divergence raised, then cleared
    python scripts/demo.py badconfig    # invalid site.json (chiller needs 75 degC) -> rejected with reason
    python scripts/demo.py status       # what is running, last proofs, outbox, devices
    python scripts/demo.py stop [--stack]   # stop sims + gateway (+ NATS/Neo4j containers)
    python scripts/demo.py all          # dry run: every step above in order, with timings

Options: start --native-nats (NATS as a Windows process: needed for real ESP32s on the
WiFi unless WSL mirrored networking is on, see docs/run.md); sim --nodes site3 (only the
twin, when the real boards are on). Logs: gateway/data/demo/*.log. Guide:
docs/demo-checklist.md.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import demolib as L  # noqa: E402

L.ensure_venv()
PY = str(L.VENV_PY if L.VENV_PY.exists() else sys.executable)
SITES = ("site1", "site2", "site3")
DEV_ENV = {"ARGONAUTS_DEV": "1", "PYTHONUNBUFFERED": "1"}
DEV_PERIOD_S = 60          # gateway --dev


def _gateway_cmd() -> list[str]:
    return [PY, "-m", "argogw.main", "--dev"]


# ============================================================================= start
def cmd_start(a, R: L.Results) -> None:
    docker = L.wsl_docker_available()
    if docker:
        L.ensure_wsl_keepalive()
        services = ["neo4j"] if a.native_nats else ["nats", "neo4j"]
        if a.native_nats:
            L.compose("stop", "nats")
        elif L.native_nats_pid():        # same ports: the container replaces the native process
            if not L.kill("nats-native"):
                subprocess.run(["taskkill", "/PID", str(L.native_nats_pid()), "/F"], capture_output=True)
            time.sleep(1)
        r = L.compose("up", "-d", "--wait", *services)
        R.check(r.returncode == 0, "docker compose up (WSL)",
                ", ".join(f"{s} {L.container_health(s)}" for s in services) if r.returncode == 0
                else (r.stderr or r.stdout).strip().splitlines()[-1:])
    else:
        R.check(False, "docker", "Docker not reachable in WSL: NATS falls back to the native binary, no local Neo4j")
    if a.native_nats or not docker:
        if L.native_nats_pid() is None and L.NATIVE_NATS.exists():
            n = L.NATIVE_NATS.parent
            L.spawn("nats-native", [str(L.NATIVE_NATS), "-c", "nats.conf", "-sd", str(n / "jetstream")],
                    cwd=L.ROOT / "infra" / "nats")
            time.sleep(2)
        R.check(L.native_nats_pid() is not None, "native NATS process", str(L.NATIVE_NATS))

    try:
        obs = L.Observer()
        obs.close()
        R.check(True, "NATS TLS login (dashboard user, read-only)", L.ENV.get("NATS_URL", ""))
    except ConnectionError as e:
        R.check(False, "NATS TLS login", str(e))
    mqtt_host = L.ENV.get("NATS_MQTT_HOST", "localhost")
    R.check(L.tls_port_ok(mqtt_host, int(L.ENV.get("NATS_MQTT_PORT", "8883"))), "MQTT over TLS (ESP32 port)",
            f"{mqtt_host}:8883, certificate verified against infra/nats/certs/ca.pem")

    uri = L.ENV.get("NEO4J_URI", "bolt://localhost:7687")
    try:
        from argogw.graph import Neo4jGraph
        g = Neo4jGraph(uri, L.ENV.get("NEO4J_USER", "neo4j"), L.ENV.get("NEO4J_PASSWORD", ""))
        for _ in range(20):
            try:
                g.init_schema()
                break
            except Exception:  # noqa: BLE001 - still starting
                time.sleep(3)
        g.init_schema()
        g.close()
        R.check(True, "Neo4j reachable, constraints + indexes", f"{uri.split('://')[0]}://... "
                + ("(AuraDB)" if uri.startswith("neo4j+s") else "(local)"))
    except Exception as e:  # noqa: BLE001
        R.check(False, "Neo4j", f"{type(e).__name__}: {str(e)[:120]} (records wait in the outbox)")

    if L.ENV.get("HEDERA_OPERATOR_ID") and L.ENV.get("HEDERA_TOPIC_ID"):
        up = L.mirror_reachable()
        R.check(up, "Hedera testnet mirror node", L.hashscan_topic() if up else
                "unreachable: roots will queue and anchor later with their original period")
    else:
        R.check(False, "Hedera", "not configured in infra/.env")

    if L.pid_of("gateway"):
        R.check(True, "gateway already running", f"pid {L.pid_of('gateway')}")
    else:
        since = L.log_size("gateway")
        L.spawn("gateway", _gateway_cmd(), DEV_ENV)
        ok = L.wait_log("gateway", "connected to tls://", 45, since)
        R.check(ok, "gateway started (dev mode, 1-minute periods)",
                f"pid {L.pid_of('gateway')}, log gateway/data/demo/gateway.log" if ok else " | ".join(L.log_tail("gateway", 3)))


# ============================================================================= sim
def _start_sim(site: str) -> int:
    return L.spawn(f"sim-{site}", [PY, "security/tools/sim_nodes.py", "--nodes", site, "--control", str(L.CONTROL)],
                   DEV_ENV)


def _wait_anchored(obs: L.Observer, since: int, timeout: float, R: L.Results, what: str,
                   min_start: int = 0) -> dict | None:
    """First batch anchored after `since` whose period starts at or after `min_start` (so a
    batch of data left from an earlier run, closed at gateway start, does not count)."""
    m = obs.wait(lambda s, d: s.endswith("proof.status") and isinstance(d, dict) and d.get("kind") == "batch"
                 and d.get("state") == "anchored" and d.get("hedera")
                 and int(d["batch"].split(":")[1]) >= min_start, timeout, since)
    if m is None:
        R.check(False, what, f"no batch anchored within {timeout:.0f} s (python scripts/demo.py status)")
        return None
    d = m[2]
    R.check(True, what, f"{d['batch']} root {d['root'][:16]}... n={d['n']} Hedera seq {d['hedera']['seq']}")
    R.info(L.hashscan_message(d["hedera"]["topic"], d["hedera"]["seq"]))
    return d


def cmd_sim(a, R: L.Results) -> None:
    sites = a.nodes.split(",") if a.nodes else list(SITES)
    L.control(overclaim=0, twin_offset=0, stop=[])
    obs = L.Observer()
    mark = obs.mark()
    first_period = int(time.time()) // DEV_PERIOD_S * DEV_PERIOD_S   # the batch must hold THIS run's data
    for s in sites:
        if L.pid_of(f"sim-{s}"):
            R.info(f"{s} already running (pid {L.pid_of(f'sim-{s}')})")
        else:
            _start_sim(s)
    machines = {m: i for m, i in _machines().items() if i["site"] in sites}
    deadline = time.time() + 30
    online: set[str] = set()
    while time.time() < deadline and online != set(machines):
        for _, s, d in obs.find(lambda s, d: s.endswith(".status") and isinstance(d, dict) and d.get("online"), mark):
            online.add(d["machine"])
        time.sleep(0.5)
    R.check(online >= set(machines), f"{len(machines)} machines online ({', '.join(sites)})",
            "" if online >= set(machines) else f"missing {sorted(set(machines) - online)}")
    if any(s in ("site1", "site2") for s in sites):
        _wait_anchored(obs, mark, 150, R, "first period closed, Merkle root anchored on Hedera", first_period)
    obs.close()


def _machines() -> dict:
    from argosec.siteconfig import load_site, machine_index
    return machine_index(load_site(L.ROOT / L.ENV.get("SITE_JSON", "contract/site.example.json")))


# ============================================================================= tamper
def cmd_tamper(a, R: L.Results) -> None:
    from nacl.signing import SigningKey

    from argosec.envelope import sign_envelope

    obs = L.Observer()
    mark = obs.mark()
    m = obs.wait(lambda s, d: s == "argonauts.site1.heater_1.telemetry" and isinstance(d, dict), 15, mark)
    if not R.check(m is not None, "captured a genuine signed packet from esp32-01 (heater_1)"):
        obs.close()
        return
    genuine = m[2]
    b = L.body(genuine)
    cli = L.mqtt_client("esp32-01")
    topic = "argonauts/site1/heater_1/telemetry"
    mark = obs.mark()
    # 1) replay the genuine packet byte for byte
    cli.publish(topic, json.dumps(genuine), qos=1).wait_for_publish(5)
    # 2) change one value after signing (the signature no longer matches the body)
    altered = dict(genuine, body=genuine["body"].replace('"P_heater":', '"P_heater":9', 1))
    cli.publish(topic, json.dumps(altered), qos=1).wait_for_publish(5)
    # 3) a forged packet: valid format, signed with a key that is not esp32-01's
    forged_body = json.dumps({**b, "seq": b["seq"] + 1_000_000, "values": {"P_heater": 999.0}}, separators=(",", ":"))
    forged = sign_envelope(forged_body, "esp32-01", SigningKey.generate())
    cli.publish(topic, forged, qos=1).wait_for_publish(5)
    cli.loop_stop()
    cli.disconnect()
    time.sleep(3)
    rej = [d for _, s, d in obs.find(lambda s, d: s.endswith("security.reject"), mark)]
    reasons = [d.get("reason") for d in rej if d.get("kid") == "esp32-01"]
    R.check("replay" in reasons, "replayed packet rejected", "reason=replay (seq already seen)")
    R.check(reasons.count("bad_sig") >= 2, "altered and forged packets rejected",
            f"reason=bad_sig x{reasons.count('bad_sig')} (Ed25519 signature check)")
    obs.close()
    # 4) edit a stored value in a COPY of the database -> Hedera root no longer matches
    if not L.db_query("SELECT 1 FROM batches WHERE state='anchored' LIMIT 1"):
        R.check(False, "database tamper check", "no anchored batch yet: run `demo.py sim` and wait 1-2 min")
        return
    since = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - 240))
    r = subprocess.run([PY, "security/verify.py", "--tamper-demo", "--from", since], cwd=L.ROOT,
                       capture_output=True, text=True, timeout=300)
    changed = next((ln for ln in r.stdout.splitlines() if ln.startswith("changed ")), "")
    R.check(r.returncode == 0 and "DEMO PASSED" in r.stdout,
            "edited value in a DB copy detected against the Hedera root", changed or r.stdout.strip()[-200:])


# ============================================================================= overclaim
def _settlement_alert(obs, mark, timeout):
    return obs.wait(lambda s, d: s.endswith(".alert") and isinstance(d, dict) and d.get("type") == "settlement_mismatch"
                    and d.get("settlement_type") == "settlement",
                    timeout, mark)


def cmd_overclaim(a, R: L.Results) -> None:
    obs = L.Observer()
    mark = obs.mark()
    L.control(overclaim=a.pct)
    R.info(f"site1's pipe outlet meter now claims +{a.pct:g} % (waiting for the period to close, <= 2 min)")
    m = _settlement_alert(obs, mark, 150)
    L.control(overclaim=0)
    if not R.check(m is not None, "settlement MISMATCH on pipe_12", "" if m else "no settlement_mismatch alert in 150 s"):
        obs.close()
        return
    d = m[2]
    R.info(f"{d.get('settlement')}: sent {d.get('e_sent_kwh')} kWh, received {d.get('e_received_kwh')} kWh, "
           f"loss {d.get('loss_pct')} % -> {d.get('reason')}")
    st = obs.wait(lambda s, x: s.endswith("proof.status") and isinstance(x, dict) and x.get("kind") == "settlement"
                  and x.get("id") == d.get("settlement"), 20, mark)
    R.check(st is not None and st[2].get("state") == "flagged", "mismatch flagged, NOT anchored as a settlement",
            f"state={st[2].get('state') if st else '?'}")
    R.info("over-claim switched off again: the next period settles ok")
    obs.close()


# ============================================================================= netcut
def cmd_netcut(a, R: L.Results) -> None:
    site = a.site
    kid = {"site1": "esp32-01", "site2": "esp32-02", "site3": "esp32-03"}[site]
    machines = sorted(m for m, i in _machines().items() if i["site"] == site)
    if not L.pid_of(f"sim-{site}"):
        R.check(False, f"{site} simulated node running", "start it first: python scripts/demo.py sim")
        return
    obs = L.Observer()

    def seqs(since):
        return [L.body(d)["seq"] for _, s, d in obs.find(
            lambda s, d: s.startswith(f"argonauts.{site}.") and (s.endswith(".telemetry") or s.endswith(".heartbeat"))
            and isinstance(d, dict) and L.body(d) and L.body(d).get("device") == kid, since)]
    time.sleep(6)
    t0 = time.time()
    L.control(stop=[site])
    for _ in range(40):
        if not L.pid_of(f"sim-{site}"):
            break
        time.sleep(0.5)
    before = seqs(0)
    R.check(not L.pid_of(f"sim-{site}") and bool(before), f"{site} ({kid}) cut off",
            f"last seq {max(before) if before else '?'} before the cut")
    mark = obs.mark()
    off = obs.wait(lambda s, d: s.endswith(".status") and isinstance(d, dict) and d.get("machine") in machines
                   and d.get("online") is False, 30, mark)
    R.check(off is not None, "gateway shows it OFFLINE", f"after {time.time() - t0:.0f} s (15 s heartbeat timeout)")
    time.sleep(max(0.0, a.down - (time.time() - t0)))
    L.control(stop=[])
    mark = obs.mark()
    _start_sim(site)
    on = obs.wait(lambda s, d: s.endswith(".status") and isinstance(d, dict) and d.get("machine") in machines
                  and d.get("online"), 30, mark)
    time.sleep(6)
    after = seqs(mark)
    rejects = [d for _, s, d in obs.find(lambda s, d: s.endswith("security.reject") and isinstance(d, dict)
                                         and d.get("kid") == kid, mark)]
    R.check(on is not None, "back ONLINE after resync", f"{time.time() - t0:.0f} s after the cut")
    cont = bool(before and after) and min(after) == max(before) + 1
    R.check(cont and not rejects, "sequence numbers continuous, nothing rejected",
            f"{max(before) if before else '?'} -> {min(after) if after else '?'}"
            + (f"; rejects: {[r.get('reason') for r in rejects]}" if rejects else ""))
    obs.close()


# ============================================================================= divergence
def cmd_divergence(a, R: L.Results) -> None:
    if not L.pid_of("sim-site3"):
        R.check(False, "twin (site3) running", "start it first: python scripts/demo.py sim")
        return
    obs = L.Observer()
    mark = obs.mark()
    L.control(twin_offset=a.offset)
    R.info(f"twin model biased by +{a.offset:g} degC on the hot tank")
    up = obs.wait(lambda s, d: s.endswith(".alert") and isinstance(d, dict) and d.get("type") == "twin_divergence"
                  and d.get("state") == "raised", 40, mark)
    if R.check(up is not None, "twin_divergence RAISED", ""):
        d = up[2]
        R.info(f"{d['machine']}.{d['variable']}: twin {d['simulated']} vs measured {d['measured']} "
               f"(threshold {d['threshold']} {d['unit']})")
    mark = obs.mark()
    L.control(twin_offset=0)
    down = obs.wait(lambda s, d: s.endswith(".alert") and isinstance(d, dict) and d.get("type") == "twin_divergence"
                    and d.get("state") == "cleared", 40, mark)
    R.check(down is not None, "twin back in line: divergence CLEARED", "")
    obs.close()


# ============================================================================= badconfig
def cmd_badconfig(a, R: L.Results) -> None:
    path = a.file or "contract/site.invalid.example.json"
    r = subprocess.run([PY, "-m", "argogw.config_check", path], cwd=L.ROOT, capture_output=True, text=True, timeout=120)
    reasons = [ln.strip()[2:] for ln in r.stdout.splitlines() if ln.strip().startswith("x ")]
    R.check(r.returncode == 1 and bool(reasons) and "nothing anchored" in r.stdout,
            f"{path} REJECTED by the type-check, nothing anchored", "")
    for x in reasons:
        R.info(x)


# ============================================================================= status
def cmd_status(a, R: L.Results) -> None:
    now = time.time()
    for name in ("gateway", *(f"sim-{s}" for s in SITES)):
        pid = L.pid_of(name)
        print(f"{'up  ' if pid else 'down'}  {name:10} {f'pid {pid}' if pid else ''}")
    if L.wsl_docker_available():
        print(f"      containers: nats {L.container_health('nats')}, neo4j {L.container_health('neo4j')}")
    nat = L.native_nats_pid()
    if nat:
        print(f"      native nats-server pid {nat}")
    rows = L.db_query("SELECT machine, MAX(rx_ts) AS last, COUNT(*) AS n FROM readings GROUP BY machine")
    fresh = {r["machine"]: now - r["last"] / 1000 for r in rows}
    idx = _machines()
    online = [m for m in idx if fresh.get(m, 1e9) < 15]
    silent = [m for m in idx if m not in online]
    R.check(bool(online) or not any(L.pid_of(f"sim-{s}") for s in SITES),
            f"{len(online)}/{len(idx)} machines sent data in the last 15 s", f"silent: {', '.join(silent)}" if silent else "")
    for site in ("site1", "site2"):
        b = L.db_query("SELECT * FROM batches WHERE site=? ORDER BY period_start DESC LIMIT 1", (site,))
        if b:
            b = b[0]
            print(f"      {site} last batch {b['batch_id']} {b['state']} n={b['n']}"
                  + (f" Hedera seq {b['hedera_seq']}" if b["hedera_seq"] else ""))
            if b["hedera_seq"] and a.links:
                print(f"        {L.hashscan_message(b['hedera_topic'], b['hedera_seq'], 5)}")
    s = L.db_query("SELECT * FROM settlements WHERE type='settlement' ORDER BY period_start DESC LIMIT 1")
    if s:
        print(f"      pipe_12 last settlement {s[0]['id']} {s[0]['status']} ({s[0]['state']})")
    pend = L.db_query("SELECT kind, COUNT(*) AS n, MAX(attempts) AS att, MAX(last_error) AS err FROM outbox "
                      "WHERE done_at IS NULL GROUP BY kind")
    R.check(all(p["att"] == 0 for p in pend), "outbox", "empty" if not pend else
            "; ".join(f"{p['kind']} x{p['n']}" + (f" (failing: {(p['err'] or '')[:60]})" if p["att"] else "") for p in pend))
    try:
        from argogw.graph import Neo4jGraph
        g = Neo4jGraph(L.ENV.get("NEO4J_URI", ""), L.ENV.get("NEO4J_USER", "neo4j"), L.ENV.get("NEO4J_PASSWORD", ""))
        c = g.counts()
        g.close()
        R.check(True, "Neo4j", ", ".join(f"{k} {c.get(k, 0)}" for k in
                                         ("Site", "Machine", "Record", "Batch", "HederaReceipt", "Settlement")))
    except Exception as e:  # noqa: BLE001
        R.check(False, "Neo4j", f"{type(e).__name__}: {str(e)[:100]}")
    print(f"      Hedera topic: {L.hashscan_topic()}")


# ============================================================================= stop / all
def cmd_stop(a, R: L.Results) -> None:
    L.control(stop=list(SITES))
    for _ in range(30):
        if not any(L.pid_of(f"sim-{s}") for s in SITES):
            break
        time.sleep(0.5)
    for s in SITES:
        L.kill(f"sim-{s}")
    L.control(stop=[])
    L.kill("gateway")
    R.check(not L.pid_of("gateway") and not any(L.pid_of(f"sim-{s}") for s in SITES), "simulated nodes and gateway stopped")
    if a.stack:
        r = L.compose("stop")
        L.kill("wsl-keepalive")
        L.kill("nats-native")
        R.check(r.returncode == 0, "NATS + Neo4j containers stopped (data kept in Docker volumes)")


STEPS = ["start", "sim", "tamper", "overclaim", "netcut", "divergence", "badconfig", "status"]


def cmd_all(a, R: L.Results) -> None:
    times = []
    for step in STEPS:
        print(f"\n=== {step} ===", flush=True)
        t = time.time()
        sub = Results_for(step, a)
        times.append((step, time.time() - t, sub.ok))
        R.rows += sub.rows
    print("\n=== timings ===")
    for step, dt, ok in times:
        print(f"{'PASS' if ok else 'FAIL'}  {step:11} {dt:6.1f} s")


def Results_for(step: str, a) -> L.Results:
    sub = L.Results()
    defaults = dict(native_nats=a.native_nats, nodes=None, pct=30.0, site="site2", down=20.0, offset=4.0,
                    file=None, links=False, stack=False)
    COMMANDS[step](argparse.Namespace(**defaults), sub)
    return sub


COMMANDS = {"start": cmd_start, "sim": cmd_sim, "tamper": cmd_tamper, "overclaim": cmd_overclaim,
            "netcut": cmd_netcut, "divergence": cmd_divergence, "badconfig": cmd_badconfig,
            "status": cmd_status, "stop": cmd_stop, "all": cmd_all}


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("start")
    p.add_argument("--native-nats", action="store_true", help="NATS as a Windows process (real ESP32s on the WiFi)")
    sp.add_parser("sim").add_argument("--nodes", help="comma list of sites (default site1,site2,site3)")
    sp.add_parser("tamper")
    sp.add_parser("overclaim").add_argument("--pct", type=float, default=30.0)
    p = sp.add_parser("netcut")
    p.add_argument("--site", default="site2", choices=SITES)
    p.add_argument("--down", type=float, default=20.0, help="seconds the node stays away (>= 15 to show offline)")
    sp.add_parser("divergence").add_argument("--offset", type=float, default=4.0)
    sp.add_parser("badconfig").add_argument("--file")
    sp.add_parser("status").add_argument("--links", action="store_true", help="look up HashScan links (mirror node)")
    sp.add_parser("stop").add_argument("--stack", action="store_true", help="also stop the NATS/Neo4j containers")
    sp.add_parser("all").add_argument("--native-nats", action="store_true")
    return ap


def main(argv=None) -> int:
    a = build_parser().parse_args(argv)
    R = L.Results()
    t = time.time()
    COMMANDS[a.cmd](a, R)
    print(f"{'PASS' if R.ok else 'FAIL'}  {a.cmd} ({time.time() - t:.0f} s)", flush=True)
    return 0 if R.ok else 1


if __name__ == "__main__":
    sys.exit(main())
