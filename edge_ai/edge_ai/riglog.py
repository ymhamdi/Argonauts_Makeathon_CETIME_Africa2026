"""Rig logger core: bus messages -> per-session CSV files, nothing dropped.

Bus-independent: the NATS adapter (``tools/rig_logger.py``) and the dry-run test both
call :meth:`RigLogger.handle` with ``(subject, payload bytes)``.

Per session directory (``<out>/<YYYYmmdd-HHMMSS>/``):

* ``messages.csv``: EVERY message as received (lossless): receive time, subject,
  ``verified`` flag, payload as UTF-8 text (or ``b64:`` + base64 if it is not text).
  Unknown subjects, malformed JSON, records, statuses, settlements... all land here.
* ``values.csv``: one row per variable of every envelope that carries ``values``
  (``*.verified``, raw ``*.telemetry``, ``*.heartbeat``), in long format with canonical
  names (``machine`` + contract ``variable``) and contract units. ``verified`` = 1 only
  for rows from ``*.verified`` (checked by the gateway); raw/unverified rows have 0, so
  data survives if the trust layer fails. Variables or machines that the contract does not
  know (INA226, ADXL345, TEG, ...) are kept with ``in_contract = 0`` and an empty unit.
* ``session.json``: metadata (start/end, subjects, counts). Never contains credentials.

Units: the boards already publish contract units (docs/variables.md), so values are
written unchanged; the unit column comes from ``data/contract_v3.json``.
"""

from __future__ import annotations

import base64
import csv
import json
import math
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

CONTRACT_TABLE = Path(__file__).with_name("data") / "contract_v3.json"

MESSAGE_COLS = ["rx_unix_ms", "stream", "verified", "subject", "kind", "bytes", "payload"]
VALUE_COLS = ["rx_unix_ms", "ts_ms", "ts_iso", "stream", "verified", "site", "machine", "kind", "variable",
              "value", "unit", "in_contract", "kid", "seq", "source"]


def load_contract_table(path: Path = CONTRACT_TABLE) -> dict:
    return json.loads(Path(path).read_text())["machines"]


def parse_subject(subject: str) -> tuple[str, str, str]:
    """``argonauts.<site>.<machine>.<kind>`` -> (site, machine, kind); other shapes -> best effort."""
    parts = subject.split(".")
    if len(parts) >= 4 and parts[0] == "argonauts":
        return parts[1], ".".join(parts[2:-1]), parts[-1]
    if len(parts) == 3 and parts[0] == "argonauts":  # argonauts.<site>.alert / .settlement
        return parts[1], "", parts[2]
    return "", "", parts[-1] if parts else ""


def _fmt_value(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (int, float)):
        return repr(float(v)) if math.isfinite(float(v)) else ""
    if isinstance(v, str):
        return v
    return json.dumps(v, separators=(",", ":"))


@dataclass
class SessionStats:
    messages: int = 0
    value_rows: int = 0
    by_stream: dict = field(default_factory=dict)
    unparsed: int = 0
    unknown_machines: set = field(default_factory=set)
    unknown_variables: set = field(default_factory=set)


