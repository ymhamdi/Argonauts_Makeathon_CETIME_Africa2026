"""Online/offline per machine: offline after `timeout` seconds without a heartbeat.

Only *verified* heartbeats (or telemetry) count, so a spoofed message cannot keep a
dead machine "online". The last control `mode` a verified heartbeat reported
(boot_safe / remote / local_fallback / safe, docs/uart.md section 5) is kept per machine and
shown in its status; None = never reported (twin, older firmware). In mode safe the status
also carries `trip`, why the STM32 latched it (leak | overheat).
"""
from __future__ import annotations

import time
from typing import Iterable


class Liveness:
    def __init__(self, machines: Iterable[str], timeout_s: float = 15.0, now: float | None = None):
        now = time.time() if now is None else now
        self.timeout = timeout_s
        self.last_seen: dict[str, float | None] = {m: None for m in machines}
        self.online: dict[str, bool] = {m: False for m in machines}
        self.mode: dict[str, str | None] = {m: None for m in self.last_seen}
        self.trip: dict[str, str | None] = {m: None for m in self.last_seen}
        self.started = now

    def seen(self, machine: str, now: float | None = None) -> bool:
        """Record a verified message; True if the machine just came online."""
        now = time.time() if now is None else now
        if machine not in self.last_seen:
            return False
        self.last_seen[machine] = now
        if not self.online[machine]:
            self.online[machine] = True
            return True
        return False

    def set_mode(self, machine: str, mode: str | None, trip: str | None = None) -> bool:
        """Record the control mode (and, in mode safe, its trip reason) of a verified
        heartbeat; True if either changed."""
        if machine not in self.mode or mode is None:
            return False
        trip = trip if mode == "safe" else None
        if self.mode[machine] == mode and self.trip[machine] == trip:
            return False
        self.mode[machine], self.trip[machine] = mode, trip
        return True

    def check(self, now: float | None = None) -> list[str]:
        """Machines that just went offline."""
        now = time.time() if now is None else now
        gone = []
        for m, t in self.last_seen.items():
            if self.online[m] and (t is None or now - t > self.timeout):
                self.online[m] = False
                gone.append(m)
        return gone

    def status(self, machine: str, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        t = self.last_seen.get(machine)
        st = {"machine": machine, "online": self.online.get(machine, False),
              "last_seen": int(t * 1000) if t else None, "mode": self.mode.get(machine), "ts": int(now * 1000)}
        if self.mode.get(machine) == "safe":
            st["trip"] = self.trip.get(machine)
        return st
