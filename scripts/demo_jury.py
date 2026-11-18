"""The scripted jury demo on the prototype: ONE terminal command per act (docs/DEMO_RUNBOOK.md).

    python scripts/demo.py jury start          # stack + 3 simulated nodes (prototype rig) + dashboard + OPC UA,
                                               #   keeper ttl 30 s, thermos at 54 degC; first anchored batch,
                                               #   first settlement OK, HashScan link; every node REMOTE
    python scripts/demo.py jury act1           # what the jury sees: REMOTE, Peltier on, T_cold falling, Q1 = Q2,
                                               #   settlement OK, anchored root, 24 h simulation, OPC UA
    python scripts/demo.py jury tamper [--step] [--pause 4]   # verify -> edit a COPY of the DB -> verify: TAMPERED
    python scripts/demo.py jury netcut off     # node 1 off the network: OFFLINE, STM32 local_fallback (pump 0.6)
    python scripts/demo.py jury netcut on      # node 1 back: REMOTE within 10 s, nothing invented meanwhile
    python scripts/demo.py jury leak           # leak sensor wet: node 1 SAFE (latched), Peltier 0 W, alert
    python scripts/demo.py jury overheat       # T_tank probe in kettle water > 55 degC: SAFE (overheat)
    python scripts/demo.py jury reset          # clear every injection, reset the STM32, thermos back to 54 degC
    python scripts/demo.py jury all            # dress rehearsal of everything above, with timings

Every injection goes through the REAL chain: the simulator (security/tools/sim_nodes.py
--profile prototype) changes what its boards measure (control.json: leak, kettle, cut,
refill, reset), signs it like the boards (Ed25519), the gateway verifies it, the twin, the
settlement and Hedera run as usual. Nothing is ever written into the dashboard or the
database, except the tamper act, which edits a COPY of the database on purpose. The
simulator refuses to run outside dev mode (ARGONAUTS_DEV=1).

With real boards (--real site1,site2 at start, remembered): nothing is injected, each
command prints the physical action to do (wet the leak sensor, dip the probe in the kettle,
unplug the WiFi, press RESET, refill the thermos) and checks exactly the same messages.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable

import demolib as L

SITES = ("site1", "site2", "site3")
REAL_SITES = ("site1", "site2")
JURY_TTL_S = 30                 # what the keeper tells the STM32s (contract setpoint_timeout_s stays 60)
T_TANK_START = 54.0
SETTLE_LO, SETTLE_HI = -5.0, 10.0   # settlement tolerance: -margin .. expected_loss_pct + margin


# ----------------------------------------------------------------------------- helpers
def _event(D, kind: str, **kw) -> None:
    D._event(kind, **kw)


def _vals(d: Any) -> dict:
    b = L.body(d)
    return (b or {}).get("values") or {}


def _verified(obs: L.Observer, machine: str, since: int = 0) -> list[tuple[float, dict]]:
    return [(t, _vals(d)) for t, s, d in obs.find(lambda s, d: s.endswith(f".{machine}.verified")
                                                  and isinstance(d, dict), since)]


def _wait_verified(obs: L.Observer, machine: str, pred: Callable[[dict], bool], timeout: float,
                   since: int = 0) -> dict | None:
    m = obs.wait(lambda s, d: s.endswith(f".{machine}.verified") and isinstance(d, dict) and pred(_vals(d)),
                 timeout, since)
    return _vals(m[2]) if m else None


def _alert(obs: L.Observer, typ: str, state: str, timeout: float, since: int, **match) -> dict | None:
    m = obs.wait(lambda s, d: s.endswith(".alert") and isinstance(d, dict) and d.get("type") == typ
                 and d.get("state") == state and all(d.get(k) == v for k, v in match.items()), timeout, since)
    return m[2] if m else None


def _wait_modes(obs: L.Observer, D, sites, want: str, timeout: float, since: int) -> dict:
    deadline = time.time() + timeout
    m = {}
    while time.time() < deadline:
        m = D._modes(obs, since, sites)
        if set(m) == set(sites) and set(m.values()) == {want}:
            break
        time.sleep(0.5)
    return m


def _real(D) -> list[str]:
    return D._real_sites()


def _simulated(D, site: str) -> bool:
    return site in D._sim_sites() and site not in _real(D)


def _dash_state() -> dict | None:
    try:
        with urllib.request.urlopen(f"{_dash_url()}/api/state", timeout=5) as r:
            return json.loads(r.read())["state"]
    except Exception:  # noqa: BLE001 - dashboard not running
        return None


def _dash_url() -> str:
    return f"http://localhost:{int(os.environ.get('ARGONAUTS_DASH_PORT', '8080'))}"


def _contract() -> dict:
    from argosec.siteconfig import load_site
    return load_site(L.ROOT / L.ENV.get("SITE_JSON", "contract/site.example.json"))


def _q(v: dict, c_p: float = 4186.0, rho: float = 1.0) -> float | None:
    try:
        return v["flow"] / 60 * rho * c_p * (v["T_supply"] - v["T_return"])
    except (KeyError, TypeError):
        return None


def _pause(a, what: str) -> None:
    if getattr(a, "step", False):
        try:
            input(f"      [Entrée] {what} ")
        except EOFError:
            pass
    else:
        time.sleep(max(0.0, getattr(a, "pause", 4.0)))


def _say(R: L.Results, text: str) -> None:
    """A line for the presenter (French: what to do / what the jury sees)."""
    R.info(">> " + text)


# ----------------------------------------------------------------------------- start
def _stop_sim() -> None:
    if L.pid_of("sim"):
        L.control(stop=list(SITES))
        for _ in range(30):
            if not L.pid_of("sim"):
                break
            time.sleep(0.5)
        L.kill("sim")
        L.control(stop=[])


def _port_busy(port: int) -> bool:
    import socket
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _read(name: str) -> str:
    try:
        return (L.STATE / name).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def jury_start(a, R: L.Results, D) -> None:
    L.STATE.mkdir(parents=True, exist_ok=True)
    L.control(overclaim=0, twin_offset=0, cut=[], stop=[], leak=False, kettle=False)
    # a stack started for another demo: restart what must differ (keeper ttl, jury plan, prototype rig)
    if L.pid_of("sim") and _read("sim.profile") != "prototype":
        R.info("simulator running another rig: restarted with --profile prototype")
        _stop_sim()
    if L.pid_of("keeper") and _read("keeper.ttl") != str(JURY_TTL_S):
        R.info(f"keeper running without the demo ttl: restarted with --ttl-s {JURY_TTL_S}")
        L.kill("keeper")
    if L.pid_of("planner") and (D._planner_kind() != "stand-in" or _read("planner.plan") != "jury"):
        R.info("planner running another plan: restarted with the jury plan")
        L.kill("planner")
    if getattr(a, "real", None) is not None:
        D._save_real(a.real)
    for name, port in (("dashboard", D.DASH_PORT), ("opcua", 4840)):
        if not L.pid_of(name) and _port_busy(port):
            R.check(False, f"port {port} free for the {name}",
                    "taken by another process (an old demo still running?): stop it, then jury start again")
    start = dict(native_nats=getattr(a, "native_nats", False), no_planner=False, planner="standin", forecaster=None,
                 real=getattr(a, "real", None), no_opcua=False, no_dashboard=False, keeper_ttl=JURY_TTL_S, plan="jury")
    import argparse
    D.cmd_start(argparse.Namespace(**start), R)

    real = _real(D)
    sites = [s for s in SITES if s not in real]
    obs = L.Observer()
    mark = obs.mark()
    first_period = int(time.time()) // D.DEV_PERIOD_S * D.DEV_PERIOD_S
    if L.pid_of("sim"):
        R.info(f"simulator already running (prototype, {','.join(D._sim_sites())}): thermos refilled at 54 degC")
        c = L.control()
        L.control(refill=int(c.get("refill") or 0) + 1, refill_T=T_TANK_START)
    elif sites:
        D._start_sim(sites, profile="prototype")
    if real:
        _say(R, f"cartes réelles {', '.join(real)} : thermos rempli à ~54 °C, cartes sous tension")
    machines = {m for m, i in D._machines().items() if i["site"] in SITES}
    deadline, online = time.time() + 40, set()
    while time.time() < deadline and online != machines:
        for _, s, d in obs.find(lambda s, d: s.endswith(".status") and isinstance(d, dict) and d.get("online"), mark):
            online.add(d["machine"])
        time.sleep(0.5)
    R.check(online >= machines, f"{len(machines)} machines online (site1, site2 measured; site3 SIMULATED twin)",
            "" if online >= machines else f"missing {sorted(machines - online)}")
    m = _wait_modes(obs, D, REAL_SITES, "remote", 45, mark)
    R.check(set(m) == set(REAL_SITES) and set(m.values()) == {"remote"},
            "every node in REMOTE (the keeper's setpoints arrive, ttl 30 s)",
            ", ".join(f"{k} {v}" for k, v in sorted(m.items())) or "no heartbeat mode yet")
    D._wait_anchored(obs, mark, 150, R, "first period closed, Merkle root anchored on Hedera", first_period)
    def settled(state=None):
        return lambda s, d: (s.endswith("proof.status") and isinstance(d, dict) and d.get("kind") == "settlement"
                             and d.get("type") == "settlement" and d.get("status") == "ok"
                             and (state is None or d.get("state") == state)
                             and int(str(d.get("id", ":0")).split(":")[1]) >= first_period)
    st = obs.wait(settled(), 200, mark)
    R.check(st is not None, "first settlement of pipe_12 OK (Q1 = Q2 within the tolerance)",
            st[2]["id"] if st else "none within 200 s (python scripts/demo.py status)")
    if st:
        an = obs.wait(settled("anchored"), 60, mark)
        h = (an[2].get("hedera") if an else None) or {}
        if R.check(bool(h.get("seq")), "that settlement anchored on Hedera",
                   "" if h.get("seq") else "not anchored (Hedera configured in infra/.env?)"):
            R.info(L.hashscan_message(h["topic"], h["seq"]))
    obs.close()
    _event(D, "jury_start", detail="prototype, keeper ttl 30 s, thermos 54 °C")
    _say(R, f"dashboard : {_dash_url()}  (F11 plein écran) · topic Hedera : {L.hashscan_topic()}")


# ----------------------------------------------------------------------------- act 1
def jury_act1(a, R: L.Results, D) -> None:
    obs = L.Observer()
    mark = obs.mark()
    R.info("observing the verified feed for 30 s ...")
    time.sleep(30)
    m = D._modes(obs, mark, REAL_SITES)
    R.check(set(m) == set(REAL_SITES) and set(m.values()) == {"remote"}, "REMOTE everywhere (STM32 follow the keeper)",
            ", ".join(f"{k} {v}" for k, v in sorted(m.items())) or "no heartbeat")
    ch, mi, mo = _verified(obs, "chiller_1", mark), _verified(obs, "meter_in_2", mark), _verified(obs, "meter_out_1", mark)
    cold, hot = _verified(obs, "tank_cold_1", mark), _verified(obs, "tank_hot_1", mark)
    if not (ch and mi and mo and cold and hot):
        R.check(False, "verified feed", "no reading in 30 s: python scripts/demo.py jury start")
        obs.close()
        return
    v, t_drive = ch[-1][1], mi[-1][1].get("T_supply")
    on = v.get("duty") == 1.0 and (v.get("P_peltier") or 0) > 0
    R.check(on and isinstance(t_drive, (int, float)) and t_drive >= 46.0,
            "Peltier ON (relay) because T_drive >= 46 degC",
            f"T_drive {t_drive} degC, duty {v.get('duty')}, P_peltier {v.get('P_peltier')} W"
            + ("" if on else " -> tank too cold? python scripts/demo.py jury reset (refills the thermos)"))
    c0, c1 = cold[0][1].get("T_cold"), cold[-1][1].get("T_cold")
    R.check(isinstance(c0, (int, float)) and isinstance(c1, (int, float)) and c1 < c0 - 0.05,
            "T_cold falling (33 cl can on the Peltier)", f"{c0} -> {c1} degC in {cold[-1][0] - cold[0][0]:.0f} s")
    q1 = [q for _, x in mo if (q := _q(x)) is not None]
    q2 = [q for _, x in mi if (q := _q(x)) is not None]
    Q1, Q2 = (sum(q1) / len(q1) if q1 else None), (sum(q2) / len(q2) if q2 else None)
    loss = (Q1 - Q2) / Q1 * 100 if Q1 and Q2 else None
    R.check(loss is not None and SETTLE_LO <= loss <= SETTLE_HI, "Q1 = Q2 within the pipe loss (live, signed values)",
            f"Q1 {Q1:.1f} W, Q2 {Q2:.1f} W, loss {loss:.1f} % (tolerance {SETTLE_LO:g}..{SETTLE_HI:g} %)"
            if loss is not None else "no meter value")
    R.info(f"T_tank {hot[-1][1].get('T_top')} degC, T_drive {t_drive} degC, flow {mo[-1][1].get('flow')} L/min, "
           f"heater duty {_verified(obs, 'heater_1', mark)[-1][1].get('duty') if _verified(obs, 'heater_1', mark) else '?'} "
           "(LED only: no heating element)")
    s = L.db_query("SELECT * FROM settlements WHERE type='settlement' AND status='ok' ORDER BY period_start DESC LIMIT 1")
    ok = bool(s) and time.time() - s[0]["period_start"] < 600
    R.check(ok, "last settlement of pipe_12 OK", f"{s[0]['id']}: loss {json.loads(s[0]['record'])['loss_pct']} %, "
            f"{s[0]['state']}" if s else "none: wait for the next period (1 min)")
    b = L.db_query("SELECT * FROM batches WHERE state='anchored' ORDER BY period_start DESC LIMIT 1")
    if R.check(bool(b), "root anchored on Hedera", f"{b[0]['batch_id']} root {b[0]['root'][:16]}... seq {b[0]['hedera_seq']}"
               if b else "none yet"):
        R.info(L.hashscan_message(b[0]["hedera_topic"], b[0]["hedera_seq"]))
    obs.close()
    # the 24 h simulation panel (edge_ai), labelled as a simulation
    sys.path.insert(0, str(L.ROOT / "dashboard"))
    from argodash.sources import SIM24, read_sim24
    sim = read_sim24(L.ROOT / SIM24)
    R.check(sim is not None, "24 h SIMULATION (not a measurement): MPC vs fixed plan",
            f"electricity -{sim['saving_pct']:.0f} % ({sim['energy_wh']['mpc'] / 1000:.2f} kWh instead of "
            f"{sim['energy_wh']['fixed'] / 1000:.2f} kWh), {SIM24.as_posix()}" if sim else f"{SIM24} missing")
    ds = _dash_state()
    R.check(bool(ds and ds.get("sim24")), "dashboard: 'Simulation 24 h' panel (screen IA), badged SIMULATION",
            _dash_url() if ds else "dashboard not running: python scripts/demo.py dashboard")
    D.cmd_opcua(a, R)
    _event(D, "jury_act1", detail=f"Q1 {Q1:.0f} W ≈ Q2 {Q2:.0f} W" if Q1 and Q2 else "")
    _say(R, "phrase clé : « chaque valeur est signée par la carte, vérifiée, réglée et ancrée sur Hedera »")


# ----------------------------------------------------------------------------- tamper (3 slow steps)
def jury_tamper(a, R: L.Results, D) -> None:
    sys.path.insert(0, str(L.ROOT / "security"))
    import tempfile

    import verify as V
    from argosec.keys import Keyring
    from argosec.siteconfig import DEFAULT_MARGIN_PCT, load_site

    if not L.db_query("SELECT 1 FROM batches WHERE state='anchored' LIMIT 1"):
        R.check(False, "anchored batch", "none yet: python scripts/demo.py jury start, wait 1-2 min")
        return
    db_path = L.gateway_db()
    site = load_site(L.ROOT / L.ENV.get("SITE_JSON", "contract/site.example.json"))
    machine = "ambient_1"                         # T_amb of node 1: a value everyone understands
    kw = dict(site=site, keyring=Keyring.from_devices_json(L.ROOT / "security" / "devices.json"),
              topic=L.ENV.get("HEDERA_TOPIC_ID"), fetch=V.mirror_fetcher(L.ENV.get(
                  "HEDERA_MIRROR_URL", "https://testnet.mirrornode.hedera.com")),
              machine=machine, t_from=int(time.time()) - 600, t_to=None,
              margin_pct=float(L.ENV.get("SETTLEMENT_MARGIN_PCT", DEFAULT_MARGIN_PCT)))
    print("\n--- (a) the real database, checked against the roots on Hedera", flush=True)
    original = V.verify_db(db_path, **kw)
    n = len(original.anchored)
    R.check(original.verdict == "UNTOUCHED", f"(a) verify: {original.verdict}",
            f"{n} anchored period(s) of the last 10 min recomputed from the signed packets = Hedera roots")
    _event(D, "jury_tamper", phase="a", detail=f"base vérifiée : INTACTE ({n} période(s))")
    _pause(a, "(b) modifier une valeur dans une COPIE de la base")
    with tempfile.TemporaryDirectory(prefix="argonauts-tamper-") as tmp:
        copy = Path(tmp) / "tampered-copy.db"
        print("\n--- (b) one value changed in a COPY of the database (records and local root rewritten too)",
              flush=True)
        what = V.tamper_copy(db_path, copy, machine, site)
        R.check(True, "(b) COPY edited like a careful attacker", what)
        _event(D, "jury_tamper", phase="b", detail=what.split(", record")[0])
        _pause(a, "(c) vérifier la copie")
        print("\n--- (c) the edited copy, checked against the same Hedera roots", flush=True)
        tampered = V.verify_db(copy, **kw)
        failing = [{"id": r.batch_id, "kind": r.kind, "period_start": r.start, "reasons": r.reasons[:4]}
                   for r in tampered.anchored if not r.ok]
        ok = original.verdict == "UNTOUCHED" and tampered.verdict == "TAMPERED"
        R.check(ok, f"(c) verify the copy: {tampered.verdict}",
                f"{', '.join(f['id'] for f in failing)}: {failing[0]['reasons'][0] if failing and failing[0]['reasons'] else ''}")
    # the proof screen highlights the period (dashboard reads the 'tamper' event)
    _event(D, "tamper", original=original.verdict, tampered=tampered.verdict, changed=what, failing=failing, passed=ok)
    _event(D, "jury_tamper", phase="c", detail=f"copie : FALSIFIÉE ({', '.join(f['id'] for f in failing)})")
    R.info(f"original database untouched on disk: {db_path}")
    _say(R, "dashboard, écran Preuve : la période modifiée est surlignée « FALSIFIÉ »")


# ----------------------------------------------------------------------------- netcut
NETCUT = "jury.netcut"


def jury_netcut(a, R: L.Results, D) -> None:
    site, kid = "site1", D.KID["site1"]
    machines = sorted(m for m, i in D._machines().items() if i["site"] == site)
    sim = _simulated(D, site)
    obs = L.Observer()
    if a.onoff == "off":
        mark, t0 = obs.mark(), time.time()
        since = L.log_size("sim")
        if sim:
            L.control(cut=[site])
        else:
            _say(R, "débranchez le WiFi / le routeur de la carte 1 MAINTENANT")
        (L.STATE / NETCUT).write_text(json.dumps({"t0": t0}), encoding="utf-8")
        _event(D, "jury_netcut", phase="coupure", detail=f"{site} hors réseau")
        off = obs.wait(lambda s, d: s.endswith(".status") and isinstance(d, dict) and d.get("machine") in machines
                       and d.get("online") is False, 40, mark)
        R.check(off is not None, f"{site} OFFLINE on the dashboard", f"after {time.time() - t0:.0f} s (15 s without heartbeat)")
        if sim:
            ok = L.wait_log("sim", f"{kid} local_fallback", max(5.0, JURY_TTL_S + 20 - (time.time() - t0)), since)
            R.check(ok, "its STM32 in local_fallback (fixed schedule: pump 0.6 = 1.2 L/min)",
                    f"after {time.time() - t0:.0f} s (keeper ttl {JURY_TTL_S} s); on the board: the OLED shows it")
        else:
            time.sleep(max(0.0, JURY_TTL_S + 5 - (time.time() - t0)))
            _say(R, "l'OLED de la carte 1 doit afficher local_fallback, pompe 60 %")
        time.sleep(2)
        new = L.db_query("SELECT COUNT(*) AS n FROM readings WHERE site=? AND rx_ts > ?", (site, int((t0 + 3) * 1000)))
        ds = _dash_state()
        last = max(((ds or {}).get("machines", {}).get(m, {}).get("latest") or {}).get("ts") or 0 for m in machines)
        R.check(new[0]["n"] == 0 and (ds is None or last < (t0 + 3) * 1000),
                "nothing invented during the cut (no reading stored, dashboard keeps the last real value)",
                f"{new[0]['n']} reading(s) after the cut; dashboard last value {time.time() - last / 1000:.0f} s old"
                if ds else f"{new[0]['n']} reading(s) after the cut")
        _say(R, "phrase clé : « hors réseau, la carte se protège seule ; aucune donnée n'est inventée »")
    else:
        try:
            t0 = json.loads((L.STATE / NETCUT).read_text(encoding="utf-8"))["t0"]
        except (OSError, ValueError, KeyError):
            t0 = time.time()
        mark, t1 = obs.mark(), time.time()
        if sim:
            L.control(cut=[])
        else:
            _say(R, "rebranchez le WiFi de la carte 1")
        _event(D, "jury_netcut", phase="retour", detail=f"{site} reconnecté")
        on = obs.wait(lambda s, d: s.endswith(".status") and isinstance(d, dict) and d.get("machine") in machines
                      and d.get("online"), 30, mark)
        t_on = time.time()
        R.check(on is not None, f"{site} back ONLINE", f"{t_on - t1:.0f} s after the reconnection")
        first = obs.wait(lambda s, d: s.startswith(f"argonauts.{site}.") and s.endswith(".heartbeat")
                         and isinstance(d, dict) and "mode" in _vals(d), 10, mark)
        if first:
            R.info(f"first heartbeat after the cut: mode {_vals(first[2])['mode']}")
        back = obs.wait(lambda s, d: s.startswith(f"argonauts.{site}.") and s.endswith(".heartbeat")
                        and isinstance(d, dict) and _vals(d).get("mode") == "remote", 15, mark)
        dt = (back[0] - t_on) if back else None
        R.check(back is not None and dt <= 10.5, "REMOTE again within 10 s (next keep-alive)",
                f"{dt:.1f} s after it came back" if back else "no remote heartbeat in 15 s")
        gap = L.db_query("SELECT COUNT(*) AS n FROM readings WHERE site=? AND rx_ts > ? AND rx_ts < ?",
                         (site, int((t0 + 3) * 1000), int((t1 - 1) * 1000)))
        rej = obs.find(lambda s, d: s.endswith("security.reject") and isinstance(d, dict) and d.get("kid") == kid, mark)
        R.check(gap[0]["n"] == 0 and not rej, "no data invented for the cut, nothing rejected after it",
                f"{gap[0]['n']} reading(s) stored for the {t1 - t0:.0f} s off the network; the period is incomplete, "
                "not filled")
    obs.close()


# ----------------------------------------------------------------------------- SAFE: leak / overheat
def _safe_checks(R, obs, mark, reason: str, t0: float) -> bool:
    a = _alert(obs, "safety_trip", "raised", 25, mark, reason=reason)
    if not R.check(a is not None, f"node 1 in mode SAFE ({reason}), alert safety_trip on the dashboard",
                   f"{time.time() - t0:.0f} s, reason {a.get('reason') if a else '?'}" if a else "no safety_trip in 25 s"):
        return False
    st = obs.wait(lambda s, d: s.startswith("argonauts.site1.") and s.endswith(".status") and isinstance(d, dict)
                  and d.get("mode") == "safe", 10, mark)
    R.check(st is not None and st[2].get("trip") == reason, "status: mode safe with its trip",
            f"{st[2].get('machine')} trip {st[2].get('trip')}" if st else "")
    p1 = _wait_verified(obs, "pump_1", lambda v: v.get("duty") == 0.0, 15, mark)
    h1 = _wait_verified(obs, "heater_1", lambda v: v.get("duty") == 0.0, 15, mark)
    R.check(p1 is not None and h1 is not None, "pump 1 and heater command at 0 (latched)", "")
    pel = _wait_verified(obs, "chiller_1", lambda v: v.get("P_peltier") == 0.0, 20, mark)
    R.check(pel is not None, "P_peltier 0 W on node 2 (no drive flow: its flow gate)",
            f"duty {pel.get('duty')}" if pel else "Peltier still on after 20 s")
    return True


def jury_leak(a, R: L.Results, D) -> None:
    obs = L.Observer()
    mark, t0 = obs.mark(), time.time()
    if _simulated(D, "site1"):
        L.control(leak=True)
    else:
        _say(R, "versez quelques gouttes d'eau sur le capteur de fuite du bac (carte 1)")
    _event(D, "jury_leak", phase="fuite", detail="capteur de fuite mouillé : mode SAFE")
    if _safe_checks(R, obs, mark, "leak", t0):
        lk = _wait_verified(obs, "tank_hot_1", lambda v: v.get("leak") is True, 10, mark)
        R.check(lk is not None, "tank_hot_1.leak = true (signed by the board)", "")
    obs.close()
    _say(R, "phrase clé : « la carte coupe tout seule et reste verrouillée ; il faut un reset humain »")
    _say(R, "revenir : python scripts/demo.py jury reset")


def jury_overheat(a, R: L.Results, D) -> None:
    trip = _contract()["control"].get("T_safe_trip", 55)
    obs = L.Observer()
    time.sleep(6)
    if D._modes(obs, 0, ["site1"]).get("site1") == "safe":
        R.check(False, "node 1 not already in SAFE", "python scripts/demo.py jury reset first")
        obs.close()
        return
    mark, t0 = obs.mark(), time.time()
    sim = _simulated(D, "site1")
    if sim:
        L.control(kettle=True)
    else:
        _say(R, "plongez la sonde T_tank dans l'eau de la bouilloire")
    _event(D, "jury_overheat", phase="sonde", detail=f"sonde T_tank dans l'eau de la bouilloire (> {trip} °C)")
    hot = _wait_verified(obs, "tank_hot_1", lambda v: isinstance(v.get("T_top"), (int, float)) and v["T_top"] > trip,
                         25, mark)
    R.check(hot is not None, f"T_tank reading above control.T_safe_trip ({trip} degC)",
            f"T_top {hot['T_top']} degC (signed 5 s mean)" if hot else "")
    if _safe_checks(R, obs, mark, "overheat", t0):
        if sim:
            L.control(kettle=False)
        else:
            _say(R, "ressortez la sonde de la bouilloire")
        time.sleep(12)
        m = D._modes(obs, mark, ["site1"]).get("site1")
        R.check(m == "safe", "still SAFE with the probe back in the tank (latched until reset)", f"mode {m}")
    obs.close()
    _say(R, "revenir : python scripts/demo.py jury reset")


# ----------------------------------------------------------------------------- reset
def jury_reset(a, R: L.Results, D) -> None:
    obs = L.Observer()
    time.sleep(6)
    was_safe = D._modes(obs, 0, ["site1"]).get("site1") == "safe"
    mark, t0 = obs.mark(), time.time()
    c = L.control()
    if _simulated(D, "site1") or _simulated(D, "site2"):
        L.control(leak=False, kettle=False, cut=[], overclaim=0, twin_offset=0, stop=[],
                  refill=int(c.get("refill") or 0) + 1, refill_T=T_TANK_START, reset=int(c.get("reset") or 0) + 1)
    if any(s in _real(D) for s in REAL_SITES):
        _say(R, "séchez le capteur de fuite, sonde dans le thermos, remplissez le thermos (~54 °C), "
                "puis RESET de la carte 1")
    _event(D, "jury_reset", detail="injections effacées, reset STM32, ballon à 54 °C")
    R.check(True, "every injection cleared", "leak dry, probe in the tank, network on, no over-claim, no twin bias")
    if was_safe:
        cl = _alert(obs, "safety_trip", "cleared", 25, mark)
        R.check(cl is not None, "node 1 left mode SAFE (explicit reset)", f"now {cl.get('mode')}" if cl else "")
    m = _wait_modes(obs, D, REAL_SITES, "remote", 30, mark)
    R.check(set(m) == set(REAL_SITES) and set(m.values()) == {"remote"}, "every node back in REMOTE (green)",
            f"{time.time() - t0:.0f} s; " + ", ".join(f"{k} {v}" for k, v in sorted(m.items())))
    hot = _wait_verified(obs, "tank_hot_1", lambda v: isinstance(v.get("T_top"), (int, float))
                         and abs(v["T_top"] - T_TANK_START) < 0.8 and v.get("leak") is not True, 20, mark)
    R.check(hot is not None, f"thermos back at {T_TANK_START:g} degC", f"T_tank {hot['T_top']} degC" if hot else "")
    obs.close()


# ----------------------------------------------------------------------------- all
ALL = [("start", None), ("act1", None), ("tamper", None), ("netcut", "off"), ("netcut", "on"), ("leak", None),
       ("reset", None), ("overheat", None), ("reset", None)]


def jury_all(a, R: L.Results, D) -> None:
    import argparse
    times = []
    _event(D, "jury_all", detail="répétition complète")
    for action, onoff in ALL:
        name = action + (f" {onoff}" if onoff else "")
        print(f"\n=== jury {name} ===", flush=True)
        sub = L.Results()
        t = time.time()
        ns = argparse.Namespace(**{**vars(a), "action": action, "onoff": onoff, "step": False,
                                   "pause": min(getattr(a, "pause", 4.0), 2.0)})
        try:
            ACTIONS[action](ns, sub, D)
        except Exception as e:  # noqa: BLE001 - the rehearsal goes on, the step is a FAIL
            sub.check(False, f"jury {name}", f"{type(e).__name__}: {e}")
        times.append((name, time.time() - t, sub.ok, sum(1 for r in sub.rows if r[0]), len(sub.rows)))
        R.rows += sub.rows
    print("\n=== jury all: timings ===", flush=True)
    for name, dt, ok, npass, n in times:
        print(f"{'PASS' if ok else 'FAIL'}  {name:12} {dt:6.1f} s   {npass}/{n} checks", flush=True)
    print(f"      total {sum(x[1] for x in times) / 60:.1f} min", flush=True)


ACTIONS = {"start": jury_start, "act1": jury_act1, "tamper": jury_tamper, "netcut": jury_netcut,
           "leak": jury_leak, "overheat": jury_overheat, "reset": jury_reset, "all": jury_all}


def run(a, R: L.Results, D) -> None:
    """Entry point of `demo.py jury` (D = the demo module: its start/sim/opcua/event helpers)."""
    if a.action == "netcut" and a.onoff not in ("off", "on"):
        R.check(False, "jury netcut", "say off or on: python scripts/demo.py jury netcut off")
        return
    if a.action not in ("start", "all") and not L.pid_of("gateway"):
        R.check(False, "stack running", "python scripts/demo.py jury start")
        return
    ACTIONS[a.action](a, R, D)
