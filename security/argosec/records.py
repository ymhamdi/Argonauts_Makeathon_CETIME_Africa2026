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
from .siteconfig import evaluate_formula, machine_index

RECORD_VERSION = 3   # v2: "shared" (another machine's physical sensor); v3: "estimated" (power the
                     # frame does not carry, e.g. P_pump = P_nominal * duty, filled from the reading)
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
    shared: Mapping[str, tuple[str, Iterable[Reading]]] | None = None,
    estimated: Mapping[str, str] | None = None,
    params: Mapping[str, Any] | None = None,
    version: int = RECORD_VERSION,
) -> dict[str, Any]:
    """`shared`: variable -> ("<machine>.<variable>", readings of that machine). Such a
    variable is one physical sensor signed once, by the other machine: its statistics
    are taken from those readings (never from this machine's own) and the record lists
    it under "shared", so it is not presented as an independent measurement.

    `estimated` (record v3): variable -> contract formula over the machine's parameters
    and the reading's own signed values (e.g. P_pump = P_nominal * duty). Where a reading
    does not carry the variable (v4 frames have no P_pump), the record computes it from
    that reading; it is listed under "estimated", never presented as measured."""
    rs = sorted(readings, key=lambda r: r.seq)
    if not rs:
        raise ValueError("a record needs at least one reading")
    shared = dict(shared or {})
    est = dict(estimated or {}) if version >= 3 else {}
    # (ts, seq, value) points per variable: own readings, or the shared sensor's
    series: dict[str, list[tuple[int, int, Any]]] = {}
    for name in sorted({k for r in rs for k in r.values} - set(shared)):
        series[name] = [(r.ts, r.seq, r.values[name]) for r in rs if r.values.get(name) is not None]
    filled = {}
    for name, formula in sorted(est.items()):
        pts = []
        for r in rs:
            v = r.values.get(name)
            if v is None:
                v = evaluate_formula(formula, {**(params or {}), **r.values})
                if v is not None:
                    filled[name] = formula
            if v is not None:
                pts.append((r.ts, r.seq, v))
        if pts:
            series[name] = pts
    for name, (ref, src) in shared.items():
        src_var = ref.split(".", 1)[1]
        series[name] = [(r.ts, r.seq, r.values[src_var]) for r in src if r.values.get(src_var) is not None]
    avg, mn, mx = {}, {}, {}
    for name in sorted(series):
        vals = [float(v) for _, _, v in series[name]]
        if vals:
            avg[name] = sum(vals) / len(vals)
            mn[name] = min(vals)
            mx[name] = max(vals)
    kwh = {}
    for name in sorted(set(power_vars)):
        pts = [(ts, float(v)) for ts, _, v in sorted(series.get(name, []), key=lambda x: (x[0], x[1]))]
        if pts:
            kwh[name] = integrate_kwh(pts, max_gap_s)
    rec = {
        "v": version,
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
        "shared": {name: ref for name, (ref, _) in sorted(shared.items())},
    }
    if version >= 3:
        rec["estimated"] = filled
    return normalise(rec)


class NotRealDataError(ValueError):
    """A simulated reading (or a reading of another site) reached a real record."""


def estimated_power(var_specs: Mapping[str, Mapping[str, Any]]) -> dict[str, str]:
    """Power variables a record fills from the reading when the frame does not carry them:
    kind estimated, a formula, sampled (agg != formula), unit W (v4: P_pump)."""
    return {n: s["formula"] for n, s in var_specs.items()
            if s["kind"] == "estimated" and s.get("formula") and s["agg"] != "formula" and s["unit"] == "W"}


def rebuild_period(rows: Iterable[Mapping[str, Any]], dep: Mapping[str, Any], site_id: str, start: int,
                   period_s: int, version: int = RECORD_VERSION) -> list[dict[str, Any]]:
    """All REAL records of one site and period from raw rows (keys: kid, machine, seq, ts,
    body), sorted by machine id = Merkle leaf order. Used by the gateway and the verifier.

    Every row must be a signed `"source":"measured"` reading of a machine of `site_id`;
    anything else raises NotRealDataError: simulated data never enters real records.
    `version`: the record format (the verifier rebuilds an older batch in its own).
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
                     readings=by_machine[m], power_vars=power.get(m, ()),
                     shared={var: (ref, by_machine.get(ref.split(".", 1)[0], []))
                             for var, ref in idx[m]["shared"].items()},
                     estimated=estimated_power(idx[m]["var_specs"]), params=idx[m]["params"], version=version)
        for m in sorted(by_machine)
    ]


def record_bytes(record: Mapping[str, Any]) -> bytes:
    return canonical_json(record)


def record_leaf(record: Mapping[str, Any]) -> bytes:
    return leaf_hash(record_bytes(record))
