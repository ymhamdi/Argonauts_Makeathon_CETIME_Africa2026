"""In-process source: the stack's own code, run step by step, yields one SceneState per 5 s window.

The loop is edge_ai.harness.run's, in the same order (decide -> keeper.request -> keeper.tick ->
PlantSim.window -> Planner.ingest), so its numbers equal the harness's (tests/test_zero_physics.py).
What twin3d adds only OBSERVES: argogw.twin.TwinMonitor on every window, argosec signing +
verification with ephemeral dev keys, Merkle roots per period (local, not anchored).

Scenario faults never change stack code: a network cut is a proxy that drops the keeper's frames
to that board and the board's packets to the gateway; a missing sensor is a wrapper around that
board's Stm32.applied; the clamp is lifted with dataclasses.replace on the rig's parameters.
"""

from __future__ import annotations

import logging
import math
import random
import threading
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

from argogw.twin import TwinMonitor
from argosec.envelope import EnvelopeError, make_body, sign_envelope, verify_envelope
from argosec.keys import Keyring
from argosec.merkle import leaf_hash, merkle_root
from edge_ai.harness import KeeperEmulation, _import_plantsim
from edge_ai.planner_core import Planner
from edge_ai.rig import CONFIG_DIR, RigTheta, load_json, loop_coeffs
from edge_ai.tariff import Tariff
from nacl.signing import SigningKey

from ..contract_map import ContractMap
from ..scenarios import Scenario
from ..state import PlanView, ProofView, SceneState

log = logging.getLogger("twin3d")
WINDOW_S = 5
TRUTH_KEYS = ("flow", "G", "T_s1", "T_s2", "T_r2", "T_r1", "Q_drive", "P_heater", "P_peltier", "Q_pelt_cooling",
              "T_amb1", "T_amb2", "Q_sent", "Q_recv", "T_drive")


class _Network:
    """What KeeperEmulation.tick talks to: PlantSim, minus the boards a scenario has cut."""

    def __init__(self, plant: Any, cut: set[str]):
        self.plant, self.cut, self.twins_of = plant, cut, plant.twins_of

    def setpoint(self, machine: str, value: float, t: float, ttl_s: float | None = None):
        if self.plant.board_of.get(machine) in self.cut:
            return 3, None                                   # the frame never reaches the board
        return self.plant.setpoint(machine, value, t, ttl_s)


