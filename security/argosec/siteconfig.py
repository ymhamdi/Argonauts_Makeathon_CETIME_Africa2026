"""Deployment config (site.json v2) validation, indexes and fingerprint.

One file describes the whole deployment: several sites (measured nodes and digital
twins), their machines, and the pipes between sites. Structure:
contract/site.schema.json. Semantic rules ("type check", P = (A, L, tau)):

  * unique site ids; machine ids unique across the deployment; reserved ids
  * every carrier used is declared
  * links stay inside one site; source has an output and target an input of the
    link carrier; T_out(source) >= T_in_min(target) (<= T_in_max for cold)
  * per-kid machine binding: a kid signs for machines of ONE site only
  * twin rules: `twin_of` only in simulated sites, pointing at a measured machine with
    common variables; `divergence_thresholds` only on simulated sites
  * ports: machine + heat meter of the same site, carrier/direction consistent;
    meters are heat_meter with flow (L/min), T_supply, T_return (degC)
  * pipes: out port -> in port, carrier equal on pipe and both ports, temperature
    compatible; `physical` only between measured sites, anything touching a simulated
    site must be `virtual` (it settles to settlement_sim only)
  * optionally: every device is a known kid
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator

import jsonschema

from .canonical import canonical_json

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT_DIR = REPO_ROOT / "contract"
SCHEMA_PATH = CONTRACT_DIR / "site.schema.json"
# argonauts.<site>.<x> subjects published by the gateway would collide with a machine of that name
RESERVED_IDS = {"proof", "security", "gateway", "settlement", "settlement_sim", "alert"}
SOURCES = ("measured", "simulated")
METER_TYPE = "heat_meter"
METER_VARS = {"flow": "L/min", "T_supply": "degC", "T_return": "degC"}
DEFAULT_MARGIN_PCT = 5.0


def load_site(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def site_hash(site: dict[str, Any]) -> str:
    """SHA-256 of canonical JSON: independent of whitespace, key order and CRLF."""
    return hashlib.sha256(canonical_json(site)).hexdigest()


def _schema() -> dict[str, Any]:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


# ----------------------------------------------------------------------------- indexes
def iter_machines(dep: dict[str, Any]) -> Iterator[tuple[dict, dict]]:
    """(site, machine) for every machine of the deployment."""
    for s in dep["sites"]:
        for m in s["machines"]:
            yield s, m


def site_index(dep: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {s["id"]: s for s in dep["sites"]}


def machine_index(dep: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """machine id -> {site, source, device, type, params, variables {name: unit},
    power_vars, twin_of}."""
    out = {}
    for s, m in iter_machines(dep):
        out[m["id"]] = {
            "site": s["id"],
            "source": s["source"],
            "device": m["device"],
            "type": m["type"],
            "params": m.get("params", {}),
            "variables": {v["name"]: v["unit"] for v in m["variables"]},
            "power_vars": sorted(v["name"] for v in m["variables"] if v["unit"] == "W"),
            "twin_of": m.get("twin_of"),
        }
    return out


def device_machines(dep: dict[str, Any]) -> dict[str, list[str]]:
    """kid -> sorted machine ids it may sign for."""
    out: dict[str, list[str]] = {}
    for _, m in iter_machines(dep):
        out.setdefault(m["device"], []).append(m["id"])
    return {k: sorted(v) for k, v in out.items()}


def device_site(dep: dict[str, Any]) -> dict[str, str]:
    """kid -> site id (valid configs bind a kid to exactly one site)."""
    return {m["device"]: s["id"] for s, m in iter_machines(dep)}


def site_machines(dep: dict[str, Any], site_id: str) -> list[str]:
    return sorted(m["id"] for m in site_index(dep)[site_id]["machines"])


def measured_sites(dep: dict[str, Any]) -> list[str]:
    return [s["id"] for s in dep["sites"] if s["source"] == "measured"]


def twins(dep: dict[str, Any]) -> dict[str, str]:
    """twin machine id -> measured machine id."""
    return {m["id"]: m["twin_of"] for _, m in iter_machines(dep) if m.get("twin_of")}


@dataclass(frozen=True)
class PipeInfo:
    id: str
    kind: str                # physical | virtual
    carrier: str
    from_site: str
    to_site: str
    from_meter: str
    to_meter: str
    expected_loss_pct: float
    tolerance_pct: float     # max accepted loss in %
    margin_pct: float        # also: max accepted *negative* loss (received > sent)

    @property
    def settlement_type(self) -> str:
        return "settlement" if self.kind == "physical" else "settlement_sim"


def pipes(dep: dict[str, Any], margin_pct: float = DEFAULT_MARGIN_PCT) -> list[PipeInfo]:
    """Resolved pipes of a VALID config."""
    ports = {f"{s['id']}.{p['id']}": p for s in dep["sites"] for p in s["ports"]}
    out = []
    for p in dep["pipes"]:
        loss = float(p.get("expected_loss_pct", 0.0))
        tol = float(p["tolerance_pct"]) if "tolerance_pct" in p else loss + margin_pct
        out.append(PipeInfo(
            id=p["id"], kind=p["kind"], carrier=p["carrier"],
            from_site=p["from"].split(".")[0], to_site=p["to"].split(".")[0],
            from_meter=ports[p["from"]]["meter"], to_meter=ports[p["to"]]["meter"],
            expected_loss_pct=loss, tolerance_pct=tol, margin_pct=margin_pct))
    return out


# ----------------------------------------------------------------------------- checks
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


def _ports_of(m: dict, carrier: str, direction: str) -> list[dict]:
    return [p for p in m["inputs" if direction == "in" else "outputs"] if p["carrier"] == carrier]


def _check_machines(dep, carriers, known_kids) -> tuple[list[str], dict[str, tuple[dict, dict]]]:
    errors: list[str] = []
    machines: dict[str, tuple[dict, dict]] = {}
    site_ids: set[str] = set()
    kid_sites: dict[str, set[str]] = {}
    for s in dep["sites"]:
        if s["id"] in site_ids:
            errors.append(f"duplicate site id {s['id']!r}")
        site_ids.add(s["id"])
        if "divergence_thresholds" in s and s["source"] != "simulated":
            errors.append(f"{s['id']}: divergence_thresholds only make sense on a simulated (twin) site")
        for m in s["machines"]:
            mid = m["id"]
            if mid in machines:
                errors.append(f"duplicate machine id {mid!r} (ids are unique across all sites)")
            if mid in RESERVED_IDS:
                errors.append(f"machine id {mid!r} is reserved (gateway subject)")
            machines[mid] = (s, m)
            kid_sites.setdefault(m["device"], set()).add(s["id"])
            names = [x["name"] for x in m["variables"]]
            if len(names) != len(set(names)):
                errors.append(f"{mid}: duplicate variable names")
            for port in m["inputs"] + m["outputs"]:
                if port["carrier"] not in carriers:
                    errors.append(f"{mid}: carrier {port['carrier']!r} not declared in carriers")
            if m["type"] == METER_TYPE:
                units = {v["name"]: v["unit"] for v in m["variables"]}
                for name, unit in METER_VARS.items():
                    if units.get(name) != unit:
                        errors.append(f"{mid}: heat_meter needs variable {name} [{unit}]")
    for kid, sites in sorted(kid_sites.items()):
        if len(sites) > 1:
            errors.append(f"device {kid} signs for machines in several sites ({', '.join(sorted(sites))}); "
                          "one kid = one site")
    if known_kids is not None:
        kk = set(known_kids)
        for kid in sorted(kid_sites):
            if kid not in kk:
                errors.append(f"device {kid!r} has no public key in devices.json")

    # twins
    for mid, (s, m) in machines.items():
        target = m.get("twin_of")
        if target is None:
            continue
        if s["source"] != "simulated":
            errors.append(f"{mid}: twin_of is only allowed in a simulated site ({s['id']} is measured)")
        elif target not in machines:
            errors.append(f"{mid}: twin_of unknown machine {target!r}")
        elif machines[target][0]["source"] != "measured":
            errors.append(f"{mid}: twin_of {target} must be a measured machine")
        else:
            mine = {v["name"]: v["unit"] for v in m["variables"]}
            theirs = {v["name"]: v["unit"] for v in machines[target][1]["variables"]}
            if not any(theirs.get(n) == u for n, u in mine.items()):
                errors.append(f"{mid}: no variable in common with {target} (name and unit)")
    return errors, machines


def _check_links(dep, carriers, machines) -> list[str]:
    errors = []
    for s in dep["sites"]:
        for i, link in enumerate(s["links"]):
            src, dst, c = link["from"], link["to"], link["carrier"]
            where = f"{s['id']} link {i} ({src} -> {dst}, {c})"
            if c not in carriers:
                errors.append(f"{where}: carrier {c!r} not declared")
            missing = [x for x in (src, dst) if x not in machines]
            if missing:
                errors.append(f"{where}: unknown machine(s) {', '.join(missing)}")
                continue
            other = [x for x in (src, dst) if machines[x][0]["id"] != s["id"]]
            if other:
                errors.append(f"{where}: {', '.join(other)} is not in {s['id']} (between sites, declare a pipe)")
                continue
            if src == dst:
                errors.append(f"{where}: a machine cannot feed itself")
            outs = _ports_of(machines[src][1], c, "out")
            ins = _ports_of(machines[dst][1], c, "in")
            if not outs:
                errors.append(f"{where}: carrier mismatch - {src} has no {c!r} output")
            if not ins:
                errors.append(f"{where}: carrier mismatch - {dst} has no {c!r} input")
            if outs and ins:
                errors.extend(_check_temperature(where, src, dst, c, outs[0], ins[0]))
    return errors


def _check_ports(dep, carriers, machines) -> tuple[list[str], dict[str, tuple[dict, dict]]]:
    errors = []
    ports: dict[str, tuple[dict, dict]] = {}
    for s in dep["sites"]:
        for p in s["ports"]:
            key = f"{s['id']}.{p['id']}"
            where = f"port {key}"
            if key in ports:
                errors.append(f"{where}: duplicate port id")
            ports[key] = (s, p)
            if p["carrier"] not in carriers:
                errors.append(f"{where}: carrier {p['carrier']!r} not declared")
            for role in ("machine", "meter"):
                mid = p[role]
                if mid not in machines:
                    errors.append(f"{where}: unknown {role} {mid!r}")
                elif machines[mid][0]["id"] != s["id"]:
                    errors.append(f"{where}: {role} {mid} belongs to {machines[mid][0]['id']}, not {s['id']}")
            if p["meter"] in machines and machines[p["meter"]][1]["type"] != METER_TYPE:
                errors.append(f"{where}: meter {p['meter']} is not a {METER_TYPE}")
            if p["machine"] in machines and not _ports_of(machines[p["machine"]][1], p["carrier"], p["direction"]):
                side = "output" if p["direction"] == "out" else "input"
                errors.append(f"{where}: carrier mismatch - {p['machine']} has no {p['carrier']!r} {side}")
    return errors, ports


def _check_pipes(dep, carriers, machines, ports) -> list[str]:
    errors = []
    seen: set[str] = set()
    for p in dep["pipes"]:
        pid, c = p["id"], p["carrier"]
        where = f"pipe {pid} ({p['from']} -> {p['to']}, {c})"
        if pid in seen:
            errors.append(f"{where}: duplicate pipe id")
        seen.add(pid)
        if c not in carriers:
            errors.append(f"{where}: carrier {c!r} not declared")
        ends = []
        for ref, want in ((p["from"], "out"), (p["to"], "in")):
            if ref not in ports:
                errors.append(f"{where}: unknown port {ref!r}")
                continue
            s, port = ports[ref]
            if port["direction"] != want:
                errors.append(f"{where}: {ref} is an {port['direction']!r} port, expected {want!r}")
            if port["carrier"] != c:
                errors.append(f"{where}: carrier mismatch - pipe carries {c} but {ref} is a {port['carrier']} port")
            ends.append((s, port))
        if len(ends) != 2:
            continue
        (s_from, p_from), (s_to, p_to) = ends
        if s_from["id"] == s_to["id"]:
            errors.append(f"{where}: a pipe connects two different sites")
        simulated = [s["id"] for s in (s_from, s_to) if s["source"] == "simulated"]
        if p["kind"] == "physical" and simulated:
            errors.append(f"{where}: a physical pipe cannot reach the simulated site {simulated[0]} "
                          "(declare it kind 'virtual'; it settles to settlement_sim only)")
        if p["kind"] == "virtual" and not simulated:
            errors.append(f"{where}: virtual pipes are for twin sites; between two measured sites use 'physical'")
        src, dst = p_from["machine"], p_to["machine"]
        if src in machines and dst in machines and p_from["carrier"] == c == p_to["carrier"]:
            outs = _ports_of(machines[src][1], c, "out")
            ins = _ports_of(machines[dst][1], c, "in")
            if outs and ins:
                errors.extend(_check_temperature(where, src, dst, c, outs[0], ins[0]))
        if "tolerance_pct" in p and p["tolerance_pct"] < p.get("expected_loss_pct", 0):
            errors.append(f"{where}: tolerance_pct below expected_loss_pct would flag every period")
    return errors


def validate_site(site: Any, known_kids: Iterable[str] | None = None) -> list[str]:
    """Return human-readable errors; an empty list means valid."""
    v = jsonschema.Draft202012Validator(_schema())
    errors = [f"schema: {'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}"
              for e in sorted(v.iter_errors(site), key=lambda e: list(map(str, e.absolute_path)))]
    if errors:
        return errors
    carriers = set(site["carriers"])
    errs, machines = _check_machines(site, carriers, known_kids)
    errors += errs
    errors += _check_links(site, carriers, machines)
    errs, ports = _check_ports(site, carriers, machines)
    errors += errs
    errors += _check_pipes(site, carriers, machines, ports)
    return errors
