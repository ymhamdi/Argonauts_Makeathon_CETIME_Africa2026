"""Verify and store incoming envelopes.

Order of checks (cheap and stateless first, state changes last, all in one transaction):
  subject shape (known site, machine of that site) -> signature/format (argosec) ->
  body.machine == subject machine -> site.json says this kid may sign this machine ->
  body.source == the site's source -> values fit the machine type (names, units,
  ranges; a heartbeat carries only the node's control `mode`) -> clock skew -> late (period closed) ->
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
from argosec.siteconfig import check_heartbeat_values, check_values, machine_index, site_index

from .store import Store

log = logging.getLogger("argogw.ingest")
KINDS = ("telemetry", "heartbeat")


@dataclass(frozen=True)
class Accepted:
    kind: str
    site: str
    machine: str
    verified: Verified
    rx_ms: int


class Ingestor:
    def __init__(self, store: Store, keyring: Keyring, dep: dict[str, Any], period_s: int,
                 max_skew_s: float = 300.0):
        self.store = store
        self.keyring = keyring
        self.machines = machine_index(dep)
        self.sites = site_index(dep)
        self.period_s = period_s
        self.max_skew_ms = int(max_skew_s * 1000)

    def parse_subject(self, subject: str) -> tuple[str, str, str]:
        parts = subject.split(".")
        if len(parts) != 4 or parts[0] != "argonauts" or parts[1] not in self.sites or parts[3] not in KINDS:
            raise EnvelopeError("subject_mismatch", f"unexpected subject {subject}")
        site, machine = parts[1], parts[2]
        m = self.machines.get(machine)
        if m is None or m["site"] != site:
            raise EnvelopeError("subject_mismatch", f"{machine} is not a machine of {site}")
        return site, machine, parts[3]

    def handle(self, subject: str, data: bytes, now_ms: int | None = None) -> Accepted:
        """Raise EnvelopeError(reason) on rejection; store + return Accepted otherwise."""
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        site, machine, kind = self.parse_subject(subject)
        v = verify_envelope(data, self.keyring)
        if v.machine != machine:
            raise EnvelopeError("subject_mismatch", f"body.machine={v.machine} subject={machine}", kid=v.kid)
        m = self.machines[machine]
        if m["device"] != v.kid:
            raise EnvelopeError("machine_not_allowed", f"{v.kid} may not sign for {machine}", kid=v.kid)
        if v.source != m["source"]:
            # a twin claiming "measured", or a real node sending "simulated" data
            raise EnvelopeError("source_mismatch", f"{site} is {m['source']}, body says {v.source}", kid=v.kid)
        why = check_heartbeat_values(v.values) if kind == "heartbeat" else check_values(m["var_specs"], v.values)
        if why:
            # names, unit type (bool vs number) and range must match the machine's type in site.json
            raise EnvelopeError("bad_values", f"{machine}: {why}", kid=v.kid)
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
                self.store.insert_reading(kid=v.kid, site=site, machine=machine, source=v.source, seq=v.seq,
                                          ts=v.ts, rx_ts=now_ms, period_start=p_start, body=v.body_str,
                                          sig=v.sig_b64)
        return Accepted(kind=kind, site=site, machine=machine, verified=v, rx_ms=now_ms)
