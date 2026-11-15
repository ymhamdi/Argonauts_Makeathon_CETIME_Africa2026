"""Period records (15 min; 1 min in dev mode): the leaves of the Merkle tree.

build_record() is a pure function of the signed raw readings, so the gateway (live)
and security/verify.py (audit) produce byte-identical records.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from .canonical import canonical_json, normalise
from .merkle import leaf_hash
from .siteconfig import machine_index

RECORD_VERSION = 1
DEFAULT_MAX_GAP_S = 30  # no energy is integrated across gaps longer than this


@dataclass(frozen=True)
class Reading:
    seq: int
    ts: int            # ms, from the signed body
    body_str: str      # exact signed body text
    values: Mapping[str, Any]


def period_start(ts_ms: int, period_s: int) -> int:
    return (ts_ms // 1000) // period_s * period_s


def raw_digest(readings: Iterable[Reading]) -> str:
    """SHA-256( SHA-256(body_1) || SHA-256(body_2) || ... ) in seq order."""
    h = hashlib.sha256()
    for r in sorted(readings, key=lambda r: r.seq):
        h.update(hashlib.sha256(r.body_str.encode("utf-8")).digest())
    return h.hexdigest()


def integrate_kwh(points: list[tuple[int, float]], max_gap_s: float = DEFAULT_MAX_GAP_S) -> float:
    """Trapezoid integration of W over ms timestamps -> kWh."""
    wh = 0.0
    for (t0, p0), (t1, p1) in zip(points, points[1:]):
        dt_s = (t1 - t0) / 1000.0
        if 0 < dt_s <= max_gap_s:
            wh += (p0 + p1) / 2.0 * dt_s / 3600.0
    return wh / 1000.0


def build_record(
    *,
    site: str,
    machine: str,
    device: str,
    start: int,
    period_s: int,
    readings: Iterable[Reading],
    power_vars: Iterable[str] = (),
    max_gap_s: float = DEFAULT_MAX_GAP_S,
) -> dict[str, Any]:
    rs = sorted(readings, key=lambda r: r.seq)
    if not rs:
        raise ValueError("a record needs at least one reading")
    names = sorted({k for r in rs for k in r.values})
    avg, mn, mx = {}, {}, {}
    for name in names:
        vals = [float(r.values[name]) for r in rs if r.values.get(name) is not None]
        if vals:
            avg[name] = sum(vals) / len(vals)
            mn[name] = min(vals)
            mx[name] = max(vals)
    kwh = {}
    by_ts = sorted(rs, key=lambda r: (r.ts, r.seq))
    for name in sorted(set(power_vars)):
        pts = [(r.ts, float(r.values[name])) for r in by_ts if r.values.get(name) is not None]
        if pts:
            kwh[name] = integrate_kwh(pts, max_gap_s)
    rec = {
        "v": RECORD_VERSION,
        "site": site,
        "machine": machine,
        "device": device,
        "period_start": start,
        "period_end": start + period_s,
        "n": len(rs),
        "seq_first": rs[0].seq,
        "seq_last": rs[-1].seq,
        "avg": avg,
        "min": mn,
        "max": mx,
        "kwh": kwh,
        "raw_digest": raw_digest(rs),
    }
    return normalise(rec)


class NotRealDataError(ValueError):
    """A simulated reading (or a reading of another site) reached a real record."""


def rebuild_period(rows: Iterable[Mapping[str, Any]], dep: Mapping[str, Any], site_id: str, start: int,
                   period_s: int) -> list[dict[str, Any]]:
    """All REAL records of one site and period from raw rows (keys: kid, machine, seq, ts,
    body), sorted by machine id = Merkle leaf order. Used by the gateway and the verifier.

    Every row must be a signed `"source":"measured"` reading of a machine of `site_id`;
    anything else raises NotRealDataError: simulated data never enters real records.
    """
    site = next((s for s in dep["sites"] if s["id"] == site_id), None)
    if site is None:
        raise ValueError(f"unknown site {site_id!r}")
    if site["source"] != "measured":
        raise NotRealDataError(f"{site_id} is a {site['source']} site: it has no real records")
    idx = machine_index(dep)
    power = {m["id"]: idx[m["id"]]["power_vars"] for m in site["machines"]}
    by_machine: dict[str, list[Reading]] = {}
    kid_of: dict[str, str] = {}
    for r in rows:
        body = json.loads(r["body"])
        if body.get("source") != "measured":
            raise NotRealDataError(f"{body.get('machine')} seq {body.get('seq')}: "
                                   f"source {body.get('source')!r} cannot enter a real record")
        if r["machine"] not in power or body.get("machine") != r["machine"]:
            raise NotRealDataError(f"{r['machine']} is not a machine of {site_id}")
        by_machine.setdefault(r["machine"], []).append(Reading(r["seq"], r["ts"], r["body"], body["values"]))
        kid_of.setdefault(r["machine"], r["kid"])
    return [
        build_record(site=site_id, machine=m, device=kid_of[m], start=start, period_s=period_s,
                     readings=by_machine[m], power_vars=power.get(m, ()))
        for m in sorted(by_machine)
    ]


def record_bytes(record: Mapping[str, Any]) -> bytes:
    return canonical_json(record)


def record_leaf(record: Mapping[str, Any]) -> bytes:
    return leaf_hash(record_bytes(record))
