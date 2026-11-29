#!/usr/bin/env python3
"""ARGONAUTS Makeathon demo runner: one command per demo, each ends with PASS/FAIL lines.

    python scripts/demo.py start        # NATS + Neo4j (Docker in WSL) + gateway (dev mode: 1-min periods)
                                        #   + setpoint keeper + stand-in planner (demo plan) + OPC UA server (aas/)
    python scripts/demo.py sim          # the 3 simulated nodes -> first anchored batch + HashScan link
    python scripts/demo.py aas          # contract check, demo 5 (75 degC chiller rejected), AAS JSON built
    python scripts/demo.py opcua        # what Ons's OPC UA server shows: live v4 values, proofs, settlements
    python scripts/demo.py tamper       # forged / altered / replayed packets rejected; edited DB row detected
    python scripts/demo.py overclaim    # site1 over-claims the pipe heat -> settlement MISMATCH, flagged
    python scripts/demo.py netcut       # node 2 off the network 75 s: offline, STM32 local_fallback,
                                        #   back online -> remote, no seq lost
    python scripts/demo.py divergence   # the twin jumps +4 degC -> twin_divergence raised, then cleared
    python scripts/demo.py drift        # the twin drifts +1.2 degC (under the 2 degC threshold) -> twin_drift
                                        #   (CUSUM) raised after ~1.5 min, no divergence; then cleared
    python scripts/demo.py badconfig    # invalid site.json (chiller needs 75 degC) -> rejected with reason
    python scripts/demo.py status       # what is running, last proofs, outbox, devices
    python scripts/demo.py dashboard [start|stop]   # the web dashboard (http://localhost:8080), also started by start
    python scripts/demo.py stop [--stack]   # stop sims + gateway (+ NATS/Neo4j containers)
    python scripts/demo.py all          # dry run: every step above in order, with timings

Options: start --native-nats (NATS as a Windows process: needed for real ESP32s on the
WiFi unless WSL mirrored networking is on, see docs/run.md); start --planner
standin|edge_ai|none (stand-in fixed plan, Mhamdi's MPC in edge_ai/, or none: an external
planner sends the setpoint requests; --forecaster persistence|gru overrides
edge_ai/settings/planner.json); start/sim --real site1,site2 (those sites are real boards:
not simulated; sim refuses to simulate a site whose kid is already sending); start
--no-opcua (no OPC UA server); start --no-dashboard; sim --nodes site3 (only the twin, when
the real boards are on). Logs: gateway/data/demo/*.log. Guide: docs/demo-checklist.md.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import demolib as L  # noqa: E402

L.ensure_venv()
PY = str(L.VENV_PY if L.VENV_PY.exists() else sys.executable)
SITES = ("site1", "site2", "site3")
REAL_SITES = ("site1", "site2")
KID = {"site1": "esp32-01", "site2": "esp32-02", "site3": "esp32-03"}
SERVICES = ("gateway", "keeper", "planner", "opcua", "sim", "dashboard")
DEV_ENV = {"ARGONAUTS_DEV": "1", "PYTHONUNBUFFERED": "1"}
DEV_PERIOD_S = 60          # gateway --dev
EDGE_AI_WAIT_S = 150       # edge_ai planner: 30 s warm-up + 3 MILP solves before its first requests
OPCUA_ENDPOINT = "opc.tcp://0.0.0.0:4840/argonauts"     # UAExpert: opc.tcp://<laptop>:4840/argonauts
DASH_PORT = int(os.environ.get("ARGONAUTS_DASH_PORT", "8080"))
DASH_URL = f"http://localhost:{DASH_PORT}"
EVENTS = L.STATE / "events.jsonl"      # demo steps + offline results, read by the dashboard


def _event(kind: str, **kw) -> None:
    """One line in gateway/data/demo/events.jsonl: what the dashboard cannot see on NATS
    (badconfig and the tamper check on a DB copy are offline) and which demo is running."""
    L.STATE.mkdir(parents=True, exist_ok=True)
    with EVENTS.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": int(time.time() * 1000), "kind": kind, **kw}, separators=(",", ":")) + "\n")


def _gateway_cmd() -> list[str]:
    return [PY, "-m", "argogw.main", "--dev"]


# ============================================================================= start
START_FILE = L.STATE / "start.time"


def _wait_ready(R: L.Results, timeout: float = EDGE_AI_WAIT_S + 30) -> None:
    """READY = the planner's first plan accepted by the keeper and every real board in remote.
    Prints how long it took since `start`."""
    try:
        t0 = float(START_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        t0 = time.time()
    if _planner_kind() == "none":
        R.info("no planner: READY when an external planner's setpoints arrive (demo.py status)")
        return
    real = [s for s in REAL_SITES if s in _sim_sites() or _kid_sending(KID[s])]
    obs = L.Observer(("argonauts.*.*.heartbeat",))
    deadline, ok, m = time.time() + timeout, False, {}
    while time.time() < deadline:
        accepted = any("accepted" in x for x in L.log_tail("planner", 400))
        m = _modes(obs, 0, real)
        if accepted and real and set(m) == set(real) and set(m.values()) == {"remote"}:
            ok = True
            break
        time.sleep(1)
    obs.close()
    R.check(ok, f"READY in {time.time() - t0:.0f} s since start ({_planner_kind()} plan accepted, "
                f"{', '.join(real) or 'no board'} remote)",
            "" if ok else f"modes {m or 'none'}; planner log: " + " | ".join(L.log_tail("planner", 2)))


def cmd_start(a, R: L.Results) -> None:
    L.STATE.mkdir(parents=True, exist_ok=True)
    if not L.pid_of("gateway"):
        START_FILE.write_text(str(time.time()), encoding="utf-8")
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

    if L.pid_of("keeper"):
        R.check(True, "setpoint keeper already running", f"pid {L.pid_of('keeper')}")
    else:
        since = L.log_size("keeper")
        L.spawn("keeper", [PY, "-m", "argogw.keeper"], DEV_ENV)
        ok = L.wait_log("keeper", "keeper connected to", 30, since)
        R.check(ok, "setpoint keeper started (controller user: 10 s keep-alive, stale after 15 min)",
                f"pid {L.pid_of('keeper')}" if ok else " | ".join(L.log_tail("keeper", 3)))
    _save_real(getattr(a, "real", None))
    kind = _planner_choice(a)
    if kind == "none":
        R.info("no planner started: the boards stay boot_safe until a planner sends setpoint_request")
    elif L.pid_of("planner"):
        R.check(True, "planner already running", f"pid {L.pid_of('planner')} ({_planner_kind()})")
    elif kind == "edge_ai":
        _start_edge_ai(R, getattr(a, "forecaster", None))
    else:
        since = L.log_size("planner")
        L.spawn("planner", [PY, "scripts/demo_planner.py"], DEV_ENV)
        (L.STATE / "planner.kind").write_text("stand-in", encoding="utf-8")
        ok = L.wait_log("planner", "pump_2", 30, since) and "REJECTED" not in "".join(L.log_tail("planner", 4))
        R.check(ok, "stand-in planner: demo plan accepted by the keeper (planner user)",
                "heater 0.72, pumps 0.6, Peltier 0.2, every 5 min" if ok else " | ".join(L.log_tail("planner", 4)))
    if not getattr(a, "no_opcua", False):
        _start_opcua(R)
    if not getattr(a, "no_dashboard", False):
        _start_dashboard(R)
    _event("start", detail=f"planner {kind}")
    if L.pid_of("sim") or L.pid_of("vboard"):
        _wait_ready(R)
    elif _kid_sending(KID["site1"]):
        R.info("node 1 is on; the planner needs every site: next `python scripts/demo.py hil` (it waits for READY)")
    else:
        R.info("no board sending yet: READY is printed by `demo.py sim` (or once the real boards send: demo.py status)")


def _start_opcua(R: L.Results) -> None:
    """Ons's read-only OPC UA server (aas/), on the verified feed as NATS user aas."""
    if L.pid_of("opcua"):
        R.check(True, "OPC UA server already running", f"pid {L.pid_of('opcua')}")
        return
    ca = Path(L.ENV.get("NATS_CA", "infra/nats/certs/ca.pem"))
    since = L.log_size("opcua")
    L.spawn("opcua", [PY, "-m", "aas", "serve", "--endpoint", OPCUA_ENDPOINT,
                      "--nats", L.ENV.get("NATS_URL", "tls://localhost:4222"),
                      "--nats-ca", str(ca if ca.is_absolute() else L.ROOT / ca),
                      "--nats-env-file", str(L.ROOT / "infra" / ".env")], DEV_ENV)   # a path: never the password
    ok = L.wait_log("opcua", "abonne a", 40, since)
    R.check(ok, "OPC UA server (Ons's aas/, user aas, verified feed only)",
            "opc.tcp://<laptop>:4840/argonauts, log gateway/data/demo/opcua.log" if ok
            else " | ".join(L.log_tail("opcua", 4)))


