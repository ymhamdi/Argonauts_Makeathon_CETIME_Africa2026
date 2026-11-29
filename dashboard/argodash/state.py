"""Dashboard state: every message the read-only `dashboard` NATS user receives, turned into
what the screens show. No I/O here (NATS, SQLite and files live in sources.py), so the
message handling is tested on its own (dashboard/tests/test_state.py).

Rules (docs/dashboard-api.md):
* live values come from `*.verified` only; a rejected packet is an event, never a value;
* the twin (site3, `source: simulated`) is kept apart and never added to real totals;
* nothing is invented: a value nobody sent stays absent (the browser shows
  "en attente de données").
"""
from __future__ import annotations

import json
import math
import time
from collections import Counter, OrderedDict, deque
from typing import Any, Callable

from argosec.siteconfig import machine_index, site_index

try:                                   # the gateway's CUSUM law and pairing (curve = alert logic)
    from argogw.twin import CUSUM_CLEAR, PAIR_MS, cusum_step
except ImportError:                    # gateway package not installed: same law, kept in sync by a test
    CUSUM_CLEAR = 0.5
    PAIR_MS = 2500

    def cusum_step(s, residual, margin, threshold, clip=math.inf):
        return min(1.5 * threshold, max(0.0, s + min(abs(residual), clip) - margin))

HISTORY_S = 900            # history kept per series (s of message time)
ONLINE_HB_S = 15.0         # no heartbeat for this long: offline (the gateway uses 15 s too)
STATUS_FRESH_S = 45.0      # `.status` is republished every 30 s
TWIN_FRESH_MS = 15_000     # twin and real values compared only if at most 15 s apart (gateway: same)
TWIN_PAIR_MS = min(TWIN_FRESH_MS, PAIR_MS)   # ...and of the same 5 s window (gateway: argogw.twin.PAIR_MS)
KEEP_BATCHES = 40
KEEP_SETTLEMENTS = 40
KEEP_ALERTS = 150
KEEP_REJECTS = 150
KEEP_PLANS = 12


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def parse_subject(subject: str) -> tuple[str, str | None, str] | None:
    """argonauts.<site>.<machine>.<kind> | argonauts.<site>.<kind> -> (site, machine, kind)."""
    p = subject.split(".")
    if len(p) < 3 or p[0] != "argonauts":
        return None
    site = p[1]
    if len(p) == 3:
        return site, None, p[2]                       # settlement, settlement_sim, alert
    if len(p) == 4 and (p[2], p[3]) in (("proof", "status"), ("security", "reject")):
        return site, None, f"{p[2]}.{p[3]}"
    if len(p) == 4:
        return site, p[2], p[3]
    return None


