"""Twin divergence: compare the digital twin (site3, simulated) with the measured
machines it mirrors (`twin_of` in site.json), live, on every verified telemetry.

A variable diverges when |simulated - measured| > the twin site's threshold for that
unit (`divergence_thresholds`, e.g. 2 degC, 25 W, 0.3 L/min), comparing only values
that are fresh together (signed timestamps at most `freshness_s` apart). One alert
when it starts diverging ("raised") and one when it is back within the threshold
("cleared"), not one every 5 s.
"""
from __future__ import annotations

import math
from typing import Any

from argosec.siteconfig import machine_index, site_index


class TwinMonitor:
    def __init__(self, dep: dict[str, Any], freshness_s: float = 15.0):
        idx = machine_index(dep)
        sites = site_index(dep)
        self.freshness_ms = int(freshness_s * 1000)
        self.twin_of: dict[str, str] = {m: i["twin_of"] for m, i in idx.items() if i["twin_of"]}
        self.twins_of: dict[str, list[str]] = {}
        for t, m in self.twin_of.items():
            self.twins_of.setdefault(m, []).append(t)
        self.site = {m: i["site"] for m, i in idx.items()}
        # variables compared: same name and same unit on both sides, with a threshold
        self.compared: dict[str, dict[str, tuple[str, float]]] = {}
        for t, m in self.twin_of.items():
            thr = sites[idx[t]["site"]].get("divergence_thresholds", {})
            mine, theirs = idx[t]["variables"], idx[m]["variables"]
            self.compared[t] = {v: (u, float(thr[u])) for v, u in mine.items()
                                if theirs.get(v) == u and u in thr}
        self.last: dict[str, dict[str, tuple[float, int]]] = {}
        self.active: set[tuple[str, str]] = set()

    def observe(self, machine: str, values: dict[str, Any], ts_ms: int, now_ms: int) -> list[dict[str, Any]]:
        """Record a verified reading; return the alerts it triggers."""
        if machine not in self.twin_of and machine not in self.twins_of:
            return []
        mem = self.last.setdefault(machine, {})
        for k, v in values.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
                mem[k] = (float(v), ts_ms)
        pairs = ([(machine, self.twin_of[machine])] if machine in self.twin_of
                 else [(t, machine) for t in self.twins_of[machine]])
        out = []
        for twin, real in pairs:
            for var, (unit, thr) in self.compared[twin].items():
                a = self.last.get(twin, {}).get(var)
                b = self.last.get(real, {}).get(var)
                if a is None or b is None or abs(a[1] - b[1]) > self.freshness_ms:
                    continue
                diff = a[0] - b[0]
                key = (twin, var)
                if abs(diff) > thr and key not in self.active:
                    self.active.add(key)
                    out.append(self._alert("raised", twin, real, var, unit, b[0], a[0], diff, thr, now_ms))
                elif abs(diff) <= thr and key in self.active:
                    self.active.discard(key)
                    out.append(self._alert("cleared", twin, real, var, unit, b[0], a[0], diff, thr, now_ms))
        return out

    def _alert(self, state, twin, real, var, unit, measured, simulated, diff, thr, now_ms) -> dict[str, Any]:
        return {"type": "twin_divergence", "state": state, "severity": "warning" if state == "raised" else "info",
                "site": self.site[real], "machine": real, "twin_site": self.site[twin], "twin": twin,
                "variable": var, "unit": unit, "measured": measured, "simulated": simulated,
                "diff": round(diff, 3), "threshold": thr, "ts": now_ms}