def _start_dashboard(R: L.Results) -> None:
    """The web dashboard (dashboard/, read-only NATS user dashboard): docs/run.md section 2."""
    if L.pid_of("dashboard"):
        R.check(True, "dashboard already running", f"{DASH_URL}  (pid {L.pid_of('dashboard')})")
        return
    since = L.log_size("dashboard")
    L.spawn("dashboard", [PY, "dashboard/serve.py", "--port", str(DASH_PORT)], DEV_ENV)
    ok = L.wait_log("dashboard", "dashboard on http", 45, since)
    R.check(ok, "dashboard (read-only, NATS user dashboard)",
            f"open {DASH_URL}  (F11: full screen)" if ok else " | ".join(L.log_tail("dashboard", 4)))


def cmd_dashboard(a, R: L.Results) -> None:
    if a.action == "stop":
        L.kill("dashboard")
        R.check(not L.pid_of("dashboard"), "dashboard stopped")
        return
    _start_dashboard(R)


def _edge_ai_root() -> Path | None:
    """Checkout that holds Mhamdi's planner (branch mhamdi/edge-ai, edge_ai/edge_ai/planner.py):
    EDGE_AI_DIR (the checkout or its edge_ai/ folder), this checkout once merged, or any git
    worktree of this repo (git worktree add --detach ../argonauts-edge-ai origin/mhamdi/edge-ai)."""
    cands = [Path(x) for x in (os.environ.get("EDGE_AI_DIR"), L.ENV.get("EDGE_AI_DIR")) if x] + [L.ROOT]
    wt = subprocess.run(["git", "worktree", "list", "--porcelain"], cwd=L.ROOT, capture_output=True, text=True)
    cands += [Path(line[9:]) for line in wt.stdout.splitlines() if line.startswith("worktree ")]
    for c in cands:
        for root in (c, c.parent):
            if (root / "edge_ai" / "edge_ai" / "planner.py").is_file():
                return root.resolve()
    return None


def _planner_choice(a) -> str:
    """standin | edge_ai | none (--no-planner = none; "stand-in" accepted)."""
    if getattr(a, "no_planner", False):
        return "none"
    kind = getattr(a, "planner", None) or "standin"
    return "standin" if kind == "stand-in" else kind


REAL_FILE = L.STATE / "real.sites"     # sites whose real boards send (start/sim --real): never simulated


def _save_real(real: str | None) -> None:
    if real is not None:
        L.STATE.mkdir(parents=True, exist_ok=True)
        REAL_FILE.write_text(",".join(s for s in real.split(",") if s), encoding="utf-8")


def _real_sites(real: str | None = None) -> list[str]:
    if real is not None:
        return [s for s in real.split(",") if s]
    try:
        return [s for s in REAL_FILE.read_text(encoding="utf-8").split(",") if s]
    except OSError:
        return []


def _kid_sending(kid: str, within_s: float = 15.0) -> bool:
    """A board with this kid had a reading accepted in the last `within_s` seconds."""
    rows = L.db_query("SELECT MAX(rx_ts) AS last FROM readings WHERE kid=?", (kid,))
    last = rows[0]["last"] if rows else None
    return bool(last) and time.time() - last / 1000 < within_s


