"""Verify and store incoming envelopes.

Order of checks (cheap and stateless first, state changes last, all in one transaction):
  subject shape -> signature/format (argosec) -> body.machine == subject machine ->
  site.json says this kid may sign this machine -> clock skew -> late (period closed) ->
  anti-replay window -> store.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

from argosec.envelope import EnvelopeError, Verified, verify_envelope
from argosec.keys import Keyring
from argosec.records import period_start

from .store import Store

log = logging.getLogger("argogw.ingest")
KINDS = ("telemetry", "heartbeat")


@dataclass(frozen=True)
class Accepted:
    kind: str
    machine: str
    verified: Verified
    rx_ms: int


class Ingestor:
    def __init__(self, store: Store, keyring: Keyring, site: dict[str, Any], period_s: int,
                 max_skew_s: float = 300.0):
        self.store = store
        self.keyring = keyring
        self.site_id = site["site"]
        self.owner = {m["id"]: m["device"] for m in site["machines"]}
        self.period_s = period_s
        self.max_skew_ms = int(max_skew_s * 1000)

    def parse_subject(self, subject: str) -> tuple[str, str]:
        parts = subject.split(".")
        if len(parts) != 4 or parts[0] != "argonauts" or parts[1] != self.site_id or parts[3] not in KINDS:
            raise EnvelopeError("subject_mismatch", f"unexpected subject {subject}")
        return parts[2], parts[3]

    def handle(self, subject: str, data: bytes, now_ms: int | None = None) -> Accepted:
        """Raise EnvelopeError(reason) on rejection; store + return Accepted otherwise."""
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        machine, kind = self.parse_subject(subject)
        v = verify_envelope(data, self.keyring)
        if v.machine != machine:
            raise EnvelopeError("subject_mismatch", f"body.machine={v.machine} subject={machine}", kid=v.kid)
        if self.owner.get(machine) != v.kid:
            raise EnvelopeError("machine_not_allowed", f"{v.kid} may not sign for {machine}", kid=v.kid)
        if self.max_skew_ms and abs(v.ts - now_ms) > self.max_skew_ms:
            raise EnvelopeError("clock_skew", f"ts off by {(v.ts - now_ms) / 1000:.0f} s", kid=v.kid)
        p_start = period_start(v.ts, self.period_s)

        with self.store.tx():
            if kind == "telemetry":
                closed = int(self.store.get_meta("last_closed_period", "-1"))
                if p_start <= closed:
                    raise EnvelopeError("late", f"period {p_start} already closed", kid=v.kid)
            if not self.store.check_and_mark_seq(v.kid, v.seq):
                raise EnvelopeError("replay", f"seq {v.seq}", kid=v.kid)
            if kind == "telemetry":
                self.store.insert_reading(kid=v.kid, machine=machine, seq=v.seq, ts=v.ts, rx_ts=now_ms,
                                          period_start=p_start, body=v.body_str, sig=v.sig_b64)
        return Accepted(kind=kind, machine=machine, verified=v, rx_ms=now_ms)
