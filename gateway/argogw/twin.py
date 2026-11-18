"""Twin divergence and twin drift: compare the digital twin (site3, simulated) with the
measured machines it mirrors (`twin_of` in site.json), live, on every verified telemetry.

* **Divergence** (fast): |simulated - measured| > the twin site's threshold for that unit
  (`divergence_thresholds`, e.g. 2 degC, 25 W, 0.3 L/min), comparing only readings of the
  same 5 s window: signed timestamps at most half a window apart (`PAIR_MS`, and never more
  than `freshness_s`). Comparing a new reading with the other side's reading of the PREVIOUS
  window raised a false divergence at every big plan step (the two readings of a window arrive
  a few ms apart, in either order: the first one was compared with the other side's old value,
  raised, then cleared by the second; demo run of 17 Nov, `docs/runs/2026-11-17/README.md`).
  Whatever the phase between two boards' windows, each window has exactly one pair within
  half a window, so nothing goes uncompared.
* **Drift** (slow, CUSUM): a residual that stays under the divergence threshold but above
  the normal twin error accumulates in a one-sided CUSUM per variable,
  S <- min(cap, max(0, S + min(|simulated - measured|, divergence threshold) - margin)), one
  step per twin reading, at its first comparison (whichever side's reading completes the pair:
  a twin reading that arrives before the real reading of its window is stepped when that one
  arrives). The residual is clipped at the divergence threshold: a jump (e.g. the
  twin's mirrored setpoint landing one sample after the real one) is the divergence check's
  business, the CUSUM only collects small residuals that persist.
  `twin_drift` is raised when S > threshold and cleared when S < threshold / 2; S is capped
  at 1.5 x threshold so a cleared drift recovers in bounded time. Margin and threshold per
  unit: the twin site's `drift_cusum` (docs/models.md section 4 for the values).

For both: one alert when it starts ("raised") and one when it is back ("cleared"), not one
every 5 s.
"""
from __future__ import annotations

import math
from typing import Any

from argosec.siteconfig import machine_index, site_index

CUSUM_CAP = 1.5          # S is capped at CUSUM_CAP x threshold
CUSUM_CLEAR = 0.5        # cleared below CUSUM_CLEAR x threshold (hysteresis)
WINDOW_MS = 5000         # one signed packet per machine per 5 s window (docs/uart.md section 4)
PAIR_MS = WINDOW_MS // 2  # twin and real readings are a pair only if at most half a window apart


def cusum_step(s: float, residual: float, margin: float, threshold: float, clip: float = math.inf) -> float:
    """One CUSUM step on |residual| clipped at `clip` (the divergence threshold); the same law
    runs in the gateway (alerts) and on the dashboard (curve)."""
    return min(CUSUM_CAP * threshold, max(0.0, s + min(abs(residual), clip) - margin))


