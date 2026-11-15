"""Two-sided pipe settlement: E_sent (meter at the pipe outlet of one site) vs
E_received (meter at the pipe inlet of the other site), per period.

Pure function of the SIGNED raw meter readings, so the gateway (live) and
security/verify.py (audit) produce byte-identical settlement records.

    Q [W] = m_dot * c_p * (T_supply - T_return),   m_dot [kg/s] = flow [L/min] / 60 * rho [kg/L]

integrated with the trapezoid rule (no energy across gaps > 30 s) -> kWh.

    loss_pct = (E_sent - E_received) / E_sent * 100
    status   = "ok" iff -margin_pct <= loss_pct <= tolerance_pct, else "mismatch"

A physical pipe between two measured sites gives type "settlement"; a virtual pipe to
the digital twin gives type "settlement_sim" (never mixed with real settlements).
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Iterable, Mapping

from .canonical import canonical_json, normalise
from .records import DEFAULT_MAX_GAP_S, NotRealDataError, Reading, integrate_kwh, raw_digest
from .siteconfig import PipeInfo, machine_index

SETTLEMENT_VERSION = 1
DEFAULT_CP = 4186.0      # J/(kg K), water
DEFAULT_RHO = 1.0        # kg/L
MIN_KWH = 1e-6           # below this a side counts as "no energy"


def meter_power_w(values: Mapping[str, Any], params: Mapping[str, Any]) -> float | None:
    flow, t_sup, t_ret = values.get("flow"), values.get("T_supply"), values.get("T_return")
    if flow is None or t_sup is None or t_ret is None:
        return None
    rho = float(params.get("rho", DEFAULT_RHO))   # kg/L
    cp = float(params.get("c_p", DEFAULT_CP))      # J/(kg*K)
    return float(flow) / 60.0 * rho * cp * (float(t_sup) - float(t_ret))


def _side(rows: Iterable[Mapping[str, Any]], meter: str, info: Mapping[str, Any],
          real: bool) -> tuple[dict[str, Any], float] | None:
    readings = []
    for r in rows:
        body = json.loads(r["body"])
        if body.get("machine") != meter:
            raise ValueError(f"reading of {body.get('machine')} given as meter {meter}")
        if body.get("source") != info["source"] or (real and body.get("source") != "measured"):
            raise NotRealDataError(f"{meter} seq {body.get('seq')}: source {body.get('source')!r} "
                                   f"cannot settle as {'settlement' if real else 'settlement_sim'}")
        readings.append(Reading(r["seq"], r["ts"], r["body"], body["values"]))
    if not readings:
        return None
    rs = sorted(readings, key=lambda x: x.seq)
    pts = [(x.ts, p) for x in sorted(rs, key=lambda x: (x.ts, x.seq))
           if (p := meter_power_w(x.values, info["params"])) is not None]
    kwh = integrate_kwh(pts, DEFAULT_MAX_GAP_S)
    side = {"site": info["site"], "meter": meter, "source": info["source"], "n": len(rs),
            "seq_first": rs[0].seq, "seq_last": rs[-1].seq, "raw_digest": raw_digest(rs), "kwh": kwh}
    return side, kwh


def build_settlement(pipe: PipeInfo, dep: Mapping[str, Any], start: int, period_s: int,
                     sent_rows: Iterable[Mapping[str, Any]],
                     received_rows: Iterable[Mapping[str, Any]]) -> dict[str, Any] | None:
    """Settlement record for one pipe and period, or None if neither meter sent data.

    Rows: keys seq, ts, body (exact signed text), as stored by the gateway. Every row
    must be a reading of the right meter with the source of its site; for a real
    settlement both must be "measured" (NotRealDataError otherwise)."""
    idx = machine_index(dep)
    real = pipe.settlement_type == "settlement"
    sent = _side(list(sent_rows), pipe.from_meter, idx[pipe.from_meter], real)
    recv = _side(list(received_rows), pipe.to_meter, idx[pipe.to_meter], real)
    if sent is None and recv is None:
        return None
    e_sent = sent[1] if sent else 0.0
    e_recv = recv[1] if recv else 0.0
    loss = None
    if sent is None or recv is None:
        status, reason = "mismatch", f"no signed readings from {pipe.from_meter if sent is None else pipe.to_meter}"
    elif e_sent < MIN_KWH:
        status, reason = (("ok", None) if e_recv < MIN_KWH
                          else ("mismatch", "energy received but none sent"))
        loss = 0.0 if status == "ok" else None
    else:
        # compared at the canonical precision (6 decimals), so 10.000000000000002 % == 10 %
        loss = round((e_sent - e_recv) / e_sent * 100.0, 6)
        ok = -pipe.margin_pct <= loss <= pipe.tolerance_pct
        status = "ok" if ok else "mismatch"
        reason = None if ok else f"loss {loss:.1f} % outside [{-pipe.margin_pct:.1f}, {pipe.tolerance_pct:.1f}] %"
    rec = {
        "v": SETTLEMENT_VERSION, "type": pipe.settlement_type, "id": f"{pipe.id}:{start}",
        "pipe": pipe.id, "kind": pipe.kind, "carrier": pipe.carrier,
        "period_start": start, "period_end": start + period_s,
        "sent": sent[0] if sent else {"site": pipe.from_site, "meter": pipe.from_meter, "n": 0},
        "received": recv[0] if recv else {"site": pipe.to_site, "meter": pipe.to_meter, "n": 0},
        "e_sent_kwh": e_sent, "e_received_kwh": e_recv, "loss_pct": loss,
        "expected_loss_pct": pipe.expected_loss_pct, "tolerance_pct": pipe.tolerance_pct,
        "margin_pct": pipe.margin_pct, "status": status, "reason": reason,
        "lambda": None,  # ADMM price, set once ADMM runs
    }
    return normalise(rec)


def settlement_bytes(rec: Mapping[str, Any]) -> bytes:
    return canonical_json(rec)


def settlement_hash(rec: Mapping[str, Any]) -> str:
    return hashlib.sha256(settlement_bytes(rec)).hexdigest()


def settlement_anchor_message(rec: Mapping[str, Any]) -> bytes:
    """Hedera message (status ok only): the fingerprint + the two energies."""
    msg = {"v": 1, "type": rec["type"], "id": rec["id"], "pipe": rec["pipe"],
           "start": rec["period_start"], "end": rec["period_end"],
           "sent_kwh": rec["e_sent_kwh"], "received_kwh": rec["e_received_kwh"],
           "lambda": rec["lambda"], "sha256": settlement_hash(rec)}
    return json.dumps(msg, separators=(",", ":")).encode()