class DashState:
    def __init__(self, dep: dict[str, Any], *, history_s: float = HISTORY_S,
                 clock: Callable[[], float] = time.time):
        self.dep = dep
        self.clock = clock
        self.history_ms = int(history_s * 1000)
        self.idx = machine_index(dep)
        self.sites = site_index(dep)
        self.version = 0                                   # bumped on every change
        self.latest: dict[str, dict] = {}                  # machine -> last verified reading
        self.series: dict[str, deque] = {}                 # machine | "gap:<twin>" -> (ts_ms, {var: value})
        self.status: dict[str, dict] = {}                  # machine -> gateway `.status`
        self.hb: dict[str, dict] = {}                      # machine -> {rx, ts, mode}
        self.batches: OrderedDict[str, dict] = OrderedDict()
        self.settlements: OrderedDict[str, dict] = OrderedDict()
        self.alerts: deque = deque(maxlen=KEEP_ALERTS)
        self._alert_keys: deque = deque(maxlen=KEEP_ALERTS * 2)
        self.active: dict[str, dict] = {}                  # raised and not yet cleared
        self.rejects: deque = deque(maxlen=KEEP_REJECTS)
        self.reject_counts: Counter = Counter()
        self.requests: dict[str, dict] = {}                # actuator -> last setpoint_request
        self.setpoints: dict[str, dict] = {}               # actuator -> last setpoint (real machines)
        self.twin_setpoints: dict[str, dict] = {}          # twin actuator -> mirrored setpoint
        self.plans: OrderedDict[str, dict] = OrderedDict()
        self.planner: dict[str, Any] = {"kind": None, "log": [], "keeper_rejects": []}
        self.plan_count = 0                                # distinct plans seen since the dashboard started
        self.verify: dict[str, dict] = {}                  # batch / settlement id -> verifier result
        self.verify_meta: dict[str, Any] = {"ran_at": None, "verdict": None, "error": None}
        self.tamper_demo: dict | None = None
        self.demo_events: deque = deque(maxlen=40)
        self.gaps: dict[str, dict[str, dict]] = {}         # twin -> var -> {diff, threshold, measured, simulated, ts}
        self.cusum: dict[str, dict[str, dict]] = {}        # twin -> var -> {s, threshold, margin, ts}
        self.feed: dict[str, Any] = {"nats": False, "nats_error": None, "last_msg": None, "mode": "attente",
                                     "db_at": None}
        self._pending_points: list[tuple[str, int, dict]] = []
        # twin pairs: what is compared, with the twin site's threshold per unit
        self.twin_of = {m: i["twin_of"] for m, i in self.idx.items() if i["twin_of"]}
        self.twins_of: dict[str, list[str]] = {}
        for t, m in self.twin_of.items():
            self.twins_of.setdefault(m, []).append(t)
        self.compared: dict[str, dict[str, dict]] = {}
        for t, m in self.twin_of.items():
            site = self.sites[self.idx[t]["site"]]
            thr = site.get("divergence_thresholds", {})
            cus = site.get("drift_cusum", {})
            mine, theirs = self.idx[t]["variables"], self.idx[m]["variables"]
            self.compared[t] = {v: {"unit": u, "threshold": float(thr[u]),
                                    "cusum": cus.get(u)}
                                for v, u in mine.items() if theirs.get(v) == u and u in thr}

    # ------------------------------------------------------------------ helpers
    def _now_ms(self) -> int:
        return int(self.clock() * 1000)

    def _touch(self) -> None:
        self.version += 1

    def _point(self, key: str, ts: int, values: dict) -> None:
        dq = self.series.setdefault(key, deque())
        if dq and ts < dq[-1][0]:                     # late (buffered) point: keep the series sorted
            items = sorted([*dq, (ts, values)], key=lambda x: x[0])
            dq.clear()
            dq.extend(items)
        else:
            dq.append((ts, values))
        while dq and dq[-1][0] - dq[0][0] > self.history_ms:
            dq.popleft()
        self._pending_points.append((key, ts, values))

    def take_points(self) -> list[tuple[str, int, dict]]:
        """New chart points since the last call (pushed to the browsers)."""
        out, self._pending_points = self._pending_points, []
        return out

    def _alert(self, a: dict, key: str) -> None:
        if key in self._alert_keys:
            return                                     # same alert on site1 and site2 (or site1 and site3)
        self._alert_keys.append(key)
        self.alerts.appendleft(a)

    # ------------------------------------------------------------------ entry point
    def handle(self, subject: str, data: Any, rx_ms: int | None = None, *, from_db: bool = False) -> bool:
        """One NATS message. Returns True if it changed what the screens show."""
        p = parse_subject(subject)
        if p is None or not isinstance(data, dict):
            return False
        rx = rx_ms if rx_ms is not None else self._now_ms()
        if not from_db:
            self.feed["last_msg"] = rx
        site, machine, kind = p
        fn = {"verified": self._verified, "heartbeat": self._heartbeat, "status": self._status,
              "record": self._record, "proof.status": self._proof, "settlement": self._settlement,
              "settlement_sim": self._settlement, "alert": self._alert_msg,
              "security.reject": self._reject, "setpoint_request": self._request,
              "setpoint": self._setpoint}.get(kind)
        if fn is None:
            return False
        try:
            changed = fn(site, machine, data, rx)
        except (KeyError, TypeError, ValueError):
            return False                               # malformed message: ignored, never shown as data
        if changed:
            self._touch()
        return bool(changed)

    # ------------------------------------------------------------------ telemetry
    def _verified(self, site, machine, d, rx) -> bool:
        if machine not in self.idx:
            return False
        body = json.loads(d["body"]) if isinstance(d.get("body"), str) else d.get("body")
        if not isinstance(body, dict) or body.get("machine") != machine:
            return False
        values = {k: v for k, v in (body.get("values") or {}).items() if v is None or isinstance(v, (bool, int, float))}
        ts = int(body.get("ts") or d.get("ts") or rx)
        ver = d.get("verified") or {}
        prev = self.latest.get(machine)
        if prev and prev["seq"] is not None and body.get("seq") is not None and body["seq"] <= prev["seq"] \
                and body.get("device") == prev["kid"]:
            self._point(machine, ts, values)           # backfill after a network cut: chart only
            return True
        self.latest[machine] = {"ts": ts, "at": ver.get("at", rx), "rx": rx, "values": values,
                                "below_range": list(ver.get("below_range") or []),
                                "seq": body.get("seq"), "kid": body.get("device"),
                                "source": body.get("source"), "contract_hash": ver.get("contract_hash")}
        self._point(machine, ts, values)
        if self.idx[machine]["type"] == "heater" and "cutoff_tripped" in values:
            self._cutoff(site, machine, bool(values["cutoff_tripped"]), ts)
        self._twin_gap(machine, ts, set(values))
        return True

    def _cutoff(self, site, machine, tripped: bool, ts: int) -> None:
        key = f"cutoff:{machine}"
        if tripped and key not in self.active:
            a = {"type": "cutoff_tripped", "state": "raised", "severity": "critical", "site": site,
                 "machine": machine, "ts": ts, "source": "verified"}
            self.active[key] = a
            self._alert(a, f"{key}:{ts}")
        elif not tripped and key in self.active:
            self.active.pop(key)
            self._alert({"type": "cutoff_tripped", "state": "cleared", "severity": "info", "site": site,
                         "machine": machine, "ts": ts, "source": "verified"}, f"{key}:clear:{ts}")

    def _twin_gap(self, machine: str, ts: int, fresh: set[str] = frozenset()) -> None:
        pairs = ([(machine, self.twin_of[machine])] if machine in self.twin_of
                 else [(t, machine) for t in self.twins_of.get(machine, [])])
        for twin, real in pairs:
            a, b = self.latest.get(twin), self.latest.get(real)
            if not a or not b or abs(a["ts"] - b["ts"]) > TWIN_PAIR_MS:
                continue                                    # not the same window: wait for the other side
            point = {}
            for var, spec in self.compared[twin].items():
                va, vb = a["values"].get(var), b["values"].get(var)
                if not (_num(va) and _num(vb)):
                    continue
                diff = round(va - vb, 4)
                g = {"diff": diff, "threshold": spec["threshold"], "unit": spec["unit"], "measured": vb,
                     "simulated": va, "ts": max(a["ts"], b["ts"]), "real": real}
                self.gaps.setdefault(twin, {})[var] = g
                point[var] = diff
                c = spec.get("cusum")
                if c and var in fresh:      # one step per twin reading at its first comparison, like the gateway
                    self._cusum_step(twin, var, diff, c, spec["threshold"], a["ts"])
                if c and var in self.cusum.get(twin, {}):
                    point[f"cusum:{var}"] = self.cusum[twin][var]["s"]
            if point:
                self._point(f"gap:{twin}", max(a["ts"], b["ts"]), point)

    def _cusum_step(self, twin: str, var: str, r: float, c: dict, div_thr: float, ts: int) -> None:
        """One-sided CUSUM on |real - twin|, the gateway's law (argogw.twin.cusum_step): the
        dashboard draws the curve, the gateway raises the twin_drift alert."""
        st = self.cusum.setdefault(twin, {}).setdefault(var, {"s": 0.0, "ts": ts, "n": 0})
        if ts <= st["ts"] and st["n"]:
            return                                         # replayed / buffered twin reading
        h, k = float(c["threshold"]), float(c["margin"])
        st["s"] = round(cusum_step(st["s"], r, k, h, div_thr), 4)
        st["over"] = st["s"] > h or (st.get("over", False) and st["s"] >= CUSUM_CLEAR * h)
        st.update(ts=ts, n=st["n"] + 1, margin=k, threshold=h)

    def _heartbeat(self, site, machine, d, rx) -> bool:
        if machine not in self.idx:
            return False
        body = json.loads(d["body"]) if isinstance(d.get("body"), str) else {}
        mode = (body.get("values") or {}).get("mode")
        self.hb[machine] = {"rx": rx, "ts": body.get("ts"), "mode": mode if isinstance(mode, str) else None}
        return True

    def _status(self, site, machine, d, rx) -> bool:
        if machine not in self.idx:
            return False
        self.status[machine] = {"online": bool(d.get("online")), "last_seen": d.get("last_seen"),
                                "mode": d.get("mode"), "ts": d.get("ts") or rx, "rx": rx}
        return True

    # ------------------------------------------------------------------ proofs
    def _batch(self, bid: str) -> dict:
        b = self.batches.get(bid)
        if b is None:
            site, _, start = bid.rpartition(":")
            b = {"batch": bid, "site": site, "period_start": int(start) if start.isdigit() else None,
                 "records": {}, "state": None, "root": None, "n": None, "hedera": None, "warming_up": False}
            self.batches[bid] = b
            while len(self.batches) > KEEP_BATCHES:
                self.batches.pop(min(self.batches, key=lambda k: self.batches[k].get("period_start") or 0))
        return b

    def _record(self, site, machine, d, rx) -> bool:
        rec = d["record"]
        b = self._batch(d["batch"])
        b["period_end"] = rec.get("period_end")
        b["records"][rec["machine"]] = {"n": rec.get("n"), "kwh": rec.get("kwh") or {},
                                        "estimated": rec.get("estimated") or {}, "shared": rec.get("shared") or {},
                                        "leaf": d.get("leaf"), "seq_first": rec.get("seq_first"),
                                        "seq_last": rec.get("seq_last")}
        b["warming_up"] = b["warming_up"] or bool(d.get("warming_up"))
        return True

    def _proof(self, site, machine, d, rx) -> bool:
        if d.get("kind") == "batch":
            b = self._batch(d["batch"])
            for k in ("root", "n", "state", "hedera", "neo4j", "attempts", "ts"):
                if k in d:
                    b[k] = d[k]
            b["warming_up"] = b["warming_up"] or bool(d.get("warming_up"))
            return True
        if d.get("kind") == "settlement":
            s = self._settle(d["id"])
            for k in ("state", "hedera", "sha256", "status", "neo4j", "type", "pipe"):
                if k in d:
                    s[k] = d[k]
            return True
        return False

    def _settle(self, sid: str) -> dict:
        s = self.settlements.get(sid)
        if s is None:
            s = {"id": sid}
            self.settlements[sid] = s
            while len(self.settlements) > KEEP_SETTLEMENTS:
                self.settlements.pop(min(self.settlements, key=lambda k: int(k.rpartition(":")[2] or 0)
                                         if k.rpartition(":")[2].isdigit() else 0))
        return s

    def _settlement(self, site, machine, d, rx) -> bool:
        body = d["settlement"]
        s = self._settle(body["id"])
        s.update({k: body.get(k) for k in ("type", "pipe", "kind", "carrier", "status", "reason", "e_sent_kwh",
                                           "e_received_kwh", "loss_pct", "tolerance_pct", "margin_pct",
                                           "expected_loss_pct", "period_start", "period_end", "lambda")})
        s["sent"] = {k: (body.get("sent") or {}).get(k) for k in ("site", "meter", "n", "below_range", "kwh")}
        s["received"] = {k: (body.get("received") or {}).get(k) for k in ("site", "meter", "n", "below_range",
                                                                            "kwh", "source")}
        s["sha256"] = d.get("sha256", s.get("sha256"))
        if d.get("state") and s.get("state") in (None, "pending"):
            s["state"] = d["state"]
        return True

    # ------------------------------------------------------------------ alerts / rejects
    def _alert_msg(self, site, machine, d, rx) -> bool:
        t = d.get("type")
        if not isinstance(t, str):
            return False
        a = dict(d)
        a.setdefault("ts", rx)
        a.setdefault("severity", "warning")
        a["subject_site"] = site
        if t in ("twin_divergence", "twin_drift"):
            key = f"{t}:{d.get('twin')}:{d.get('variable')}"
            if d.get("state") == "raised":
                self.active[key] = a
            else:
                self.active.pop(key, None)
            dedupe = f"{key}:{d.get('state')}:{d.get('ts')}"
        elif t == "descaling":                       # the planner's health alert (edge_ai/health.py)
            key = f"{t}:{site}:{d.get('machine')}:{d.get('variable')}"
            if d.get("state") == "raised":
                self.active[key] = a
            else:
                self.active.pop(key, None)
            dedupe = f"{key}:{d.get('state')}:{d.get('ts')}"
        elif t == "settlement_mismatch":
            dedupe = f"{t}:{d.get('settlement')}"
        else:
            dedupe = f"{t}:{site}:{d.get('ts')}"
        self._alert(a, dedupe)
        return True

    def _reject(self, site, machine, d, rx) -> bool:
        r = {"site": site, "kid": d.get("kid"), "subject": d.get("subject"), "reason": d.get("reason"),
             "ts": d.get("ts") or rx}
        self.rejects.appendleft(r)
        self.reject_counts[str(r["reason"])] += 1
        self._alert({"type": "security_reject", "severity": "warning", **r}, f"rej:{r['kid']}:{r['ts']}:{r['reason']}")
        return True

    # ------------------------------------------------------------------ setpoints
    def _request(self, site, machine, d, rx) -> bool:
        if not _num(d.get("value")):
            return False
        self.requests[machine] = {"value": d["value"], "plan_id": d.get("plan_id"), "ts": d.get("ts") or rx,
                                  "ttl_s": d.get("ttl_s")}
        pid = d.get("plan_id") or f"sans-id:{d.get('ts')}"
        p = self.plans.get(pid)
        if p is None:
            p = {"plan_id": pid, "ts": d.get("ts") or rx, "duties": {}, "applied": {}}
            self.plans[pid] = p
            self.plan_count += 1
            while len(self.plans) > KEEP_PLANS:
                self.plans.popitem(last=False)
        p["duties"][machine] = d["value"]
        return True

    def _setpoint(self, site, machine, d, rx) -> bool:
        sp = {k: d.get(k) for k in ("value", "setpoint_id", "plan_id", "valid_until", "ttl_s", "ts", "mirror_of")}
        sp["rx"] = rx
        if d.get("mirror_of"):
            self.twin_setpoints[machine] = sp
            return True
        self.setpoints[machine] = sp
        p = self.plans.get(d.get("plan_id"))
        if p is not None and machine in p["duties"]:
            p["applied"][machine] = d.get("setpoint_id")
        return True

    def keeper_rejects(self, lines: list[dict]) -> None:
        """REJECT lines from the keeper log (the reply to a request is not on the dashboard feed)."""
        if lines != self.planner["keeper_rejects"]:
            self.planner["keeper_rejects"] = lines
            self._touch()

    def planner_log(self, kind: str | None, lines: list[dict]) -> None:
        if kind != self.planner["kind"] or lines != self.planner["log"]:
            self.planner.update(kind=kind, log=lines)
            self._touch()

    def demo_events_update(self, events: list[dict]) -> None:
        """gateway/data/demo/events.jsonl (written by scripts/demo.py): demo steps, and the
        results that never go over NATS: badconfig (offline type-check) and the tamper
        check on a COPY of the database."""
        known = {(e.get("ts"), e.get("kind")) for e in self.demo_events}
        new = [e for e in events if (e.get("ts"), e.get("kind")) not in known]
        if not new:
            return
        for e in new:
            self.demo_events.appendleft(e)
            if e.get("kind") == "badconfig":
                self._alert({"type": "config_rejected", "severity": "warning", "ts": e.get("ts"),
                             "file": e.get("file"), "reasons": e.get("reasons", []),
                             "accepted": e.get("accepted", False)}, f"cfg:{e.get('ts')}")
            elif e.get("kind") == "tamper":
                self.tamper_demo = e
            elif e.get("kind") == "leak" and e.get("phase") in ("raised", "cleared"):
                # node 1's leak sensor: the board's own SAFE stop, reported by its HIL bridge
                site = e.get("site") or "site1"
                key = f"leak:{site}"
                a = {"type": "leak_detected", "state": e["phase"], "site": site, "machine": e.get("machine"),
                     "ts": e.get("ts"), "severity": "critical" if e["phase"] == "raised" else "info",
                     "source": "board"}
                if e["phase"] == "raised":
                    self.active[key] = a
                else:
                    self.active.pop(key, None)
                self._alert(a, f"{key}:{e['phase']}:{e.get('ts')}")
        self._touch()

    # ------------------------------------------------------------------ derived views
    def machine_online(self, m: str, now_ms: int) -> bool | None:
        h, s = self.hb.get(m), self.status.get(m)
        if h and now_ms - h["rx"] <= ONLINE_HB_S * 1000:
            return True
        if s and now_ms - s["rx"] <= STATUS_FRESH_S * 1000:
            return s["online"]
        if h or s:
            return False
        lt = self.latest.get(m)
        if lt and self.feed["mode"] == "sqlite":
            return None                               # from the local DB only: we cannot tell
        return None

    def site_mode(self, site: str) -> dict:
        best = None
        for m, h in self.hb.items():
            if self.idx[m]["site"] == site and h["mode"] and (best is None or h["rx"] > best[1]):
                best = (h["mode"], h["rx"])
        if best:
            return {"mode": best[0], "rx": best[1]}
        for m, s in self.status.items():
            if self.idx[m]["site"] == site and s.get("mode"):
                return {"mode": s["mode"], "rx": s["rx"]}
        return {"mode": None, "rx": None}

    def plan_view(self, p: dict, now_ms: int) -> dict:
        out = {}
        rej = self.planner["keeper_rejects"]
        for m, v in p["duties"].items():
            if m in p["applied"]:
                st = "acceptée"
            elif any(r.get("machine") == m and (r.get("ts") or 0) >= p["ts"] - 2000 for r in rej):
                st = "refusée"
            elif now_ms - p["ts"] > 20_000:
                st = "sans confirmation"
            else:
                st = "en attente"
            out[m] = {"value": v, "state": st, "setpoint_id": p["applied"].get(m)}
        return {"plan_id": p["plan_id"], "ts": p["ts"], "machines": out}

    def summary(self) -> dict:
        now = self._now_ms()
        machines = {}
        for m, info in self.idx.items():
            lt = self.latest.get(m)
            machines[m] = {"online": self.machine_online(m, now), "latest": lt,
                           "status": self.status.get(m), "hb_mode": (self.hb.get(m) or {}).get("mode")}
        sites = {s: {"mode": self.site_mode(s)} for s in self.sites}
        plans = [self.plan_view(p, now) for p in reversed(self.plans.values())]
        stats = {"accepted": sum(1 for p in plans for x in p["machines"].values() if x["state"] == "acceptée"),
                 "rejected": sum(1 for p in plans for x in p["machines"].values() if x["state"] == "refusée")}
        return {
            "now": now, "version": self.version, "feed": dict(self.feed),
            "machines": machines, "sites": sites,
            "batches": sorted(self.batches.values(), key=lambda b: (b.get("period_start") or 0, b["site"]), reverse=True),
            "settlements": sorted(self.settlements.values(), key=lambda s: (s.get("period_start") or 0, s["id"]),
                                  reverse=True),
            "alerts": list(self.alerts), "active": list(self.active.values()),
            "rejects": list(self.rejects), "reject_counts": dict(self.reject_counts),
            "requests": self.requests, "setpoints": self.setpoints, "twin_setpoints": self.twin_setpoints,
            "plans": plans, "plan_stats": stats, "plan_count": self.plan_count, "planner": self.planner,
            "verify": self.verify, "verify_meta": self.verify_meta, "tamper_demo": self.tamper_demo,
            "demo_events": list(self.demo_events), "gaps": self.gaps, "cusum": self.cusum,
        }

    def series_snapshot(self) -> dict[str, list]:
        return {k: [[t, v] for t, v in dq] for k, dq in self.series.items()}
