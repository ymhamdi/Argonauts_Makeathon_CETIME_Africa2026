"""site.json validation and fingerprint.

Structure: contract/site.schema.json.  Semantics:
  * unique machine ids, unique variable names per machine
  * every carrier used is declared in "carriers"
  * link endpoints exist; source has an output and target an input of the link carrier
  * T_out(source) >= T_in_min(target)   (and <= T_in_max, used for cold inputs)
  * optionally: every machine's device is a known kid
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Iterable

import jsonschema

from .canonical import canonical_json

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT_DIR = REPO_ROOT / "contract"
SCHEMA_PATH = CONTRACT_DIR / "site.schema.json"
# argonauts.<site>.proof.status / .security.reject would collide with a machine of that name
RESERVED_IDS = {"proof", "security", "gateway"}


def load_site(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def site_hash(site: dict[str, Any]) -> str:
    """SHA-256 of canonical JSON: independent of whitespace, key order and CRLF."""
    return hashlib.sha256(canonical_json(site)).hexdigest()


def _schema() -> dict[str, Any]:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def _check_temperature(where: str, src: str, dst: str, carrier: str,
                       out: dict, inp: dict) -> list[str]:
    errs = []
    t_out = out.get("T_out")
    for bound, ok, word in (("T_in_min", lambda t, b: t >= b, ">="),
                            ("T_in_max", lambda t, b: t <= b, "<=")):
        if bound not in inp:
            continue
        b = inp[bound]
        if t_out is None:
            errs.append(f"{where}: {dst} requires {bound}={b} degC but {src} declares no T_out")
        elif not ok(t_out, b):
            errs.append(f"{where}: TEMPERATURE - {dst} needs {carrier} at {word} {b} degC "
                        f"but {src} delivers {t_out} degC")
    return errs


def validate_site(site: Any, known_kids: Iterable[str] | None = None) -> list[str]:
    """Return human-readable errors; an empty list means valid."""
    v = jsonschema.Draft202012Validator(_schema())
    errors = [f"schema: {'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}"
              for e in sorted(v.iter_errors(site), key=lambda e: list(map(str, e.absolute_path)))]
    if errors:
        return errors

    carriers = set(site["carriers"])
    machines: dict[str, dict] = {}
    for m in site["machines"]:
        if m["id"] in machines:
            errors.append(f"duplicate machine id {m['id']!r}")
        if m["id"] in RESERVED_IDS:
            errors.append(f"machine id {m['id']!r} is reserved (gateway subject)")
        machines[m["id"]] = m
        names = [x["name"] for x in m["variables"]]
        if len(names) != len(set(names)):
            errors.append(f"{m['id']}: duplicate variable names")
        for port in m["inputs"] + m["outputs"]:
            if port["carrier"] not in carriers:
                errors.append(f"{m['id']}: carrier {port['carrier']!r} not declared in carriers")
    if known_kids is not None:
        kk = set(known_kids)
        for m in site["machines"]:
            if m["device"] not in kk:
                errors.append(f"{m['id']}: device {m['device']!r} has no public key in devices.json")

    for i, link in enumerate(site["links"]):
        src, dst, c = link["from"], link["to"], link["carrier"]
        where = f"link {i} ({src} -> {dst}, {c})"
        if c not in carriers:
            errors.append(f"{where}: carrier {c!r} not declared")
        missing = [x for x in (src, dst) if x not in machines]
        if missing:
            errors.append(f"{where}: unknown machine(s) {', '.join(missing)}")
            continue
        if src == dst:
            errors.append(f"{where}: a machine cannot feed itself")
        outs = [p for p in machines[src]["outputs"] if p["carrier"] == c]
        ins = [p for p in machines[dst]["inputs"] if p["carrier"] == c]
        if not outs:
            errors.append(f"{where}: carrier mismatch - {src} has no {c!r} output")
        if not ins:
            errors.append(f"{where}: carrier mismatch - {dst} has no {c!r} input")
        if outs and ins:
            errors.extend(_check_temperature(where, src, dst, c, outs[0], ins[0]))
    return errors


def machine_index(site: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """machine id -> {device, type, variables {name: unit}, power_vars}."""
    out = {}
    for m in site["machines"]:
        out[m["id"]] = {
            "device": m["device"],
            "type": m["type"],
            "variables": {v["name"]: v["unit"] for v in m["variables"]},
            "power_vars": sorted(v["name"] for v in m["variables"] if v["unit"] == "W"),
        }
    return out


def device_machines(site: dict[str, Any]) -> dict[str, list[str]]:
    """kid -> sorted machine ids it may sign for."""
    out: dict[str, list[str]] = {}
    for m in site["machines"]:
        out.setdefault(m["device"], []).append(m["id"])
    return {k: sorted(v) for k, v in out.items()}
