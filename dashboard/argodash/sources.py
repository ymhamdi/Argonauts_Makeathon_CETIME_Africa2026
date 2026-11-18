"""Where the dashboard's data comes from, all read-only:

* NATS, user `dashboard` (subscribe only; the password is read here from infra/.env and
  never leaves this process);
* the gateway's SQLite (opened read-only): chart history at start, and the last values
  when NATS is silent;
* the verifier (security/verify.py) on the live database, against the Hedera mirror node;
* local files written by the demo tools: planner / keeper logs, gateway/data/demo/events.jsonl
  (badconfig and tamper results, demo steps) and gateway/data/aas/aas.json.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import ssl
import time
from pathlib import Path
from typing import Any

from .state import DashState

log = logging.getLogger("argodash")

SUBJECTS = ("argonauts.*.*.verified", "argonauts.*.*.heartbeat", "argonauts.*.*.status",
            "argonauts.*.*.record", "argonauts.*.*.setpoint_request", "argonauts.*.*.setpoint",
            "argonauts.*.proof.status", "argonauts.*.settlement", "argonauts.*.settlement_sim",
            "argonauts.*.alert", "argonauts.*.security.reject")
SILENT_S = 15.0       # no NATS message for this long: last values from SQLite


# ---------------------------------------------------------------------------- NATS
async def run_nats(state: DashState, url: str, ca: Path, password: str, on_change) -> None:
    import nats

    async def on_msg(m):
        try:
            data = json.loads(m.data)
        except ValueError:
            return
        if state.handle(m.subject, data):
            on_change()

    async def disconnected():
        state.feed.update(nats=False)
        on_change()

    async def reconnected():
        state.feed.update(nats=True, nats_error=None)
        on_change()

    async def error_cb(e):
        state.feed["nats_error"] = type(e).__name__
        on_change()

    while True:
        try:
            ctx = ssl.create_default_context(cafile=str(ca))
            nc = await nats.connect(servers=[url], tls=ctx, user="dashboard", password=password,
                                    name="argonauts-dashboard", connect_timeout=5, allow_reconnect=True,
                                    max_reconnect_attempts=-1, reconnect_time_wait=2,
                                    disconnected_cb=disconnected, reconnected_cb=reconnected, error_cb=error_cb)
            for s in SUBJECTS:
                await nc.subscribe(s, cb=on_msg)
            state.feed.update(nats=True, nats_error=None)
            log.info("NATS connected to %s as dashboard (read-only), %d subjects", url, len(SUBJECTS))
            on_change()
            while not nc.is_closed:
                await asyncio.sleep(2)
        except Exception as e:  # noqa: BLE001 - NATS down: retry, the page shows it
            state.feed.update(nats=False, nats_error=f"{type(e).__name__}")
            on_change()
            log.warning("NATS: %s: %s (retry in 5 s)", type(e).__name__, str(e)[:120])
            await asyncio.sleep(5)


# ---------------------------------------------------------------------------- SQLite
def _ro(db_path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=2)
    db.row_factory = sqlite3.Row
    return db


class SqliteSource:
    """The gateway's database, read-only. `readings` holds only packets that passed every
    gateway check (rejects are never stored), so they are verified values too."""

    def __init__(self, db_path: Path):
        self.path = db_path
        self.last_id = 0

    def available(self) -> bool:
        return self.path.exists()

    def load_history(self, state: DashState, since_s: float) -> int:
        if not self.available():
            return 0
        n = 0
        db = _ro(self.path)
        try:
            t0 = int((time.time() - since_s) * 1000)
            rows = db.execute("SELECT id, site, machine, body, sig, kid, seq, ts, rx_ts FROM readings "
                              "WHERE rx_ts >= ? ORDER BY id", (t0,)).fetchall()
            for r in rows:
                n += self._reading(state, r)
            self.last_id = max([self.last_id] + [r["id"] for r in rows]) if rows else self._max_id(db)
            n += self._last_per_machine(state, db)
            self._proofs(state, db, since_s)
        finally:
            db.close()
        return n

    def _last_per_machine(self, state: DashState, db) -> int:
        """Machines with nothing in the window: their last stored reading (shown with its age)."""
        n = 0
        for m in state.idx:
            if m in state.latest:
                continue
            r = db.execute("SELECT id, site, machine, body, sig, kid, seq, ts, rx_ts FROM readings WHERE machine=? "
                           "ORDER BY id DESC LIMIT 1", (m,)).fetchone()
            if r:
                n += self._reading(state, r)
        return n

    def _max_id(self, db) -> int:
        r = db.execute("SELECT MAX(id) FROM readings").fetchone()
        return int(r[0] or 0)

    def _reading(self, state: DashState, r) -> int:
        env = {"v": 1, "kid": r["kid"], "body": r["body"], "sig": r["sig"],
               "verified": {"at": r["rx_ts"], "below_range": _below(state, r["machine"], r["body"])}}
        return int(state.handle(f"argonauts.{r['site']}.{r['machine']}.verified", env, r["rx_ts"], from_db=True))

    def _proofs(self, state: DashState, db, since_s: float) -> None:
        last = db.execute("SELECT MAX(period_start) FROM batches").fetchone()[0] or 0
        t0 = int(min(time.time(), last + 60) - since_s)      # the DB's last half hour, even if old
        for b in db.execute("SELECT * FROM batches WHERE period_start >= ? ORDER BY period_start", (t0,)):
            for rec in db.execute("SELECT record, leaf, batch_id, idx FROM records WHERE batch_id=?", (b["batch_id"],)):
                state.handle(f"argonauts.{b['site']}.x.record",
                             {"record": json.loads(rec["record"]), "leaf": rec["leaf"], "batch": rec["batch_id"],
                              "index": rec["idx"], "warming_up": _warm(db, b["site"], b["period_start"])},
                             from_db=True)
            hed = ({"topic": b["hedera_topic"], "seq": b["hedera_seq"], "tx": b["hedera_tx"]}
                   if b["hedera_seq"] is not None else None)
            state.handle(f"argonauts.{b['site']}.proof.status",
                         {"kind": "batch", "batch": b["batch_id"], "root": b["root"], "n": b["n"],
                          "state": b["state"], "hedera": hed, "neo4j": b["neo4j"],
                          "warming_up": _warm(db, b["site"], b["period_start"])}, from_db=True)
        for s in db.execute("SELECT * FROM settlements WHERE period_start >= ? ORDER BY period_start", (t0,)):
            rec = json.loads(s["record"])
            subj = "settlement_sim" if s["type"] == "settlement_sim" else "settlement"
            state.handle(f"argonauts.{s['to_site']}.{subj}", {"settlement": rec, "sha256": s["sha256"],
                                                              "state": s["state"]}, from_db=True)
            hed = ({"topic": s["hedera_topic"], "seq": s["hedera_seq"], "tx": s["hedera_tx"]}
                   if s["hedera_seq"] is not None else None)
            state.handle(f"argonauts.{s['to_site']}.proof.status",
                         {"kind": "settlement", "id": s["id"], "state": s["state"], "hedera": hed,
                          "status": s["status"], "sha256": s["sha256"], "type": s["type"]}, from_db=True)

    def poll_new(self, state: DashState) -> int:
        """While NATS is silent: the rows the gateway stored since (normally none: if NATS is
        down the gateway receives nothing either; this shows the last values with their age)."""
        if not self.available():
            return 0
        db = _ro(self.path)
        try:
            rows = db.execute("SELECT id, site, machine, body, sig, kid, seq, ts, rx_ts FROM readings WHERE id > ? "
                              "ORDER BY id LIMIT 5000", (self.last_id,)).fetchall()
            n = sum(self._reading(state, r) for r in rows)
            if rows:
                self.last_id = rows[-1]["id"]
            self._proofs(state, db, 1800)
            return n
        finally:
            db.close()


def _warm(db, site: str, start: int) -> bool:
    try:
        return db.execute("SELECT 1 FROM warmups WHERE site=? AND period_start=?", (site, start)).fetchone() is not None
    except sqlite3.OperationalError:
        return False


def _below(state: DashState, machine: str, body: str) -> list[str]:
    from argosec.siteconfig import below_range
    info = state.idx.get(machine)
    try:
        values = json.loads(body).get("values") or {}
    except ValueError:
        return []
    return below_range(info, values) if info else []


# ---------------------------------------------------------------------------- logs written by the demo tools
_PLAN = re.compile(r"^(\S+ \S+) INFO\s+edge_ai\.planner: plan (\S+) duties (\{.*?\}) solve ([\d.]+) s"
                   r"(?: slack (\{.*?\}))?(?: rules (\{.*?\}))?(?: modes (\{.*?\}))?")
# optional: the options the MPC compared, if the planner logs them (docs/dashboard-api.md)
_OPTIONS = re.compile(r"^(\S+ \S+) INFO\s+edge_ai\.planner: options (\{.*?\})(?: chosen '?([^']+?)'?)?\s*$")
_STANDIN = re.compile(r"^(\S+ \S+).*?(demo-plan-\S+|plan \S+)")
_KREJ = re.compile(r"^(\S+ \S+) WARNING\s+argogw\.keeper: REJECT argonauts\.(\w+)\.(\w+)\.setpoint_request: (\w+)")


def _tail(path: Path, max_bytes: int = 60_000) -> list[str]:
    try:
        with path.open("rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            return f.read().decode("utf-8", "replace").splitlines()[1:] if size > max_bytes \
                else f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []


def _ms(stamp: str) -> int | None:
    try:
        return int(time.mktime(time.strptime(stamp.split(",")[0], "%Y-%m-%d %H:%M:%S")) * 1000)
    except ValueError:
        return None


def _pyobj(s: str | None):
    if not s:
        return None
    try:
        return json.loads(s.replace("'", '"').replace("True", "true").replace("False", "false"))
    except ValueError:
        return None


def read_planner_log(path: Path, n: int = 8) -> list[dict]:
    out = []
    for line in _tail(path):
        o = _OPTIONS.match(line)
        if o and out:
            costs = _pyobj(o.group(2))
            if isinstance(costs, dict):
                out[-1]["options"] = {"costs": {str(k): v for k, v in costs.items() if isinstance(v, (int, float))},
                                      "chosen": o.group(3)}
            continue
        m = _PLAN.match(line)
        if m:
            out.append({"ts": _ms(m.group(1)), "plan_id": m.group(2), "duties": _pyobj(m.group(3)),
                        "solve_s": float(m.group(4)), "slack": _pyobj(m.group(5)), "rules": _pyobj(m.group(6)),
                        "modes": _pyobj(m.group(7))})
    return out[-n:]


def read_keeper_rejects(path: Path, n: int = 20) -> list[dict]:
    out = []
    for line in _tail(path):
        m = _KREJ.match(line)
        if m:
            out.append({"ts": _ms(m.group(1)), "site": m.group(2), "machine": m.group(3), "reason": m.group(4)})
    return out[-n:]


def read_events(path: Path, n: int = 40) -> list[dict]:
    out = []
    for line in _tail(path, 200_000):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict):
            out.append(e)
    return out[-n:]


SIM24 = Path("edge_ai") / "results" / "2026-11-16_v4" / "summary.json"


def read_sim24(path: Path) -> dict | None:
    """The edge_ai 24 h simulation (PlantSim in-process, fixed plan vs MPC): a SIMULATION,
    never a measurement. Only the numbers the panel shows, None if the file is missing or
    has no fixed + mpc runs."""
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        runs = {r["policy"]: r for r in d["runs"] if float(r.get("theta_scale", 1.0)) == 1.0}
        fixed, mpc = runs["fixed"]["metrics"], runs["mpc"]["metrics"]
        ef, em = float(fixed["energy_Wh"]["total"]), float(mpc["energy_Wh"]["total"])
        cf, cm = float(fixed["cost"]["tariff"]), float(mpc["cost"]["tariff"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return {"source": str(path.as_posix()), "kind": "simulation", "hours": d.get("hours"), "t0_utc": d.get("t0_utc"),
            "track": (d.get("provenance") or {}).get("track"), "tariff": d.get("tariff"), "command": d.get("command"),
            "energy_wh": {"fixed": round(ef, 1), "mpc": round(em, 1)},
            "saving_pct": round((ef - em) / ef * 100, 1) if ef else None,
            "cost": {"fixed": round(cf, 3), "mpc": round(cm, 3)},
            "cost_saving_pct": round((cf - cm) / cf * 100, 1) if cf else None,
            "in_band_pct": {p: round(100 * r["metrics"]["in_band_s"]["both"] / r["metrics"]["time_s"], 1)
                            for p, r in runs.items() if p in ("fixed", "mpc")},
            "T_top_max": {p: round(float(r["metrics"]["T_top_max"]), 2) for p, r in runs.items()
                          if p in ("fixed", "mpc")}}


# ---------------------------------------------------------------------------- verifier
class Verifier:
    """security/verify.py on the live database (read-only), against the Hedera mirror node:
    per anchored batch / settlement UNTOUCHED or TAMPERED with the reason. Mirror answers are
    cached (an anchored message never changes)."""

    def __init__(self, root: Path, env: dict[str, str]):
        self.root = root
        self.env = env
        self.cache: dict[tuple[str, int], dict] = {}
        self.last_key = None

    def run(self, state: DashState, window_s: float = 1800) -> None:
        import sys
        sys.path.insert(0, str(self.root / "security"))
        from argosec.siteconfig import load_site
        from verify import Keyring, mirror_fetcher, verify_db  # noqa: E402

        db = self.root / self.env.get("GATEWAY_DB", "gateway/data/argonauts.db")
        topic = self.env.get("HEDERA_TOPIC_ID")
        if not db.exists() or not topic:
            state.verify_meta.update(error="pas de base ou de topic Hedera configuré")
            return
        raw = mirror_fetcher(self.env.get("HEDERA_MIRROR_URL", "https://testnet.mirrornode.hedera.com"))

        def fetch(t: str, seq: int) -> dict:
            k = (t, seq)
            if k not in self.cache:
                msg = raw(t, seq)
                if not msg:
                    return msg                       # not on the mirror yet: ask again next time
                self.cache[k] = msg
            return self.cache[k]

        site = load_site(self.root / self.env.get("SITE_JSON", "contract/site.example.json"))
        keyring = Keyring.from_devices_json(self.root / "security" / "devices.json")
        try:
            rep = verify_db(db, site=site, keyring=keyring, topic=topic, fetch=fetch,
                            t_from=int(time.time() - window_s))
        except Exception as e:  # noqa: BLE001 - mirror unreachable etc.: shown, retried
            state.verify_meta.update(error=f"{type(e).__name__}: {str(e)[:120]}", ran_at=int(time.time() * 1000))
            state._touch()
            return
        net = self.env.get("HEDERA_NETWORK", "testnet")
        res = {}
        for r in rep.results:
            res[r.batch_id] = {"kind": r.kind, "ok": r.ok, "pending": r.pending, "flagged": r.flagged,
                               "reasons": r.reasons[:6], "root": r.root, "hedera_root": r.hedera_root,
                               "hedera_seq": r.hedera_seq, "n": r.n, "summary": r.summary,
                               "hashscan": (f"https://hashscan.io/{net}/transaction/{r.consensus}"
                                            if r.consensus else None)}
        state.verify = res
        state.verify_meta.update(ran_at=int(time.time() * 1000), verdict=rep.verdict, error=None)
        state._touch()


# ---------------------------------------------------------------------------- AAS (Ons's aas/ output)
def load_aas(path: Path) -> dict[str, Any] | None:
    """gateway/data/aas/aas.json (python -m aas build) -> types -> instances with their
    parameters (value, unit, source / estimated_by / to_measure) and variables."""
    try:
        env = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    sms = {s["id"]: s for s in env.get("submodels", [])}

    def q(el: dict) -> dict:
        return {x["type"]: x.get("value") for x in el.get("qualifiers", [])}

    def submodels(shell: dict) -> dict[str, dict]:
        out = {}
        for ref in shell.get("submodels", []):
            sid = ref["keys"][0]["value"]
            if sid in sms:
                out[sms[sid]["idShort"]] = sms[sid]
        return out

    def props(sm: dict | None) -> list[dict]:
        rows = []
        for el in (sm or {}).get("submodelElements", []):
            rows.append({"name": el["idShort"], "value": el.get("value"), **q(el),
                         "description": next((d["text"] for d in el.get("description", [])), None)})
        return rows

    types, insts = {}, []
    for sh in env.get("assetAdministrationShells", []):
        sm = submodels(sh)
        kind = sh.get("assetInformation", {}).get("assetKind")
        if kind == "Type":
            types[sh["id"]] = {"id": sh["id"], "name": sh["idShort"].removeprefix("Type_"),
                               "description": next((d["text"] for d in sh.get("description", [])), None),
                               "parameters": props(sm.get("TechnicalData")),
                               "variables": props(sm.get("OperationalData")), "instances": []}
        else:
            plate = {p["name"]: p["value"] for p in props(sm.get("Nameplate"))}
            insts.append({"id": sh["id"], "name": sh["idShort"],
                          "type": (sh.get("derivedFrom") or {}).get("keys", [{}])[0].get("value"),
                          "nameplate": plate, "parameters": props(sm.get("TechnicalData")),
                          "energy_model": props(sm.get("EnergyModel"))})
    for i in insts:
        if i["type"] in types:
            types[i["type"]]["instances"].append(i)
    return {"types": sorted(types.values(), key=lambda t: t["name"]), "path": str(path),
            "built_at": int(path.stat().st_mtime * 1000)}