def _start_edge_ai(R: L.Results, forecaster: str | None = None) -> None:
    """Mhamdi's planner instead of the stand-in: same NATS user (planner), same pid/log name
    (stop/status handle it), pointed at THIS checkout's contract, infra/.env and CA."""
    root = _edge_ai_root()
    if root is None:
        R.check(False, "edge_ai planner", "not found: git worktree add --detach ..\\argonauts-edge-ai "
                "origin/mhamdi/edge-ai (or set EDGE_AI_DIR), then pip install -e <it>\\edge_ai")
        return
    own = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    py = str(own) if root != L.ROOT and own.exists() else PY
    cwd = root / "edge_ai"
    probe = subprocess.run([py, "-c", "import cvxpy, scipy, argosec, edge_ai.planner"], cwd=cwd,
                           capture_output=True, text=True)
    if probe.returncode != 0:
        R.check(False, "edge_ai planner", f"{py} cannot import it ({probe.stderr.strip().splitlines()[-1:]}): "
                f"pip install -e {cwd}")
        return
    site = Path(L.ENV.get("SITE_JSON", "contract/site.example.json"))
    ca = Path(L.ENV.get("NATS_CA", "infra/nats/certs/ca.pem"))
    env = {**DEV_ENV, "SITE_JSON": str(site if site.is_absolute() else L.ROOT / site),
           "ARGONAUTS_ENV_FILE": str(L.ROOT / "infra" / ".env"),       # a path: the password is never copied
           "NATS_CA": str(ca if ca.is_absolute() else L.ROOT / ca)}
    # its health alerts (descaling) go on argonauts.<site>.alert when this planner has the option
    # (edge_ai/health.py, Mhamdi's branch) and auth.conf allows it (infra/gen_auth.py: chiller sites)
    alerts = "--publish-alerts" in (cwd / "edge_ai" / "planner.py").read_text(encoding="utf-8", errors="replace")
    since = L.log_size("planner")
    L.spawn("planner", [py, "-m", "edge_ai.planner", *(["--forecaster", forecaster] if forecaster else []),
                        *(["--publish-alerts"] if alerts else [])], env, cwd=cwd)
    (L.STATE / "planner.kind").write_text("edge_ai", encoding="utf-8")
    if not L.pid_of("sim"):         # no telemetry yet: it decides 30 s after the boards come up (demo.py sim)
        ok = L.wait_log("planner", "as planner", 30, since) and bool(L.pid_of("planner"))
        R.check(ok, f"edge_ai planner (Mhamdi's MPC, {root.name}) connected as planner",
                "first plan 30 s after telemetry starts, then every 5 min; log gateway/data/demo/planner.log" if ok
                else " | ".join(L.log_tail("planner", 4)))
        return
    deadline, ok = time.time() + EDGE_AI_WAIT_S, False
    while time.time() < deadline:
        try:
            new = (L.STATE / "planner.log").read_text(encoding="utf-8", errors="replace")[since:]
        except OSError:
            new = ""
        if "REJECTED" in new or "Traceback" in new or not L.pid_of("planner"):
            break
        if "accepted (setpoint_id" in new:
            ok = True
            break
        time.sleep(1)
    R.check(ok, f"edge_ai planner (Mhamdi's MPC, {root.name}): first plan accepted by the keeper",
            f"pid {L.pid_of('planner')}, decides every 5 min, log gateway/data/demo/planner.log" if ok
            else " | ".join(L.log_tail("planner", 4)))


# ============================================================================= sim
def _start_sim(sites: list[str]) -> int:
    """ONE process for all simulated boards: they share one physical rig (pipe, twin)."""
    L.STATE.mkdir(parents=True, exist_ok=True)
    (L.STATE / "sim.nodes").write_text(",".join(sites))
    return L.spawn("sim", [PY, "security/tools/sim_nodes.py", "--nodes", ",".join(sites), "--setpoints", "nats",
                           "--control", str(L.CONTROL)], DEV_ENV)


def _sim_sites() -> list[str]:
    if not L.pid_of("sim"):
        return []
    try:
        return (L.STATE / "sim.nodes").read_text().split(",")
    except OSError:
        return list(SITES)


def _modes(obs: L.Observer, since: int, sites=REAL_SITES) -> dict[str, str]:
    """site -> control mode of the latest heartbeat seen (real boards only)."""
    out = {}
    for _, s, d in obs.find(lambda s, d: s.endswith(".heartbeat") and isinstance(d, dict) and L.body(d), since):
        site = s.split(".")[1]
        if site in sites and "mode" in L.body(d)["values"]:
            out[site] = L.body(d)["values"]["mode"]
    return out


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
    real = _real_sites(getattr(a, "real", None))
    if getattr(a, "real", None) is not None:
        _save_real(a.real)
    sites = [s for s in (a.nodes.split(",") if a.nodes else list(SITES)) if s not in real]
    if real:
        R.info(f"real boards: {', '.join(real)} (not simulated); simulating {', '.join(sites) or 'nothing'}")
    if not L.pid_of("sim"):        # two signers with one kid = replays/rejects: never simulate a live board
        live = [s for s in sites if _kid_sending(KID[s])]
        for s in live:
            R.check(False, f"{s}: {KID[s]} is already sending (a real board?): not simulated", f"use --real {s}")
        sites = [s for s in sites if s not in live]
        if not sites:
            return
    L.control(overclaim=0, twin_offset=0, stop=[], cut=[])
    _event("sim", detail=", ".join(sites))
    obs = L.Observer()
    mark = obs.mark()
    first_period = int(time.time()) // DEV_PERIOD_S * DEV_PERIOD_S   # the batch must hold THIS run's data
    if L.pid_of("sim"):
        R.info(f"simulator already running (pid {L.pid_of('sim')}, {','.join(_sim_sites())})")
        sites = _sim_sites()
    else:
        _start_sim(sites)
    machines = {m: i for m, i in _machines().items() if i["site"] in sites}
    deadline = time.time() + 30
    online: set[str] = set()
    while time.time() < deadline and online != set(machines):
        for _, s, d in obs.find(lambda s, d: s.endswith(".status") and isinstance(d, dict) and d.get("online"), mark):
            online.add(d["machine"])
        time.sleep(0.5)
    R.check(online >= set(machines), f"{len(machines)} machines online ({', '.join(sites)})",
            "" if online >= set(machines) else f"missing {sorted(set(machines) - online)}")
    real = [s for s in sites if s in REAL_SITES]
    if real:   # the edge_ai planner decides after 30 s of telemetry + its MILP solves
        deadline = time.time() + (EDGE_AI_WAIT_S if _planner_kind() == "edge_ai" else 25)
        while time.time() < deadline and set(_modes(obs, mark, real).values()) != {"remote"}:
            time.sleep(1)
        m = _modes(obs, mark, real)
        R.check(set(m.values()) == {"remote"} and set(m) == set(real),
                f"STM32s in mode remote (keeper setpoints arrive, {_planner_kind()} planner)",
                (", ".join(f"{k} {v}" for k, v in sorted(m.items())) or "no heartbeat mode yet")
                + ("" if L.pid_of("keeper") else ": keeper not running (demo.py start)"))
    if any(s in ("site1", "site2") for s in sites):
        _wait_anchored(obs, mark, 150, R, "first period closed, Merkle root anchored on Hedera", first_period)
    obs.close()
    _wait_ready(R)


def _planner_kind() -> str:
    """Which planner start spawned (gateway/data/demo/planner.kind), if one runs."""
    if not L.pid_of("planner"):
        return "none"
    try:
        return (L.STATE / "planner.kind").read_text(encoding="utf-8").strip() or "stand-in"
    except OSError:
        return "stand-in"


def _machines() -> dict:
    from argosec.siteconfig import load_site, machine_index
    return machine_index(load_site(L.ROOT / L.ENV.get("SITE_JSON", "contract/site.example.json")))


