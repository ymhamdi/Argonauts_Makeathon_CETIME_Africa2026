"""Setpoint keeper: the planner decides, the keeper keeps the STM32s fed.

    python -m argogw.keeper               # NATS user `controller` (NATS_PASS_CONTROLLER in infra/.env)

  planner (MPC / fixed schedule, NATS user `planner`, any rate)
     │  argonauts.<site>.<machine>.setpoint_request   {"value": 0.72, "ttl_s": 900, "plan_id": "..."}
     ▼
  keeper: validate against site.json (known actuator of that site, var duty, 0 <= value <= 1, ttl)
     │  argonauts.<site>.<machine>.setpoint           immediately on a change, then every 10 s
     ▼                                                (control.setpoint_keepalive_s)
  ESP32 -> STM32 setpoint frame (docs/uart.md section 5): remote while they keep coming

A machine's setpoint is republished until its request expires: `ttl_s` of the request,
at most `control.setpoint_request_stale_s` (900 s = 15 min) after it arrived. Then the
keeper STOPS republishing it, so 60 s later the STM32 falls back to local_fallback on
purpose instead of following a stale plan. Twins (`twin_of` in site.json) get the same
setpoint as their real machine (mirrored), so the twin runs the same plan; the planner
does not address them. Every change, expiry and rejection is logged; a request sent with
a reply subject (nats `request()`) gets {"ok": true, ...} or {"ok": false, "reason": ...}.

Demo option (dev mode only, ARGONAUTS_DEV=1): `--ttl-s 30` tells the STM32s ttl_s 30 instead
of control.setpoint_timeout_s (60), so a board falls back to local_fallback 30 s after the last
keep-alive (jury netcut demo). A frame's ttl_s can only SHORTEN the firmware's timeout (control.c),
never lengthen it; the contract keeps 60 s. Refused outside dev mode.

The keeper keeps no state on disk: after a restart it waits for the planner's next
request (the boards meanwhile go to local_fallback after 60 s, by design).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import ssl
import sys
import time
from dataclasses import dataclass, field
from typing import Any

from argosec.envfile import load_env, repo_path
from argosec.siteconfig import load_site, machine_index, site_index, validate_site

from .config import _truthy

log = logging.getLogger("argogw.keeper")
REQUEST_KEYS = {"var", "value", "ttl_s", "ts", "plan_id"}
MAX_FUTURE_MS = 60_000      # a request stamped further ahead than this: the planner's clock is wrong
Pub = tuple[str, bytes]


@dataclass
class Active:
    value: float
    setpoint_id: int
    received_ms: int
    until_ms: int
    plan_id: str | None
    last_sent_ms: int = field(default=-(10 ** 15))


class Rejected(Exception):
    def __init__(self, reason: str, detail: str = ""):
        super().__init__(reason)
        self.reason, self.detail = reason, detail


class SetpointKeeper:
    """Pure logic (no I/O): request() and tick() return what to publish."""

    def __init__(self, dep: dict[str, Any], ttl_s: float | None = None):
        """ttl_s: what the STM32s are told instead of control.setpoint_timeout_s (demo: shorter
        only, at least two keep-alives so one lost keep-alive never drops a board)."""
        idx = machine_index(dep)
        c = dep["control"]
        self.keepalive_ms = int(c["setpoint_keepalive_s"] * 1000)
        self.ttl_s = c["setpoint_timeout_s"]                 # what the STM32 is told (60 s)
        if ttl_s is not None:
            if not 2 * c["setpoint_keepalive_s"] <= ttl_s <= c["setpoint_timeout_s"]:
                raise ValueError(f"ttl_s {ttl_s:g} must be in [{2 * c['setpoint_keepalive_s']:g}, "
                                 f"{c['setpoint_timeout_s']:g}] s (it can only shorten the STM32 timeout)")
            self.ttl_s = int(ttl_s) if float(ttl_s).is_integer() else ttl_s
        self.stale_s = c["setpoint_request_stale_s"]         # cap of a request's validity (900 s)
        self.site_of = {m: i["site"] for m, i in idx.items()}
        self.actuators = {m for m, i in idx.items() if "duty" in i["variables"]}
        self.real = {s["id"] for s in site_index(dep).values() if s["source"] == "measured"}
        self.twin_of = {m: i["twin_of"] for m, i in idx.items() if i.get("twin_of")}
        self.twins: dict[str, list[str]] = {}
        for t, m in self.twin_of.items():
            if t in self.actuators:
                self.twins.setdefault(m, []).append(t)
        self.active: dict[str, Active] = {}
        self._id = 0

    # ------------------------------------------------------------------ requests
    def _validate(self, subject: str, data: bytes, now_ms: int) -> tuple[str, float, int, str | None]:
        parts = subject.split(".")
        if len(parts) != 4 or parts[0] != "argonauts" or parts[3] != "setpoint_request":
            raise Rejected("bad_subject", subject)
        site, machine = parts[1], parts[2]
        if machine not in self.site_of:
            raise Rejected("unknown_machine", f"{machine} is not in site.json")
        if self.site_of[machine] != site:
            raise Rejected("wrong_site", f"{machine} belongs to {self.site_of[machine]}, not {site}")
        if machine in self.twin_of:
            raise Rejected("twin_machine", f"{machine} follows {self.twin_of[machine]}'s setpoint (mirrored)")
        if machine not in self.actuators:
            raise Rejected("not_an_actuator", f"{machine} has no duty")
        if site not in self.real:
            raise Rejected("not_an_actuator", f"{site} is not a measured site")
        try:
            req = json.loads(data)
        except (ValueError, UnicodeDecodeError):
            raise Rejected("malformed", "not JSON") from None
        if not isinstance(req, dict):
            raise Rejected("malformed", "not a JSON object")
        extra = set(req) - REQUEST_KEYS
        if extra:
            raise Rejected("malformed", f"unknown field(s) {sorted(extra)}; allowed: {sorted(REQUEST_KEYS)}")
        if req.get("var", "duty") != "duty":
            raise Rejected("bad_var", f"var {req.get('var')!r}: only 'duty'")
        v = req.get("value")
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise Rejected("bad_value", f"value {v!r} is not a number")
        if not 0.0 <= v <= 1.0:
            raise Rejected("out_of_range", f"value {v} outside 0..1")
        ttl = req.get("ttl_s", self.stale_s)
        if isinstance(ttl, bool) or not isinstance(ttl, (int, float)) or not 0 < ttl <= self.stale_s:
            raise Rejected("bad_ttl", f"ttl_s {ttl!r} must be in (0, {self.stale_s}] s")
        ts = req.get("ts")
        if ts is not None:
            if isinstance(ts, bool) or not isinstance(ts, (int, float)):
                raise Rejected("malformed", "ts must be Unix milliseconds")
            if ts > now_ms + MAX_FUTURE_MS:
                raise Rejected("clock_skew", f"ts is {(ts - now_ms) / 1000:.0f} s in the future")
            if ts + ttl * 1000 <= now_ms:
                raise Rejected("expired", f"sent {(now_ms - ts) / 1000:.0f} s ago with ttl_s {ttl}")
        plan = req.get("plan_id")
        if plan is not None and (not isinstance(plan, str) or len(plan) > 64):
            raise Rejected("malformed", "plan_id must be a string of at most 64 characters")
        base = min(now_ms, int(ts)) if ts is not None else now_ms
        return machine, float(v), base + int(ttl * 1000), plan

    def request(self, subject: str, data: bytes, now_ms: int) -> tuple[dict[str, Any], list[Pub]]:
        """A setpoint_request: (reply, publications). Never raises."""
        try:
            machine, value, until, plan = self._validate(subject, data, now_ms)
        except Rejected as r:
            log.warning("REJECT %s: %s (%s)", subject, r.reason, r.detail)
            return {"ok": False, "reason": r.reason, "detail": r.detail}, []
        old = self.active.get(machine)
        self._id = self._id % 65535 + 1                       # uint16 in the UART frame, never 0
        a = Active(value, self._id, now_ms, until, plan)
        self.active[machine] = a
        valid = (until - now_ms) / 1000
        if old is None:
            log.info("SET     %s: %.4g (plan %s, republished every %g s for %.0f s)", machine, value, plan,
                     self.keepalive_ms / 1000, valid)
        elif old.value != value:
            log.info("CHANGE  %s: %.4g -> %.4g (plan %s, valid %.0f s)", machine, old.value, value, plan, valid)
        else:
            log.debug("refresh %s: %.4g (plan %s, valid %.0f s)", machine, value, plan, valid)
        pubs = self._send(machine, a, now_ms)
        return {"ok": True, "machine": machine, "value": value, "setpoint_id": a.setpoint_id,
                "valid_until": until}, pubs

    # ------------------------------------------------------------------ keep-alive
    def _send(self, machine: str, a: Active, now_ms: int) -> list[Pub]:
        a.last_sent_ms = now_ms
        out = []
        for target, mirror in ((machine, None), *((t, machine) for t in self.twins.get(machine, ()))):
            msg = {"v": 1, "machine": target, "var": "duty", "value": a.value, "ttl_s": self.ttl_s,
                   "setpoint_id": a.setpoint_id, "plan_id": a.plan_id, "valid_until": a.until_ms,
                   "mirror_of": mirror, "ts": now_ms}
            out.append((f"argonauts.{self.site_of[target]}.{target}.setpoint",
                        json.dumps(msg, separators=(",", ":")).encode()))
        return out

    def tick(self, now_ms: int) -> list[Pub]:
        """Keep-alives due now; drops (and logs) expired requests."""
        out: list[Pub] = []
        for m, a in list(self.active.items()):
            if now_ms >= a.until_ms:
                del self.active[m]
                log.warning("STALE   %s: no setpoint_request for %.0f s, stopped republishing %.4g "
                            "(its STM32 goes to local_fallback in %g s)", m, (now_ms - a.received_ms) / 1000,
                            a.value, self.ttl_s)
            elif now_ms - a.last_sent_ms >= self.keepalive_ms:
                out += self._send(m, a, now_ms)
        return out

    def snapshot(self) -> dict[str, dict[str, Any]]:
        return {m: {"value": a.value, "setpoint_id": a.setpoint_id, "until_ms": a.until_ms, "plan_id": a.plan_id}
                for m, a in self.active.items()}


# ---------------------------------------------------------------------- service
async def run(keeper: SetpointKeeper, env: dict, sites: list[str], stop: asyncio.Event | None = None) -> None:
    import nats

    stop = stop or asyncio.Event()
    url = env.get("NATS_URL", "tls://localhost:4222")
    tls = ssl.create_default_context(cafile=str(repo_path(env["NATS_CA"]))) if url.startswith("tls://") else None
    user = env.get("NATS_USER_CONTROLLER", "controller")

    async def on_err(e):
        log.warning("NATS: %s", e)
    nc = await nats.connect(servers=[url], tls=tls, user=user, password=env.get("NATS_PASS_CONTROLLER", ""),
                            error_cb=on_err, max_reconnect_attempts=-1, reconnect_time_wait=1)
    log.info("keeper connected to %s as %s; keep-alive %g s, stale after %g s", url, user,
             keeper.keepalive_ms / 1000, keeper.stale_s)

    async def publish(pubs: list[Pub]) -> None:
        for subj, payload in pubs:
            await nc.publish(subj, payload)

    async def on_request(msg):
        reply, pubs = keeper.request(msg.subject, msg.data, int(time.time() * 1000))
        await publish(pubs)
        if msg.reply:
            await nc.publish(msg.reply, json.dumps(reply).encode())

    for s in sites:          # per site: the controller user may not subscribe wider
        await nc.subscribe(f"argonauts.{s}.*.setpoint_request", cb=on_request)
    try:
        while not stop.is_set():
            await publish(keeper.tick(int(time.time() * 1000)))
            try:
                await asyncio.wait_for(stop.wait(), timeout=0.5)
            except asyncio.TimeoutError:
                pass
    finally:
        await nc.drain()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--site", help="site.json (default: SITE_JSON from infra/.env)")
    ap.add_argument("-v", "--verbose", action="store_true", help="also log refreshes (same value again)")
    ap.add_argument("--ttl-s", type=float, default=None,
                    help="DEMO ONLY (ARGONAUTS_DEV=1): ttl_s told to the STM32s, shorter than "
                         "control.setpoint_timeout_s (jury demo: 30)")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    logging.getLogger("nats").setLevel(logging.WARNING)
    env = load_env()
    dep = load_site(repo_path(a.site or env.get("SITE_JSON", "contract/site.example.json")))
    errors = validate_site(dep)
    if errors:
        print("site.json is invalid, refusing to start:", *errors, sep="\n  ", file=sys.stderr)
        return 1
    if a.ttl_s is not None and not _truthy(env.get("ARGONAUTS_DEV")):
        print("--ttl-s is a demo option: refused outside dev mode (ARGONAUTS_DEV=1)", file=sys.stderr)
        return 2
    if not env.get("NATS_PASS_CONTROLLER"):
        print("no NATS_PASS_CONTROLLER in infra/.env (run infra/gen_auth.py)", file=sys.stderr)
        return 1
    try:
        keeper = SetpointKeeper(dep, ttl_s=a.ttl_s)
        if a.ttl_s is not None:
            log.warning("DEMO: setpoints carry ttl_s %s (contract setpoint_timeout_s %s)", keeper.ttl_s,
                        dep["control"]["setpoint_timeout_s"])
        asyncio.run(run(keeper, env, [s["id"] for s in dep["sites"]]))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