class RigLogger:
    def __init__(self, out_dir: str | Path, session: Optional[str] = None, contract: Optional[dict] = None,
                 meta: Optional[dict] = None, flush_every_s: float = 2.0):
        self.contract = contract if contract is not None else load_contract_table()
        session = session or datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        self.dir = Path(out_dir) / session
        self.dir.mkdir(parents=True, exist_ok=False)
        self._mf = open(self.dir / "messages.csv", "w", newline="", encoding="utf-8")
        self._vf = open(self.dir / "values.csv", "w", newline="", encoding="utf-8")
        self._mw = csv.writer(self._mf)
        self._vw = csv.writer(self._vf)
        self._mw.writerow(MESSAGE_COLS)
        self._vw.writerow(VALUE_COLS)
        self.stats = SessionStats()
        self.meta = {"session": session, "started_utc": datetime.now(timezone.utc).isoformat(),
                     "contract_table": json.loads(CONTRACT_TABLE.read_text()).get("_source", ""), **(meta or {})}
        self._last_flush = time.monotonic()
        self.flush_every_s = flush_every_s
        self._write_meta()

    # ------------------------------------------------------------------ public
    def handle(self, subject: str, data: bytes, rx_unix_ms: Optional[int] = None) -> None:
        """Record one bus message. Never raises on bad input: it is logged raw instead."""
        rx = int(rx_unix_ms if rx_unix_ms is not None else time.time() * 1000)
        site, machine, kind = parse_subject(subject)
        verified = kind == "verified"
        stream = "verified" if verified else ("raw" if kind == "telemetry" else kind or "other")
        try:
            text = data.decode("utf-8")
            payload = text
        except UnicodeDecodeError:
            text, payload = None, "b64:" + base64.b64encode(data).decode("ascii")
        self._mw.writerow([rx, stream, int(verified), subject, kind, len(data), payload])
        st = self.stats
        st.messages += 1
        st.by_stream[stream] = st.by_stream.get(stream, 0) + 1
        if text is not None:
            try:
                self._values(json.loads(text), rx, stream, verified, site, machine, kind)
            except (ValueError, TypeError, AttributeError):
                st.unparsed += 1
        else:
            st.unparsed += 1
        if time.monotonic() - self._last_flush > self.flush_every_s:
            self.flush()

    def flush(self) -> None:
        self._mf.flush()
        self._vf.flush()
        self._last_flush = time.monotonic()

    def close(self) -> None:
        self.flush()
        self._mf.close()
        self._vf.close()
        self.meta["ended_utc"] = datetime.now(timezone.utc).isoformat()
        self._write_meta()

    def note(self, **kv: Any) -> None:
        """Add metadata (subjects, errors...) to session.json. Do not pass secrets."""
        for k, v in kv.items():
            if isinstance(self.meta.get(k), list):
                self.meta[k].append(v)
            else:
                self.meta[k] = v
        self._write_meta()

    # ------------------------------------------------------------------ internals
    def _values(self, env: Any, rx: int, stream: str, verified: bool, site: str, machine: str, kind: str) -> None:
        if not isinstance(env, dict):
            return
        body = env.get("body")
        inner = json.loads(body) if isinstance(body, str) else (body if isinstance(body, dict) else env)
        values = inner.get("values")
        if not isinstance(values, dict):
            return
        machine = inner.get("machine") or env.get("machine") or machine
        ts = inner.get("ts", env.get("ts"))
        ts_ms = int(ts) if isinstance(ts, (int, float)) else ""
        ts_iso = (datetime.fromtimestamp(ts_ms / 1000, timezone.utc).isoformat(timespec="milliseconds")
                  if ts_ms != "" else "")
        cm = self.contract.get(machine)
        if cm is None:
            self.stats.unknown_machines.add(machine)
        site = site or (cm or {}).get("site", "")
        kid = env.get("kid") or inner.get("device", "")
        seq = inner.get("seq", env.get("seq", ""))
        source = inner.get("source", env.get("source", ""))
        for var, v in values.items():
            known = cm is not None and var in cm["variables"]
            if cm is not None and not known:
                self.stats.unknown_variables.add(f"{machine}.{var}")
            unit = cm["variables"][var]["unit"] if known else ""
            self._vw.writerow([rx, ts_ms, ts_iso, stream, int(verified), site, machine, kind, var, _fmt_value(v),
                               unit, int(known), kid, seq, source])
            self.stats.value_rows += 1

    def _write_meta(self) -> None:
        st = self.stats
        meta = {**self.meta, "messages": st.messages, "value_rows": st.value_rows, "by_stream": st.by_stream,
                "unparsed": st.unparsed, "unknown_machines": sorted(st.unknown_machines),
                "unknown_variables": sorted(st.unknown_variables)}
        (self.dir / "session.json").write_text(json.dumps(meta, indent=1))


def read_values(path: str | Path):
    """values.csv -> list of dict rows (for replay / analysis)."""
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))