# ============================================================================= tamper
def cmd_tamper(a, R: L.Results) -> None:
    from nacl.signing import SigningKey

    from argosec.envelope import sign_envelope

    obs = L.Observer()
    mark = obs.mark()
    m = obs.wait(lambda s, d: s == "argonauts.site1.heater_1.verified" and isinstance(d, dict), 15, mark)
    if not R.check(m is not None, "captured a genuine packet from esp32-01 (heater_1) on the verified feed",
                   "body + signature exactly as the board signed them"):
        obs.close()
        return
    genuine = {k: m[2][k] for k in ("v", "kid", "body", "sig")}       # the original envelope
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
    leaked = obs.find(lambda s, d: s.endswith(".verified") and isinstance(d, dict)
                      and (d.get("seq") in (b["seq"], b["seq"] + 1_000_000) and d.get("kid") == "esp32-01"
                           and d.get("machine") == "heater_1"), mark)
    R.check(not leaked, "none of them on the verified feed", "argonauts.site1.heater_1.verified: genuine packets only")
    obs.close()
    # 4) edit a stored value in a COPY of the database -> Hedera root no longer matches
    if not L.db_query("SELECT 1 FROM batches WHERE state='anchored' LIMIT 1"):
        R.check(False, "database tamper check", "no anchored batch yet: run `demo.py sim` and wait 1-2 min")
        return
    since = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - 240))
    out = L.STATE / "tamper.json"
    out.unlink(missing_ok=True)
    r = subprocess.run([PY, "security/verify.py", "--tamper-demo", "--from", since, "--json", str(out)], cwd=L.ROOT,
                       capture_output=True, text=True, timeout=300)
    changed = next((ln for ln in r.stdout.splitlines() if ln.startswith("changed ")), "")
    try:
        _event("tamper", **json.loads(out.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        _event("tamper", original=None, tampered=None, changed=changed or "verify.py failed")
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
    _event("overclaim", phase="début", detail=f"meter_out_1 annonce +{a.pct:g} %")
    R.info(f"site1's pipe outlet meter now claims +{a.pct:g} % (waiting for the period to close, <= 2 min)")
    m = _settlement_alert(obs, mark, 150)
    L.control(overclaim=0)
    _event("overclaim", phase="fin", detail="surdéclaration arrêtée")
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
    """The board loses the network (WiFi / broker), like unplugging the router: the ESP32
    signs nothing and receives no setpoint; its STM32 keeps running the rig and, 60 s
    after the last keep-alive, switches to local_fallback (its fixed schedule)."""
    site, kid = a.site, KID[a.site]
    machines = sorted(m for m, i in _machines().items() if i["site"] == site)
    if site not in _sim_sites():
        R.check(False, f"{site} simulated node running", "start it first: python scripts/demo.py sim")
        return
    obs = L.Observer()

    def seqs(since):
        return [L.body(d)["seq"] for _, s, d in obs.find(
            lambda s, d: s.startswith(f"argonauts.{site}.") and (s.endswith(".verified") or s.endswith(".heartbeat"))
            and isinstance(d, dict) and L.body(d) and L.body(d).get("device") == kid, since)]
    time.sleep(6)
    mode_before = _modes(obs, 0, [site]).get(site)
    t0 = time.time()
    L.control(cut=[site])
    _event("netcut", phase="coupure", detail=f"{site} hors réseau {a.down:g} s")
    time.sleep(6)
    before = seqs(0)
    R.check(bool(before), f"{site} ({kid}) cut off the network", f"last seq {max(before) if before else '?'} before the cut"
            + (f", mode {mode_before}" if mode_before else ""))
    mark = obs.mark()
    off = obs.wait(lambda s, d: s.endswith(".status") and isinstance(d, dict) and d.get("machine") in machines
                   and d.get("online") is False, 30, mark)
    R.check(off is not None, "gateway shows it OFFLINE", f"after {time.time() - t0:.0f} s (15 s heartbeat timeout)")
    if site in REAL_SITES:
        R.info(f"staying off {a.down:g} s: its STM32 gets no setpoint, local_fallback after 60 s")
    time.sleep(max(0.0, a.down - (time.time() - t0)))
    mark = obs.mark()
    L.control(cut=[])
    _event("netcut", phase="retour", detail=f"{site} reconnecté")
    on = obs.wait(lambda s, d: s.endswith(".status") and isinstance(d, dict) and d.get("machine") in machines
                  and d.get("online"), 30, mark)
    R.check(on is not None, "back ONLINE after resync", f"{time.time() - t0:.0f} s after the cut")
    if site in REAL_SITES:
        hb = lambda pred: obs.wait(lambda s, d: s.startswith(f"argonauts.{site}.") and s.endswith(".heartbeat")  # noqa: E731
                                   and isinstance(d, dict) and L.body(d) and pred(L.body(d)["values"]), 25, mark)
        first = hb(lambda v: "mode" in v)
        m_first = L.body(first[2])["values"]["mode"] if first else None
        expect = "local_fallback" if a.down >= 65 else "remote"
        R.check(m_first == expect, f"STM32 mode after the cut: {m_first}",
                "its fixed schedule ran while the controller was out of reach" if expect == "local_fallback"
                else "cut shorter than the 60 s setpoint timeout")
        back = hb(lambda v: v.get("mode") == "remote")
        R.check(back is not None, "next keep-alive: mode remote again", f"{time.time() - t0:.0f} s after the cut")
    time.sleep(3)
    after = seqs(mark)
    rejects = [d for _, s, d in obs.find(lambda s, d: s.endswith("security.reject") and isinstance(d, dict)
                                         and d.get("kid") == kid, mark)]
    cont = bool(before and after) and min(after) == max(before) + 1
    R.check(cont and not rejects, "sequence numbers continuous, nothing rejected",
            f"{max(before) if before else '?'} -> {min(after) if after else '?'}"
            + (f"; rejects: {[r.get('reason') for r in rejects]}" if rejects else ""))
    obs.close()


# ============================================================================= divergence
def _twin_running() -> bool:
    """The twin is published by the simulator (demo.py sim) or by the boards' process (demo.py hil)."""
    return "site3" in _sim_sites() or L.pid_of("vboard") is not None


def cmd_divergence(a, R: L.Results) -> None:
    if not _twin_running():
        R.check(False, "twin (site3) running", "start it first: python scripts/demo.py sim")
        return
    obs = L.Observer()
    mark = obs.mark()
    L.control(twin_offset=a.offset)
    _event("divergence", phase="début", detail=f"jumeau biaisé de +{a.offset:g} °C")
    R.info(f"twin model biased by +{a.offset:g} degC on the hot tank")
    up = obs.wait(lambda s, d: s.endswith(".alert") and isinstance(d, dict) and d.get("type") == "twin_divergence"
                  and d.get("state") == "raised", 40, mark)
    if R.check(up is not None, "twin_divergence RAISED", ""):
        d = up[2]
        R.info(f"{d['machine']}.{d['variable']}: twin {d['simulated']} vs measured {d['measured']} "
               f"(threshold {d['threshold']} {d['unit']})")
    mark = obs.mark()
    L.control(twin_offset=0)
    _event("divergence", phase="fin", detail="biais retiré")
    down = obs.wait(lambda s, d: s.endswith(".alert") and isinstance(d, dict) and d.get("type") == "twin_divergence"
                    and d.get("state") == "cleared", 40, mark)
    R.check(down is not None, "twin back in line: divergence CLEARED", "")
    obs.close()


# ============================================================================= drift (CUSUM)
def cmd_drift(a, R: L.Results) -> None:
    """A slow fault: the twin's hot tank is off by +offset degC, UNDER the 2 degC divergence
    threshold, so no twin_divergence; the CUSUM on |twin - measured| (site3 drift_cusum in
    site.json, docs/models.md section 4) accumulates and raises twin_drift, then clears."""
    if not _twin_running():
        R.check(False, "twin (site3) running", "start it first: python scripts/demo.py sim")
        return
    obs = L.Observer()
    mark = obs.mark()
    is_alert = lambda s, d, t, st: (s.endswith(".alert") and isinstance(d, dict)  # noqa: E731
                                    and d.get("type") == t and d.get("state") == st)
    t0 = time.time()
    L.control(twin_offset=a.offset)
    _event("drift", phase="début", detail=f"jumeau biaisé de +{a.offset:g} °C (sous le seuil de divergence)")
    R.info(f"twin hot tank biased by +{a.offset:g} degC: under the 2 degC divergence threshold (waiting <= {a.wait:g} s)")
    up = obs.wait(lambda s, d: is_alert(s, d, "twin_drift", "raised"), a.wait, mark)
    if R.check(up is not None, "twin_drift RAISED (CUSUM over its threshold)",
               f"after {time.time() - t0:.0f} s" if up else f"none in {a.wait:g} s"):
        d = up[2]
        R.info(f"{d['machine']}.{d['variable']}: residual {d['diff']} {d['unit']}, CUSUM {d['cusum']} > {d['threshold']} "
               f"(margin {d['margin']})")
    # only the biased machine counts: a plan change gives a 1-sample heater divergence, unrelated
    div = obs.find(lambda s, d: is_alert(s, d, "twin_divergence", "raised") and d.get("machine") == "tank_hot_1", mark)
    R.check(not div, "no twin_divergence on the hot tank meanwhile (the residual stayed under 2 degC)",
            "" if not div else f"{len(div)} divergence alert(s): bias too large for this run, try --offset 1.0")
    mark = obs.mark()
    L.control(twin_offset=0)
    _event("drift", phase="fin", detail="biais retiré")
    down = obs.wait(lambda s, d: is_alert(s, d, "twin_drift", "cleared"), a.wait, mark)
    R.check(down is not None, "twin back to its normal error: twin_drift CLEARED",
            f"{time.time() - t0:.0f} s after the start" if down else f"not cleared in {a.wait:g} s")
    obs.close()


# ============================================================================= hil (real node 1)
HIL_PORT = os.environ.get("ARGONAUTS_HIL_PORT", "COM3")


def _verified_from(obs, kid: str, since: int, machine: str | None = None):
    return [L.body(d) for _, s, d in obs.find(
        lambda s, d: s.endswith(".verified") and isinstance(d, dict) and L.body(d)
        and L.body(d).get("device") == kid and (machine is None or L.body(d).get("machine") == machine), since)]


def cmd_hil(a, R: L.Results) -> None:
    """Node 1 as built: its STM32 on the ST-Link port (HIL), its ESP32 signing over the WiFi;
    site2 = the firmware's own C (fwnode); site3 = the twin. One rig for all of them."""
    fw = L.ROOT / "firmware" / "tests" / "sil" / "build" / "fwnode"
    if not R.check(fw.exists(), "fwnode built (site2 = the firmware's C)", "" if fw.exists() else
                   "wsl -e sh firmware/tests/sil/build.sh"):
        return
    _save_real("site1,site2")                     # demo.py sim never signs as esp32-01 / esp32-02 now
    if L.pid_of("sim") and set(_sim_sites()) & {"site1", "site2"}:
        R.check(False, "simulator not playing site1/site2", "demo.py stop, then demo.py start, then demo.py hil")
        return
    if L.pid_of("sim") and not L.pid_of("vboard"):  # the twin moves into the boards' process (one rig)
        L.control(stop=_sim_sites())
        for _ in range(30):
            if not L.pid_of("sim"):
                break
            time.sleep(0.5)
        L.kill("sim")
        L.control(stop=[])
    obs = L.Observer()
    mark = obs.mark()
    if L.pid_of("vboard"):
        R.info(f"boards already running (pid {L.pid_of('vboard')})")
    else:
        L.control(stop=[], cut=[], overclaim=0, twin_offset=0)
        L.spawn("vboard", [PY, "firmware/tests/sil/virtual_board.py", "--sites", "site2", "--hil-site1", a.port,
                           "--twin", "--control", str(L.CONTROL)], DEV_ENV)
    deadline = time.time() + 45
    while time.time() < deadline and not (_verified_from(obs, "esp32-01", mark) and _verified_from(obs, "esp32-02", mark)
                                          and _verified_from(obs, "esp32-03", mark)):
        time.sleep(0.5)
    s1, s2 = _verified_from(obs, "esp32-01", mark), _verified_from(obs, "esp32-02", mark)
    R.check(bool(s1), "node 1 (real ESP32 esp32-01) signs, the gateway verifies",
            f"seq {s1[-1]['seq']}" if s1 else f"nothing verified from esp32-01: its WiFi / MQTT? log {L.STATE / 'vboard.log'}")
    R.check(bool(s2), "site2 (esp32-02, firmware C) signs, the gateway verifies",
            f"seq {s2[-1]['seq']}" if s2 else f"log {L.STATE / 'vboard.log'}")
    s3 = _verified_from(obs, "esp32-03", mark)
    R.check(bool(s3), "twin (site3, esp32-03) from the same rig, verified",
            f"seq {s3[-1]['seq']}" if s3 else f"log {L.STATE / 'vboard.log'}")
    obs.close()
    if s1 and s2 and s3:
        _wait_ready(R)


# ============================================================================= scenario
def _note(text: str, secs: int = 12) -> None:
    """Node 1's LCD top line (16 characters, no accents) for `secs` s."""
    if len(text) > 16:
        print(f"  (LCD note cut to 16 characters: {text!r})", flush=True)
    L.control(lcd_note={"id": int(time.time() * 1000), "secs": secs, "text": text[:16]})


def _step(n: int, total: int, title: str, lcd: str, detail: str, cue: str = "") -> None:
    print(f"\n----- {n}/{total}  {title}", flush=True)
    if cue:
        print(f"  >>> {cue}", flush=True)
    _note(f"{n}/{total} {lcd}")
    _event("step", phase=f"{n}/{total} {title}", detail=detail)


def _set_plan(full: bool = False, **duties: float) -> bool:
    """--set duties only (the keeper keeps the others), or full=True: the whole demo plan first."""
    if full and subprocess.run([PY, "scripts/demo_planner.py", "--once"], cwd=L.ROOT, capture_output=True,
                               text=True, timeout=60).returncode != 0:
        return False
    if not duties:
        return True
    args = [PY, "scripts/demo_planner.py", "--once"]
    for m, v in duties.items():
        args += ["--set", f"{m}={v:g}"]
    return subprocess.run(args, cwd=L.ROOT, capture_output=True, text=True, timeout=60).returncode == 0


def _wait_typed(prompt: str, phrase: str) -> None:
    """Wait until the presenter types `phrase` (case and spaces ignored). Not a terminal
    (a scripted run): go on after 3 s."""
    if sys.stdin is None or not sys.stdin.isatty():
        time.sleep(3)
        return
    want = " ".join(phrase.lower().split())
    while True:
        try:
            got = input(prompt)
        except EOFError:
            return
        if " ".join(got.lower().split()) == want:
            return
        print(f"  (tapez exactement : {phrase})", flush=True)


def _wait_duty(obs, kid: str, machine: str, pred, timeout: float, since: int):
    deadline = time.time() + timeout
    while time.time() < deadline:
        for b in reversed(_verified_from(obs, kid, since, machine)):
            v = b["values"].get("duty")
            if isinstance(v, (int, float)) and pred(v):
                return v
        time.sleep(0.5)
    return None


def cmd_scenario(a, R: L.Results) -> None:
    """The node-1 scenario: one command, a fixed timeline. Every step shows on node 1's LCD
    and in the dashboard's journal; each check prints PASS/FAIL like the other demos."""
    try:                       # a console / log in a legacy code page must never stop the demo
        sys.stdout.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass
    if not L.pid_of("vboard"):
        R.check(False, "node 1 + site2 running", "python scripts/demo.py hil")
        return
    skip = set((a.skip or "").split(","))
    total = 8
    t0 = time.time()
    obs = L.Observer()

    # 1. signed at the source ---------------------------------------------------------------
    mark = obs.mark()
    _step(1, total, "Mesures signées à la source", "SIGNATURE OK",
          "nœud 1 : capteurs → STM32 → ESP32, chaque paquet signé Ed25519, vérifié par la passerelle")
    got = obs.wait(lambda s, d: s.endswith(".verified") and isinstance(d, dict) and L.body(d)
                   and L.body(d).get("device") == "esp32-01", 15, mark)
    if R.check(got is not None, "node 1 packet verified (Ed25519, seq, clock)", ""):
        b = L.body(got[2])
        R.info(f"esp32-01 / {b['machine']}: seq {b['seq']}, values {json.dumps(b['values'])[:120]}")
    time.sleep(a.fast)

    # 2. the AI drives the board ------------------------------------------------------------
    if "plan" not in skip:
        _step(2, total, "Le MPC pilote la carte", "CHAUFFE OFF",
              "pic tarifaire : le planificateur coupe la chauffe, la carte applique (LED chauffe éteinte)",
              "regardez la LED « chauffe » : elle s'éteint")
        mark = obs.mark()
        _set_plan(heater_1=0.0)
        v = _wait_duty(obs, "esp32-01", "heater_1", lambda x: x <= 0.01, 30, mark)
        R.check(v is not None, "heater duty 0 applied by node 1's STM32", "keeper -> ESP32 -> STM32 -> signed duty")
        time.sleep(a.fast)
        _note(f"2/{total} CHAUFFE ON")
        _event("step", phase=f"2/{total} Le MPC relance la chauffe", detail="heures creuses : chauffe à 90 %, le ballon remonte")
        print("  >>> la LED « chauffe » se rallume, le ballon chauffe sur le tableau de bord", flush=True)
        mark = obs.mark()
        _set_plan(heater_1=0.9)
        v = _wait_duty(obs, "esp32-01", "heater_1", lambda x: x >= 0.85, 30, mark)
        R.check(v is not None, "heater duty 0.9 applied", f"duty {v}" if v is not None else "")
        time.sleep(a.fast)

    # 3. proof on Hedera ---------------------------------------------------------------------
    _step(3, total, "Preuve ancrée sur Hedera", "ANCRE HEDERA",
          "la période de mesures est scellée (racine de Merkle) et publiée sur Hedera")
    mark = obs.mark()
    _wait_anchored(obs, mark, 90, R, "this period's Merkle root anchored on Hedera",
                   int(time.time()) // DEV_PERIOD_S * DEV_PERIOD_S)

    # 4. fraud on the pipe meter -------------------------------------------------------------
    if "overclaim" not in skip:
        _step(4, total, "Fraude au compteur détectée", "COMPTEUR+30%",
              "le compteur de sortie du nœud 1 annonce +30 % : le bilan avec le nœud 2 ne tient plus")
        cmd_overclaim(argparse.Namespace(pct=a.pct), R)

    # 5. attack on the network ---------------------------------------------------------------
    if "tamper" not in skip:
        _step(5, total, "Attaque : paquets rejoués et falsifiés", "ATTAQUE ?",
              "rejeu, valeur modifiée, fausse signature : tout est rejeté, rien n'entre dans les données",
              f"tapez « {a.attack_phrase} » pour lancer l'attaque")
        _wait_typed(f"  >>> {a.attack_phrase} : ", a.attack_phrase)
        _note(f"5/{total} ATTAQUE...", 20)
        _event("step", phase=f"5/{total} Attaque lancée", detail="rejeu d'un vrai paquet, valeur modifiée, paquet forgé avec une fausse clé")
        cmd_tamper(argparse.Namespace(), R)
        _note(f"5/{total} ATTAQUE STOP", 12)
        time.sleep(3)                             # on screen before the next step's note

    # 6. the digital twin --------------------------------------------------------------------
    if "divergence" not in skip:
        _step(6, total, "Le jumeau numérique surveille", "JUMEAU ECART",
              "le jumeau prédit le ballon ; un écart de +4 °C lève une alerte, puis disparaît")
        cmd_divergence(argparse.Namespace(offset=a.offset), R)

    # 7. local safety: the leak sensor -------------------------------------------------------
    if "leak" not in skip:
        _step(7, total, "Sécurité locale : fuite", "FUITE ?",
              "fuite détectée par le nœud 1 : la carte coupe tout d'elle-même, sans réseau ni IA",
              "touchez le capteur de fuite, puis appuyez sur ENTRÉE pour déclencher la fuite")
        time.sleep(a.pause)                       # time to explain before the gesture
        if sys.stdin is not None and sys.stdin.isatty():
            try:
                input("  >>> [ENTRÉE] = fuite ")
            except EOFError:
                pass
        else:                                     # not a terminal (scripted run): start after a short wait
            time.sleep(3)
        mark = obs.mark()
        L.control(leak={"id": int(time.time() * 1000), "secs": int(a.leak_secs)})
        v = _wait_duty(obs, "esp32-01", "pump_1", lambda x: x <= 0.01, 30, mark)
        if R.check(v is not None, "leak: node 1 in SAFE, every output off (pump duty 0)",
                   "" if v is not None else "no SAFE in 30 s: is demo.py hil running?"):
            _event("step", phase=f"7/{total} Fuite : arrêt de sécurité", detail="pompe et chauffe à 0, signalé dans les mesures signées")
            print(f"  >>> essuyez le capteur : la carte repart toute seule (dans ~{a.leak_secs:g} s)", flush=True)
            mark = obs.mark()
            back = _wait_duty(obs, "esp32-01", "pump_1", lambda x: x > 0.05, a.leak_secs + 40, mark)
            R.check(back is not None, "sensor dry: node 1 back to normal", f"pump duty {back}" if back is not None else "")
            time.sleep(a.pause)                   # the recovery, on the dashboard, before step 8

    # 8. the central brain goes down: the node keeps the plant safe on its own -------------
    if "brain" not in skip:
        _step(8, total, "Panne du cerveau central", "IA COUPEE",
              "le contrôleur central s'arrête : sans consigne, le nœud 1 passe seul en mode autonome",
              "LED verte : fixe = l'IA pilote ; elle va clignoter lentement = mode autonome")
        mark = obs.mark()
        L.kill("keeper")
        R.info("setpoint keeper stopped: no keep-alive reaches the boards (local_fallback after 60 s)")
        hb = lambda pred, t: obs.wait(lambda s, d: s.startswith("argonauts.site1.") and s.endswith(".heartbeat")  # noqa: E731
                                      and isinstance(d, dict) and L.body(d) and pred(L.body(d)["values"]), t, mark)
        down = hb(lambda v: v.get("mode") == "local_fallback", 90)
        if R.check(down is not None, "node 1 in local_fallback on its own (its thermostat keeps the tank safe)",
                   "" if down else "still remote after 90 s"):
            _note(f"8/{total} AUTONOME", 15)
            _event("step", phase=f"8/{total} Le nœud 1 tient seul", detail="mode autonome : thermostat local, LED verte en clignotement lent")
        time.sleep(a.pause)
        since = L.log_size("keeper")
        mark = obs.mark()
        L.spawn("keeper", [PY, "-m", "argogw.keeper"], DEV_ENV)
        R.check(L.wait_log("keeper", "keeper connected to", 30, since), "setpoint keeper back", "")
        # a restarted keeper holds no plan until the planner's next decision (<= 5 min): hand it
        # the current plan now, so the boards get a keep-alive within 10 s
        R.check(_set_plan(full=True, heater_1=0.9), "plan handed to the keeper again (every actuator)",
                "the MPC's next decision replaces it")
        _event("step", phase=f"8/{total} Le cerveau revient", detail="le contrôleur reprend la main au prochain keep-alive")
        back = hb(lambda v: v.get("mode") == "remote", 60)
        R.check(back is not None, "node 1 back in remote (LED green steady)", "")
        if back is not None:
            _note(f"8/{total} IA DE RETOUR", 10)
            time.sleep(4)

    _note("ARGONAUTS  OK", 20)
    _event("step", phase="fin du scénario", detail=f"{time.time() - t0:.0f} s")
    time.sleep(3)                                 # the bridge shows it before this process ends
    obs.close()


# ============================================================================= badconfig
def cmd_badconfig(a, R: L.Results) -> None:
    path = a.file or "contract/site.invalid.example.json"
    r = subprocess.run([PY, "-m", "argogw.config_check", path], cwd=L.ROOT, capture_output=True, text=True, timeout=120)
    reasons = [ln.strip()[2:] for ln in r.stdout.splitlines() if ln.strip().startswith("x ")]
    _event("badconfig", file=path, accepted=r.returncode == 0, reasons=reasons)
    R.check(r.returncode == 1 and bool(reasons) and "nothing anchored" in r.stdout,
            f"{path} REJECTED by the type-check, nothing anchored", "")
    for x in reasons:
        R.info(x)


# ============================================================================= status
def cmd_aas(a, R: L.Results) -> None:
    """Ons's AAS on the running contract: the gateway's check, demo 5, the AAS JSON."""
    for args, what in ((["validate"], "contract check (argosec.siteconfig) + hash"),
                       (["demo5"], "demo 5: valid contract ACCEPTED, 75 degC chiller REJECTED with the reason"),
                       (["build"], "AAS built (7 Types, 17 Instances): gateway/data/aas/aas.json")):
        r = subprocess.run([PY, "-m", "aas", *args], cwd=L.ROOT, capture_output=True, text=True)
        out = (r.stdout + r.stderr).strip().splitlines()
        reason = next((x.strip() for x in out if "75 degC" in x), "") if args == ["demo5"] else ""
        R.check(r.returncode == 0, what, reason or (out[-1] if out else ""))


def cmd_opcua(a, R: L.Results) -> None:
    """What the OPC UA server shows (python -m aas status)."""
    if not L.pid_of("opcua"):
        R.check(False, "OPC UA server", "not running: python scripts/demo.py start")
        return
    ep = OPCUA_ENDPOINT.replace("0.0.0.0", "127.0.0.1")
    r = subprocess.run([PY, "-m", "aas", "status", "--endpoint", ep], cwd=L.ROOT, capture_output=True, text=True)
    for line in r.stdout.strip().splitlines():
        print(f"      {line}")
    R.check(r.returncode == 0, "OPC UA server: feed connected, every machine online",
            ep if r.returncode == 0 else " | ".join((r.stdout + r.stderr).strip().splitlines()[-2:]))


def cmd_status(a, R: L.Results) -> None:
    now = time.time()
    for name in SERVICES:
        pid = L.pid_of(name)
        print(f"{'up  ' if pid else 'down'}  {name:10} {f'pid {pid}' if pid else ''}"
              + (f" ({','.join(_sim_sites())})" if name == "sim" and pid else ""))
    plans = [x for x in L.log_tail("planner", 200) if " plan mpc-" in x]
    if L.pid_of("planner") and plans:
        print("      edge_ai last plan: " + plans[-1].split(" plan ", 1)[1][:160])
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
    R.check(bool(online) or not L.pid_of("sim"),
            f"{len(online)}/{len(idx)} machines sent data in the last 15 s", f"silent: {', '.join(silent)}" if silent else "")
    try:
        obs = L.Observer(("argonauts.*.*.heartbeat", "argonauts.*.*.setpoint"))
        time.sleep(11)                                     # one keep-alive round
        modes = _modes(obs, 0)
        sp = {}
        for _, subj, d in obs.find(lambda s, d: s.endswith(".setpoint") and isinstance(d, dict), 0):
            if not d.get("mirror_of"):
                sp[d.get("machine")] = d.get("value")
        obs.close()
        print("      STM32 modes: " + (", ".join(f"{k} {v}" for k, v in sorted(modes.items())) or "no heartbeat"))
        print("      setpoints (keeper): " + (", ".join(f"{k} {v}" for k, v in sorted(sp.items())) or "none in 11 s"))
    except ConnectionError as e:
        R.check(False, "NATS", str(e))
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
    L.control(stop=list(SITES), cut=[])
    for _ in range(30):
        if not L.pid_of("sim"):
            break
        time.sleep(0.5)
    for _ in range(20):
        if not L.pid_of("vboard"):
            break
        time.sleep(0.5)
    for name in ("vboard", "sim", *(f"sim-{s}" for s in SITES), "opcua", "dashboard", "planner", "keeper", "gateway"):
        L.kill(name)
    L.control(stop=[])
    R.check(not any(L.pid_of(n) for n in SERVICES), "simulated nodes, OPC UA server, dashboard, planner, keeper and gateway stopped")
    if a.stack:
        r = L.compose("stop")
        L.kill("wsl-keepalive")
        L.kill("nats-native")
        R.check(r.returncode == 0, "NATS + Neo4j containers stopped (data kept in Docker volumes)")


STEPS = ["start", "sim", "aas", "opcua", "tamper", "overclaim", "netcut", "divergence", "drift", "badconfig", "status"]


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
    defaults = dict(native_nats=a.native_nats, no_planner=False, planner=getattr(a, "planner", "standin"),
                    forecaster=None, real=getattr(a, "real", None), no_opcua=False, no_dashboard=False, nodes=None, pct=30.0,
                    site="site2", down=75.0,
                    offset=1.2 if step == "drift" else 4.0, file=None, links=False, stack=False, action="start",
                    wait=240.0)
    COMMANDS[step](argparse.Namespace(**defaults), sub)
    return sub


COMMANDS = {"start": cmd_start, "sim": cmd_sim, "tamper": cmd_tamper, "overclaim": cmd_overclaim,
            "netcut": cmd_netcut, "divergence": cmd_divergence, "badconfig": cmd_badconfig,
            "status": cmd_status, "stop": cmd_stop, "all": cmd_all, "aas": cmd_aas, "opcua": cmd_opcua,
            "dashboard": cmd_dashboard, "drift": cmd_drift, "hil": cmd_hil, "scenario": cmd_scenario}


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("start")
    p.add_argument("--native-nats", action="store_true", help="NATS as a Windows process (real ESP32s on the WiFi)")
    p.add_argument("--no-planner", action="store_true", help="same as --planner none")
    p.add_argument("--planner", choices=("standin", "stand-in", "edge_ai", "none"), default="standin",
                   help="standin: fixed demo plan (scripts/demo_planner.py); edge_ai: Mhamdi's MPC (edge_ai/); "
                        "none: an external planner sends setpoint_request (NATS user planner)")
    p.add_argument("--forecaster", choices=("persistence", "gru"), default=None,
                   help="edge_ai Stage 3 (default: edge_ai/settings/planner.json \"forecaster\")")
    p.add_argument("--real", metavar="SITES", default=None,
                   help="comma list of sites whose real boards send (e.g. site1,site2): never simulated")
    p.add_argument("--no-opcua", action="store_true", help="do not start Ons's OPC UA server")
    p.add_argument("--no-dashboard", action="store_true", help="do not start the web dashboard")
    p = sp.add_parser("sim")
    p.add_argument("--nodes", help="comma list of sites (default site1,site2,site3)")
    p.add_argument("--real", metavar="SITES", default=None,
                   help="sites whose real boards send: not simulated (default: what start --real saved)")
    sp.add_parser("tamper")
    sp.add_parser("overclaim").add_argument("--pct", type=float, default=30.0)
    p = sp.add_parser("netcut")
    p.add_argument("--site", default="site2", choices=SITES)
    p.add_argument("--down", type=float, default=75.0,
                   help="seconds off the network (>= 15: offline; >= 65: STM32 local_fallback)")
    sp.add_parser("divergence").add_argument("--offset", type=float, default=4.0)
    p = sp.add_parser("drift")
    p.add_argument("--offset", type=float, default=1.2, help="degC added to the twin's hot tank (under 2 degC)")
    p.add_argument("--wait", type=float, default=240.0, help="seconds to wait for raised, then for cleared")
    sp.add_parser("badconfig").add_argument("--file")
    sp.add_parser("status").add_argument("--links", action="store_true", help="look up HashScan links (mirror node)")
    sp.add_parser("stop").add_argument("--stack", action="store_true", help="also stop the NATS/Neo4j containers")
    p = sp.add_parser("all")
    p.add_argument("--native-nats", action="store_true")
    p.add_argument("--planner", choices=("standin", "stand-in", "edge_ai", "none"), default="standin")
    p.add_argument("--real", metavar="SITES", default=None)
    p = sp.add_parser("hil", help="node 1 as built (its STM32 on the ST-Link port) + site2 (firmware C) + twin")
    p.add_argument("--port", default=HIL_PORT, help=f"node 1's ST-Link COM port (default {HIL_PORT})")
    p = sp.add_parser("scenario", help="the node-1 scenario: LCD + dashboard journal, 8 steps")
    p.add_argument("--skip", help="comma list of steps to skip: plan, overclaim, tamper, divergence, leak, brain")
    p.add_argument("--pct", type=float, default=30.0, help="meter over-claim of step 4 (%%)")
    p.add_argument("--offset", type=float, default=4.0, help="twin bias of step 6 (degC)")
    p.add_argument("--fast", type=float, default=2.0, help="seconds left to talk after steps 1-6")
    p.add_argument("--attack-phrase", default="attacking mr hosni",
                   help="step 5: the attack starts when this is typed (case and spaces ignored)")
    p.add_argument("--pause", type=float, default=12.0, help="seconds left to talk in steps 7 and 8")
    p.add_argument("--leak-secs", type=float, default=15.0,
                   help="step 7: how long the leak lasts (s); the alarm (sound/yalatif.mp3) rings meanwhile")
    sp.add_parser("aas")
    sp.add_parser("opcua")
    sp.add_parser("dashboard").add_argument("action", nargs="?", choices=("start", "stop"), default="start")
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