class InProcessRun:
    def __init__(self, cm: ContractMap, scenario: Scenario, sizing: dict[str, Any] | None = None):
        self.cm, self.sc = cm, scenario
        PlantSim, self.DEMO_PLAN = _import_plantsim()
        spec = self.spec = cm.spec
        cfg = dict(load_json(CONFIG_DIR / "planner.json"))
        cfg.update((sizing or {}).get("planner", {}))   # factory scale: documented planner settings
        self.tariff = Tariff.load(scenario.tariff) if scenario.tariff else Tariff.load()
        self.plant = PlantSim(cm.index, random.Random(scenario.seed), scenario.t0, plan=None, warm=True)
        self.keeper = KeeperEmulation(spec.actuators)
        prior = RigTheta.from_spec(spec)
        if sizing:                                     # factory scale: rig constants + warm start at the new size
            from edge_ai.rig import with_theta
            from rig_model import TWIN_PUMP_DUTY

            from ..factory import apply_rig
            apply_rig(self.plant, sizing, self.DEMO_PLAN, TWIN_PUMP_DUTY)
            prior = with_theta(prior, UA_leg=sizing["rig"]["UA_leg"], UA_drive=sizing["rig"]["UA_drive"])
        self.planner = Planner(spec, cfg, self.tariff, prior=prior)
        self.period = self.planner.period_s
        self.ttl = spec.setpoint_request_stale_s
        self.twin = TwinMonitor(cm.dep)
        rng = random.Random(scenario.seed + 1)
        self.keys = {e.device: SigningKey(rng.randbytes(32)) for e in cm.entities.values()}
        self.keyring = Keyring({kid: k.verify_key for kid, k in self.keys.items()})
        self.seq = {kid: 0 for kid in self.keys}
        self.proof = ProofView(period_start=scenario.t0)
        self.leaves: list[bytes] = []
        self.last_env: dict[str, bytes] = {}
        self.plan: PlanView | None = None
        self.base_params = self.plant.rig.p
        # live commands (interactive mode): merged over the scenario's events on every window
        self.live: dict[str, Any] = {}
        self.live_lock = threading.Lock()
        self.live_caption: tuple[dict[str, str], float] | None = None    # (caption, until t_rel)
        self.command_log: list[tuple[float, str]] = []
        self._manual_sent: dict[str, float] = {}
        self.t_rel = 0.0
        self.sensor_wrapped: dict[str, Any] = {}
        self.active_alerts: set[str] = set()

    # ------------------------------------------------------------------ scenario knobs
    def _apply_events(self, ev: dict[str, Any]) -> None:
        p = self.plant
        p.twin_offset = float(ev.get("twin_offset", 0.0))
        p.overclaim_pct = float(ev.get("overclaim", 0.0))
        clamp, load = ev.get("clamp_off"), ev.get("cold_load")
        params = self.base_params
        if clamp:
            params = replace(params, T_clamp=float(clamp))
        if load:                  # the process cold load, through the model's own heat-gain term (the twin is NOT told)
            params = replace(params, UA_cold=self.base_params.UA_cold * float(load))
        p.rig.p = params
        for dev, stm in p.stm.items():
            want = dev in ev.get("sensor_dropout", ())
            if want and dev not in self.sensor_wrapped:
                orig = stm.applied
                self.sensor_wrapped[dev] = orig

                def applied(machine, *a, _orig=orig, **k):   # the DS18B20 of T_top reads "missing"
                    if "T_top" in k:
                        k["T_top"] = None
                    return _orig(machine, *a, **k)
                stm.applied = applied
            elif not want and dev in self.sensor_wrapped:
                stm.applied = self.sensor_wrapped.pop(dev)

    # ------------------------------------------------------------------ proof (observes only)
    def _sign_and_verify(self, t: float, vals: dict[str, dict[str, Any]], tamper: bool) -> None:
        pr = self.proof
        if t - pr.period_start >= self.sc.proof_period_s:
            if self.leaves:
                pr.last_root, pr.last_root_period = merkle_root(self.leaves).hex(), pr.period_start
            pr.period_start, pr.period_leaves, self.leaves = t - (t - self.sc.t0) % self.sc.proof_period_s, 0, []
        for m, v in vals.items():
            e = self.cm.entities[m]
            self.seq[e.device] += 1
            body = make_body(e.device, m, self.seq[e.device], int(t * 1000), v, e.source)
            raw = sign_envelope(body, e.device, self.keys[e.device])
            try:
                verify_envelope(raw, self.keyring)
                pr.packets_ok += 1
                self.leaves.append(leaf_hash(raw))
                pr.period_leaves += 1
                self.last_env[m] = raw
            except EnvelopeError as err:                      # never for genuine packets
                pr.packets_rejected += 1
                pr.last_reject = {"machine": m, "reason": err.reason, "t": t}
        if tamper and self.last_env:                          # a value edited after signing: bad_sig
            m = min(self.last_env)
            forged = self.last_env[m].replace(b'\\"duty\\":', b'\\"duty\\":9', 1) \
                if b'\\"duty\\":' in self.last_env[m] else self.last_env[m][:-3] + b'AA"}'
            try:
                verify_envelope(forged, self.keyring)
            except EnvelopeError as err:
                pr.packets_rejected += 1
                pr.last_reject = {"machine": m, "reason": err.reason, "t": t}
            pr.tampered = True

    # ------------------------------------------------------------------ plan view
    def _plan_view(self, t: float, d: Any) -> PlanView:
        spec = self.spec
        T_pred = T_drive = None
        if d.plan.T_pred is not None:
            X = d.plan.T_pred
            T_pred = [[float(x) for x in row] for row in X]
            flow = d.duties.get(spec.pump_hot, 0.0) * self.cm.param(spec.pump_hot, "flow_max")
            lc = loop_coeffs(spec, d.theta, flow)
            Ta1, Ta2 = self.planner.forecaster.ambients(self.planner.est, X.shape[1])
            T_drive = [float(lc.T_drive[0] * X[0, k] + lc.T_drive[1] * Ta1[k] + lc.T_drive[2] * Ta2[k])
                       for k in range(X.shape[1])]
        return PlanView(d.plan_id, t, {m: float(v) for m, v in d.duties.items()}, float(d.plan.solve_time_s),
                        float(self.period), T_pred, T_drive, {k: bool(v) for k, v in d.plan.rules.items()},
                        list(d.notes), self.planner.forecaster.name, "mpc")

    # ------------------------------------------------------------------ the loop
    def run(self) -> Iterator[SceneState]:
        sc, plant, spec = self.sc, self.plant, self.spec
        t0 = sc.t0
        vals = plant.window(t0)
        self.planner.ingest(vals, t0)
        self.energy0 = dict(plant.energy)       # the harness counts energy from here (its loop's first window)
        t, end = t0, t0 + int(sc.hours * 3600)
        board_machines: dict[str, list[str]] = {}
        for m, e in self.cm.entities.items():
            if e.source != "simulated":
                board_machines.setdefault(e.device, []).append(m)
        while t < end:
            ev = self._events(t - t0)
            self.t_rel = t - t0
            self._apply_events(ev)
            cut = set(ev.get("netcut", ()))
            manual = ev.get("manual") or {}
            if manual:                                    # operator setpoints: through the keeper's own validation
                for mach, v in manual.items():
                    if self._manual_sent.get(mach) != v or (t - t0) % self.period == 0:
                        r = self.keeper.request(mach, float(v), self.ttl, t)
                        self._manual_sent[mach] = v
                        if not r.get("ok"):
                            self.log_command(f"keeper refuse {mach} = {v} : {r.get('reason')}")
                self.plan = PlanView("operateur", t, {m: float(v) for m, v in manual.items()}, 0.0, float(self.period),
                                     policy="operator", forecaster="-")
            else:
                self._manual_sent = {}
            if (t - t0) % self.period == 0 and not ev.get("planner_stop") and not manual:
                if sc.policy == "fixed":
                    duties = dict(self.DEMO_PLAN)
                    self.plan = PlanView("fixed", t, duties, 0.0, float(self.period), policy="fixed",
                                         forecaster="-")
                else:
                    d = self.planner.decide(t)
                    duties = d.duties if d is not None else None
                    if d is not None:
                        self.plan = self._plan_view(t, d)
                if duties and ev.get("force_heater") is not None:   # injected: the plan's heater overridden
                    duties = {**duties, spec.heater: float(ev["force_heater"])}
                if duties:
                    for mach, v in duties.items():
                        self.keeper.request(mach, float(v), self.ttl, t)
            if not ev.get("keeper_stop"):
                self.keeper.tick(t, _Network(plant, cut) if cut else plant)
            vals = plant.window(t + WINDOW_S)
            t += WINDOW_S
            seen = {m: v for m, v in vals.items() if self.cm.entities[m].device not in cut}
            self.planner.ingest(seen, t)
            alerts = []
            modes = plant.modes()
            for dev, ms in board_machines.items():
                if dev not in cut:
                    for m in ms:
                        alerts += self.twin.set_mode(m, modes.get(dev), int(t * 1000))
            for m, v in seen.items():
                alerts += self.twin.observe(m, v, int(t * 1000), int(t * 1000))
            for a in alerts:
                key = f"{a['type']}:{a.get('twin')}:{a.get('variable')}"
                (self.active_alerts.add if a["state"] == "raised" else self.active_alerts.discard)(key)
                log.info("[TWIN] %s %s %s.%s diff %s", a["type"], a["state"], a.get("twin"), a.get("variable"),
                         a.get("diff"))
            live_tamper = self._pop_live("tamper")
            self._sign_and_verify(t, seen, tamper=live_tamper or (bool(ev.get("tamper")) and not self.proof.tampered))
            yield self._state(t, vals, seen, modes, alerts, ev)

    # ------------------------------------------------------------------ live commands (interactive mode)
    def command(self, key: str, value: Any, caption: dict[str, str] | None = None, hold_s: float = 900.0,
                text: str | None = None) -> None:
        """Set (or clear with value None / False) a live event knob; thread-safe."""
        with self.live_lock:
            if value in (None, False) or value == {} or value == set():
                self.live.pop(key, None)
            else:
                self.live[key] = value
            if caption:
                self.live_caption = (caption, self.t_rel + hold_s)
        self.log_command(text or f"{key} = {value}")

    def log_command(self, text: str) -> None:
        with self.live_lock:
            self.command_log.append((self.t_rel, text))
            del self.command_log[:-200]

    def _pop_live(self, key: str) -> bool:
        with self.live_lock:
            return bool(self.live.pop(key, None))

    def _events(self, t_rel: float) -> dict[str, Any]:
        ev = self.sc.active(t_rel)
        with self.live_lock:
            for k, v in self.live.items():
                if k == "tamper":
                    continue                              # one-shot, consumed by _pop_live
                if k in ("netcut", "sensor_dropout"):
                    ev[k] = set(ev.get(k, set())) | set(v)
                else:
                    ev[k] = v
        return ev

    def _caption(self, t_rel: float) -> dict[str, str] | None:
        with self.live_lock:
            if self.live_caption and t_rel <= self.live_caption[1]:
                return self.live_caption[0]
        return self.sc.caption(t_rel)

    def _state(self, t, vals, seen, modes, alerts, ev) -> SceneState:
        p, sc = self.plant, self.sc
        rig, tw = p.rig, p.twin
        truth = {"T_layers": list(rig.T), "T_cold": rig.T_cold, "ksd301_open": rig.ksd301_open,
                 **{k: float(rig.last[k]) for k in TRUTH_KEYS if k in rig.last}}
        twin_truth = {"T_layers": list(tw.T), "T_cold": tw.T_cold,
                      **{k: float(tw.last[k]) for k in TRUTH_KEYS if k in tw.last}}
        inter = {dev: {"heater_inhibit": s.heater_inhibit, "chiller_inhibit": s.chiller_inhibit}
                 for dev, s in p.stm.items()}
        keeper = {"stopped": bool(ev.get("keeper_stop")), "cut": sorted(ev.get("netcut", ())),
                  "requests": {m: {"value": s["value"], "valid_until": s["valid_until"]}
                               for m, s in self.keeper.current.items()},
                  "ttl_left": {dev: (max(0.0, s.ttl_s - (t - s.last_valid)) if s.mode == "remote" and
                                     s.last_valid is not None else None) for dev, s in p.stm.items()}}
        cus = {}
        for (twin, var), S in self.twin.cusum.items():
            margin, h = self.twin.drift[twin][var]
            a = self.twin.last.get(twin, {}).get(var)
            b = self.twin.last.get(self.twin.twin_of[twin], {}).get(var)
            cus[f"{twin}|{var}"] = {"S": float(S), "h": float(h), "margin": float(margin),
                                    "residual": float(a[0] - b[0]) if a and b else math.nan}
        return SceneState(
            t=float(t), t_rel=float(t - sc.t0), values=vals, truth=truth, twin_truth=twin_truth,
            duties={m: float(v) for m, v in p.duty.items()}, modes=dict(modes), interlocks=inter, keeper=keeper,
            plan=self.plan, cusum=cus, alerts=alerts, active_alerts=sorted(self.active_alerts),
            proof=replace(self.proof), energy_Wh={k: v / 3600.0 for k, v in p.energy.items()},
            events=sorted(k for k, v in ev.items() if v), caption=self._caption(t - sc.t0))
