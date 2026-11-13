"""Online/offline per machine: offline after `timeout` seconds without a heartbeat.

Only *verified* heartbeats (or telemetry) count, so a spoofed message cannot keep a
dead machine "online".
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
        return {"machine": machine, "online": self.online.get(machine, False),
                "last_seen": int(t * 1000) if t else None, "ts": int(now * 1000)}