class TwinMonitor:
    def __init__(self, dep: dict[str, Any], freshness_s: float = 15.0):
        idx = machine_index(dep)
        sites = site_index(dep)
        self.freshness_ms = int(freshness_s * 1000)
        self.pair_ms = min(self.freshness_ms, PAIR_MS)
        self.twin_of: dict[str, str] = {m: i["twin_of"] for m, i in idx.items() if i["twin_of"]}
        self.twins_of: dict[str, list[str]] = {}
        for t, m in self.twin_of.items():
            self.twins_of.setdefault(m, []).append(t)
        self.site = {m: i["site"] for m, i in idx.items()}
        # variables compared: same name and same unit on both sides, with a threshold
        self.compared: dict[str, dict[str, tuple[str, float]]] = {}
        self.drift: dict[str, dict[str, tuple[float, float]]] = {}      # twin -> var -> (margin, threshold)
        for t, m in self.twin_of.items():
            site = sites[idx[t]["site"]]
            thr = site.get("divergence_thresholds", {})
            cus = site.get("drift_cusum", {})
            mine, theirs = idx[t]["variables"], idx[m]["variables"]
            self.compared[t] = {v: (u, float(thr[u])) for v, u in mine.items()
                                if theirs.get(v) == u and u in thr}
            self.drift[t] = {v: (float(cus[u]["margin"]), float(cus[u]["threshold"]))
                             for v, (u, _) in self.compared[t].items() if u in cus}
        self.last: dict[str, dict[str, tuple[float, int]]] = {}
        self.active: set[tuple[str, str]] = set()
        self.cusum: dict[tuple[str, str], float] = {}
        self.cusum_ts: dict[tuple[str, str], int] = {}                 # signed ts of the last twin reading stepped
        self.drifting: set[tuple[str, str]] = set()
        # local_fallback: no plan reaches the twin; each board's own thermostat decides its duty and
        # the twin can only copy it from the board's signed telemetry, one 5 s window late. Those
        # decided variables (the actuator's duty and its electrical power) are not predictions then
        # and are not compared; everything physical (temperatures, flows, heat) still is.
        self.mode: dict[str, str] = {}
        self.decided: dict[str, set[str]] = {
            m: {v for v, u in i["variables"].items() if v == "duty" or (u == "W" and v.startswith("P_"))}
            for m, i in idx.items() if "duty" in i["variables"] and not i["twin_of"]}

    def set_mode(self, machine: str, mode: Any, now_ms: int = 0) -> list[dict[str, Any]]:
        """The board's control mode, from its heartbeat (remote | local_fallback | boot_safe).
        Entering local_fallback clears a divergence still active on a variable the board now decides
        itself (raised just before: e.g. the first fallback window's telemetry reached the gateway
        before the heartbeat saying so): it is no longer compared, so it must not stay raised."""
        if not isinstance(mode, str):
            return []
        before, self.mode[machine] = self.mode.get(machine), mode
        out: list[dict[str, Any]] = []
        if mode == "local_fallback" and before != mode:
            for twin in self.twins_of.get(machine, ()):
                for var in sorted(self.decided.get(machine, set()) & set(self.compared.get(twin, {}))):
                    if (twin, var) in self.active:
                        self.active.discard((twin, var))
                        unit, thr = self.compared[twin][var]
                        a = self.last.get(twin, {}).get(var, (float("nan"), 0))[0]
                        b = self.last.get(machine, {}).get(var, (float("nan"), 0))[0]
                        alert = self._alert("cleared", twin, machine, var, unit, b, a, a - b, thr, now_ms)
                        alert["reason"] = "local_fallback: decided by the board's own thermostat, not compared"
                        out.append(alert)
        return out

    def observe(self, machine: str, values: dict[str, Any], ts_ms: int, now_ms: int) -> list[dict[str, Any]]:
        """Record a verified reading; return the alerts it triggers."""
        if machine not in self.twin_of and machine not in self.twins_of:
            return []
        mem = self.last.setdefault(machine, {})
        fresh_vars = set()
        for k, v in values.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
                mem[k] = (float(v), ts_ms)
                fresh_vars.add(k)
        pairs = ([(machine, self.twin_of[machine])] if machine in self.twin_of
                 else [(t, machine) for t in self.twins_of[machine]])
        out = []
        for twin, real in pairs:
            for var, (unit, thr) in self.compared[twin].items():
                if self.mode.get(real) == "local_fallback" and var in self.decided.get(real, ()):
                    continue                    # decided by the board's own thermostat: not a prediction
                a = self.last.get(twin, {}).get(var)
                b = self.last.get(real, {}).get(var)
                if a is None or b is None or abs(a[1] - b[1]) > self.pair_ms:
                    continue                    # not the same window: wait for the other side's reading
                diff = a[0] - b[0]
                key = (twin, var)
                if abs(diff) > thr and key not in self.active:
                    self.active.add(key)
                    out.append(self._alert("raised", twin, real, var, unit, b[0], a[0], diff, thr, now_ms))
                elif abs(diff) <= thr and key in self.active:
                    self.active.discard(key)
                    out.append(self._alert("cleared", twin, real, var, unit, b[0], a[0], diff, thr, now_ms))
                # CUSUM: one step per twin reading, at its first comparison
                if (var in self.drift.get(twin, {}) and var in fresh_vars
                        and a[1] > self.cusum_ts.get(key, -1)):
                    self.cusum_ts[key] = a[1]
                    out += self._drift(twin, real, var, unit, b[0], a[0], diff, thr, now_ms)
        return out

    def _drift(self, twin, real, var, unit, measured, simulated, diff, div_thr, now_ms) -> list[dict[str, Any]]:
        margin, h = self.drift[twin][var]
        key = (twin, var)
        s = self.cusum[key] = cusum_step(self.cusum.get(key, 0.0), diff, margin, h, div_thr)
        if s > h and key not in self.drifting:
            self.drifting.add(key)
            state = "raised"
        elif s < CUSUM_CLEAR * h and key in self.drifting:
            self.drifting.discard(key)
            state = "cleared"
        else:
            return []
        a = self._alert(state, twin, real, var, unit, measured, simulated, diff, h, now_ms)
        a.update(type="twin_drift", cusum=round(s, 4), margin=margin)
        return [a]

    def _alert(self, state, twin, real, var, unit, measured, simulated, diff, thr, now_ms) -> dict[str, Any]:
        return {"type": "twin_divergence", "state": state, "severity": "warning" if state == "raised" else "info",
                "site": self.site[real], "machine": real, "twin_site": self.site[twin], "twin": twin,
                "variable": var, "unit": unit, "measured": measured, "simulated": simulated,
                "diff": round(diff, 3), "threshold": thr, "ts": now_ms}
