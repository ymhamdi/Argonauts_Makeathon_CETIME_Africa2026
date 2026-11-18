"""Deployment config (site.json v4) validation, indexes and fingerprint.

One file describes the whole deployment: the machine TYPES (templates: variables and
parameters, each with its unit), several sites (measured nodes and digital twins) whose
machines are instances of those types, and the pipes between sites. Structure:
contract/site.schema.json. Semantic rules ("type check", P = (A, L, tau)):

  * types: variable names unique (base + variant), port temperatures name a degC
    parameter, order rules compare two parameters of the same unit, `range` only on
    numeric units; pipe_meter = flow [L/min], T_supply, T_return [degC]; ambient = T_amb
  * instances: known type (+ variant iff the type has variants); every required
    parameter present, no unknown parameter, unit == the type's unit, limits
    (exclusive_min/min/max) and order rules hold (physical plausibility, after Ons's
    integration_machines step 5), one ambient machine per site
  * variable kinds: `status` only for bool; `estimated` needs a formula (+ - * / over
    numbers and known parameters/variables, and `meter.<x>` = the pipe meter on the
    machine's own site port, same board), no formula cycles; `variable_overrides` only
    on the type's variables
  * 5 s window `agg`: `mean` (numbers), `last`, `any` (bool: true if true at any
    sample), `formula` (estimated, computed by the ESP32 from the window values)
  * `control`: setpoint keep-alive < STM32 timeout, decisions not faster than keep-alive,
    keeper stale limit >= decision period and > STM32 timeout; the MPC bound
    T_max_mpc < every heater's STM32 clamp T_clamp (< its KSD301 cutoff T_max: type rule)
  * shared sensors: `shared_sensor` points at a measured, non-shared variable of the
    same unit on ANOTHER machine of the same site and board; pipe meters never share
    and their flow/T_supply/T_return stay measured and required (settlement compares
    the two ends, they must be independent sensors)
  * unique site ids; machine ids unique across the deployment; reserved ids
  * every carrier used is declared
  * links stay inside one site; source has an output and target an input of the
    link carrier; T_out(source) >= T_in_min(target) (<= T_in_max for cold)
  * per-kid machine binding: a kid signs for machines of ONE site only
  * twin rules: `twin_of` only in simulated sites, pointing at a measured machine of
    the same type and variant; `divergence_thresholds` only on simulated sites
  * ports: machine + pipe meter of the same site, carrier/direction consistent
  * pipes: out port -> in port, carrier equal on pipe and both ports, temperature
    compatible; `physical` only between measured sites, anything touching a simulated
    site must be `virtual` (it settles to settlement_sim only)
  * optionally: every device is a known kid
"""
from __future__ import annotations

import ast
import hashlib
import json
import operator
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping

import jsonschema

from .canonical import canonical_json

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT_DIR = REPO_ROOT / "contract"
SCHEMA_PATH = CONTRACT_DIR / "site.schema.json"
# argonauts.<site>.<x> subjects published by the gateway would collide with a machine of that name
RESERVED_IDS = {"proof", "security", "gateway", "settlement", "settlement_sim", "alert"}
SOURCES = ("measured", "simulated")
METER_TYPE = "pipe_meter"
METER_VARS = {"flow": "L/min", "T_supply": "degC", "T_return": "degC"}
FLOW_RANGE_PARAM = "flow_range_min"   # pipe_meter: lowest flow the flowmeter measures (YF-S201: 1.0 L/min)
CLAMP_PARAM = "T_clamp"               # heater: STM32 software clamp, between control.T_max_mpc and T_max (KSD301)
AMBIENT_TYPE = "ambient"
AMBIENT_VARS = {"T_amb": "degC"}
BOOL_UNIT = "bool"
POWER_UNIT = "W"
DEFAULT_MARGIN_PCT = 5.0
_OPS = {"<": operator.lt, "<=": operator.le}
_PORT_TEMPS = {"inputs": ("T_in_min", "T_in_max"), "outputs": ("T_out",)}
STATUS_KIND = "status"
METER_NS = "meter"           # formula namespace: the pipe meter on the machine's own site port
AGGS = ("mean", "last", "any", "formula")
# Control mode of a node's STM32 (heartbeat `mode`); the index is the UART code (docs/uart.md)
CONTROL_MODES = ("boot_safe", "remote", "local_fallback", "safe")
# Why a node latched mode safe (heartbeat `trip`, only with mode safe): the hot tank's leak sensor, or
# its top above control.T_safe_trip. The STM32 keeps the reason until the explicit reset.
SAFE_MODE = "safe"
SAFE_TRIPS = ("leak", "overheat")
SAFE_TRIP_PARAM = "T_safe_trip"     # control: the STM32 safety trip on the hot tank top
_FORMULA_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}


def load_site(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def site_hash(site: dict[str, Any]) -> str:
    """SHA-256 of canonical JSON: independent of whitespace, key order and CRLF."""
    return hashlib.sha256(canonical_json(site)).hexdigest()


def _schema() -> dict[str, Any]:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


# ----------------------------------------------------------------------------- templates
class TemplateError(ValueError):
    pass


def resolve_type(dep: dict[str, Any], type_name: str, variant: str | None = None) -> dict[str, Any]:
    """Merged template of a type (+ variant): inputs, outputs, params, rules, variables.
    Variant entries are appended to the base ones."""
    types = dep.get("machine_types", {})
    if type_name not in types:
        raise TemplateError(f"unknown machine type {type_name!r}")
    t = types[type_name]
    variants = t.get("variants", {})
    if variants and variant is None:
        raise TemplateError(f"type {type_name} has variants ({', '.join(sorted(variants))}): set \"variant\"")
    if variant is not None and variant not in variants:
        raise TemplateError(f"unknown variant {variant!r} of type {type_name}"
                            + (f" (variants: {', '.join(sorted(variants))})" if variants else " (it has none)"))
    parts = [t] + ([variants[variant]] if variant is not None else [])
    out: dict[str, Any] = {"type": type_name, "variant": variant, "emulates": t.get("emulates"),
                           "inputs": [], "outputs": [], "params": {}, "rules": [], "variables": []}
    for part in parts:
        for key in ("inputs", "outputs", "rules", "variables"):
            out[key] += part.get(key, [])
        out["params"].update(part.get("params", {}))
    return out


def resolve_machine(dep: dict[str, Any], m: dict[str, Any]) -> dict[str, Any]:
    """A machine instance expanded with its template: ports carry numeric temperatures
    (taken from the instance's parameters), variables carry name/unit/kind/range."""
    t = resolve_type(dep, m["type"], m.get("variant"))
    values = {k: v["value"] for k, v in m.get("params", {}).items()}
    ports = {}
    for side, temps in _PORT_TEMPS.items():
        ports[side] = []
        for spec in t[side]:
            port = {"carrier": spec["carrier"]}
            for key in temps:
                if key in spec and spec[key] in values:
                    port[key] = values[spec[key]]
            ports[side].append(port)
    overrides, shared = m.get("variable_overrides", {}), m.get("shared_sensor", {})
    variables = []
    for v in t["variables"]:
        v = {**v, **{k: x for k, x in overrides.get(v["name"], {}).items() if k != "note"}}
        if v["name"] in shared:
            v["shared"] = shared[v["name"]]
        variables.append(v)
    return {"id": m["id"], "type": m["type"], "variant": m.get("variant"), "device": m["device"],
            "twin_of": m.get("twin_of"), "emulates": t["emulates"], "inputs": ports["inputs"],
            "outputs": ports["outputs"], "variables": variables, "params": values,
            "param_specs": t["params"], "param_meta": m.get("params", {}), "shared": dict(shared)}


# ----------------------------------------------------------------------------- indexes
def iter_machines(dep: dict[str, Any]) -> Iterator[tuple[dict, dict]]:
    """(site, machine instance) for every machine of the deployment."""
    for s in dep["sites"]:
        for m in s["machines"]:
            yield s, m


def site_index(dep: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {s["id"]: s for s in dep["sites"]}


def machine_index(dep: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """machine id -> {site, source, device, type, variant, params {name: value},
    variables {name: unit}, var_specs {name: {unit, kind, optional, range, shared...}},
    power_vars, shared {variable: "<machine>.<variable>"}, meter (the pipe meter on its
    site port: `meter.<x>` in formulas, or None), twin_of} for a VALID config."""
    out = {}
    for s, m in iter_machines(dep):
        r = resolve_machine(dep, m)
        port_meter = {p["machine"]: p["meter"] for p in s.get("ports", [])}
        out[m["id"]] = {
            "site": s["id"],
            "source": s["source"],
            "device": m["device"],
            "type": m["type"],
            "variant": m.get("variant"),
            "params": r["params"],
            "variables": {v["name"]: v["unit"] for v in r["variables"]},
            "var_specs": {v["name"]: v for v in r["variables"]},
            "power_vars": sorted(v["name"] for v in r["variables"] if v["unit"] == POWER_UNIT),
            "shared": r["shared"],
            "meter": port_meter.get(m["id"]),
            "twin_of": m.get("twin_of"),
        }
    return out


def check_values(var_specs: dict[str, dict[str, Any]], values: dict[str, Any]) -> str | None:
    """None if `values` fit the machine's variables (names, unit type, range), else why.
    null is always allowed (sensor missing); bool units take true/false only; a variable
    that comes from a shared sensor is sent once, by the sensor's own machine."""
    for k, v in values.items():
        spec = var_specs.get(k)
        if spec is None:
            return f"unknown variable {k!r}"
        if v is None:
            continue
        if spec.get("shared"):
            return f"{k} is read from the shared sensor {spec['shared']}: send it once, there"
        if spec["unit"] == BOOL_UNIT:
            if not isinstance(v, bool):
                return f"{k} [bool] must be true/false"
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return f"{k} [{spec['unit']}] must be a number, not a {'bool' if isinstance(v, bool) else type(v).__name__}"
        lo_hi = spec.get("range")
        if lo_hi and not lo_hi[0] <= v <= lo_hi[1]:
            return f"{k}={v} outside [{lo_hi[0]}, {lo_hi[1]}] {spec['unit']}"
    return None


def below_range(info: Mapping[str, Any], values: Mapping[str, Any]) -> list[str]:
    """Variables of one reading below the range of their sensor: a pipe meter's `flow`
    under its `flow_range_min` (0 included: a YF-S201 cannot tell 0 from 0.9 L/min).
    Such a reading is valid and signed, but a settlement period containing one is
    unmetered (docs/dashboard-api.md section 7). `info` = machine_index(dep)[machine]."""
    lo = info["params"].get(FLOW_RANGE_PARAM)
    v = values.get("flow")
    if lo is None or v is None or isinstance(v, bool) or not isinstance(v, (int, float)):
        return []
    return ["flow"] if v < lo else []


def check_heartbeat_values(values: dict[str, Any]) -> str | None:
    """A heartbeat carries nothing, or the node's control mode: {"mode": "remote"}; in mode
    safe also why it tripped: {"mode": "safe", "trip": "leak"}."""
    for k, v in values.items():
        if k == "mode":
            if v is not None and v not in CONTROL_MODES:
                return f"mode {v!r} is not one of {', '.join(CONTROL_MODES)}"
        elif k == "trip":
            if values.get("mode") != SAFE_MODE:
                return "'trip' only comes with mode safe"
            if v is not None and v not in SAFE_TRIPS:
                return f"trip {v!r} is not one of {', '.join(SAFE_TRIPS)}"
        else:
            return f"a heartbeat carries only 'mode' (and 'trip' in mode safe), not {k!r}"
    return None


def formula_names(formula: str) -> set[str]:
    """Names a formula uses ("x" or "meter.x"). ValueError unless it is only + - * / and
    parentheses over numbers and names."""
    try:
        tree = ast.parse(formula, mode="eval")
    except SyntaxError as e:
        raise ValueError(f"not an arithmetic expression ({e.msg})") from None
    names: set[str] = set()

    def walk(n: ast.AST) -> None:
        if isinstance(n, ast.Expression):
            walk(n.body)
        elif isinstance(n, ast.BinOp) and type(n.op) in _FORMULA_OPS:
            walk(n.left)
            walk(n.right)
        elif isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
            walk(n.operand)
        elif isinstance(n, ast.Constant) and type(n.value) in (int, float):
            pass
        elif isinstance(n, ast.Name):
            names.add(n.id)
        elif isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == METER_NS:
            names.add(f"{METER_NS}.{n.attr}")
        else:
            raise ValueError(f"only + - * / ( ), numbers, names and {METER_NS}.<name> are allowed, "
                             f"not {type(n).__name__}")
    walk(tree)
    return names


def evaluate_formula(formula: str, names: Mapping[str, Any]) -> float | None:
    """Value of a contract formula; None if an input is missing or null (no sensor),
    or on a division by zero. This is the reference for the firmware's computation."""
    formula_names(formula)

    def ev(n: ast.AST) -> float | None:
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.BinOp):
            a, b = ev(n.left), ev(n.right)
            if a is None or b is None or (isinstance(n.op, ast.Div) and b == 0):
                return None
            return _FORMULA_OPS[type(n.op)](a, b)
        if isinstance(n, ast.UnaryOp):
            v = ev(n.operand)
            return None if v is None else (-v if isinstance(n.op, ast.USub) else v)
        if isinstance(n, ast.Constant):
            return n.value
        key = n.id if isinstance(n, ast.Name) else f"{METER_NS}.{n.attr}"  # type: ignore[attr-defined]
        v = names.get(key)
        return None if v is None or isinstance(v, bool) else float(v)
    return ev(ast.parse(formula, mode="eval"))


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


def _check_types(dep: dict[str, Any], carriers: set[str]) -> list[str]:
    errors = []
    for tname, t in dep["machine_types"].items():
        for vname in sorted(t.get("variants", {})) or [None]:
            r = resolve_type(dep, tname, vname)
            where = f"machine type {tname}" + (f"/{vname}" if vname else "")
            names = [v["name"] for v in r["variables"]]
            for n in sorted({n for n in names if names.count(n) > 1}):
                errors.append(f"{where}: duplicate variable {n!r}")
            for v in r["variables"]:
                if "range" in v:
                    lo, hi = v["range"]
                    if v["unit"] == BOOL_UNIT:
                        errors.append(f"{where}: {v['name']} is bool, it cannot have a range")
                    elif lo > hi:
                        errors.append(f"{where}: {v['name']} range [{lo}, {hi}] is empty")
            params = r["params"]
            errors += _check_kinds(where, r["variables"], params, _meter_names(dep))
            for side, temps in _PORT_TEMPS.items():
                for spec in r[side]:
                    if spec["carrier"] not in carriers:
                        errors.append(f"{where}: carrier {spec['carrier']!r} not declared in carriers")
                    for key in temps:
                        ref = spec.get(key)
                        if ref is None:
                            continue
                        if ref not in params:
                            errors.append(f"{where}: {side} {key} names unknown parameter {ref!r}")
                        elif params[ref]["unit"] != "degC":
                            errors.append(f"{where}: {side} {key} -> {ref} must be in degC, not {params[ref]['unit']}")
            for a, op, b in r["rules"]:
                missing = [x for x in (a, b) if x not in params]
                if missing:
                    errors.append(f"{where}: rule [{a} {op} {b}] names unknown parameter {', '.join(missing)}")
                elif params[a]["unit"] != params[b]["unit"]:
                    errors.append(f"{where}: rule [{a} {op} {b}] compares {params[a]['unit']} with {params[b]['unit']}")
            units = {v["name"]: v["unit"] for v in r["variables"]}
            for special, needed in ((METER_TYPE, METER_VARS), (AMBIENT_TYPE, AMBIENT_VARS)):
                if tname == special:
                    for name, unit in needed.items():
                        if units.get(name) != unit:
                            errors.append(f"{where}: needs variable {name} [{unit}]")
            if tname == METER_TYPE:
                errors += _check_meter_vars(where, r["variables"])
    return errors


def _meter_names(dep: dict[str, Any]) -> set[str]:
    """`meter.<x>` names a formula may use: the pipe_meter type's variables and parameters."""
    if METER_TYPE not in dep.get("machine_types", {}):
        return set()
    r = resolve_type(dep, METER_TYPE)
    return {f"{METER_NS}.{n}" for n in [*r["params"], *(v["name"] for v in r["variables"])]}


def _check_kinds(where: str, variables: list[dict], params: dict, meter_names: set[str] = frozenset(),
                 all_variables: list[dict] | None = None) -> list[str]:
    """status <=> a bool state bit; estimated needs a formula over known names (no
    cycles); the 5 s window aggregation fits the unit and kind."""
    errors = []
    pool = all_variables if all_variables is not None else variables
    var_names = {v["name"] for v in pool}
    known = set(params) | var_names | set(meter_names)
    deps: dict[str, set[str]] = {}
    for v in variables:
        name, agg = v["name"], v.get("agg")
        if v["kind"] == STATUS_KIND and v["unit"] != BOOL_UNIT:
            errors.append(f"{where}: {name} has kind status, which is only for bool state bits")
        if agg == "any" and v["unit"] != BOOL_UNIT:
            errors.append(f"{where}: {name} agg 'any' is only for bool")
        if agg == "mean" and v["unit"] == BOOL_UNIT:
            errors.append(f"{where}: {name} is bool, it cannot be averaged over the window (use 'any' or 'last')")
        if agg == "formula" and v["kind"] != "estimated":
            errors.append(f"{where}: {name} agg 'formula' (computed from the window values) needs kind estimated")
        if v["kind"] == "estimated":
            if not v.get("formula"):
                errors.append(f"{where}: estimated variable {name} needs a formula")
                continue
            try:
                used = formula_names(v["formula"])
            except ValueError as e:
                errors.append(f"{where}: formula of {name}: {e}")
                continue
            unknown = sorted(used - known)
            if unknown:
                errors.append(f"{where}: formula of {name} names unknown {', '.join(unknown)}")
            deps[name] = used & var_names
    for name in sorted(deps):
        seen, todo = set(), list(deps[name])
        while todo:
            x = todo.pop()
            if x == name:
                errors.append(f"{where}: formula of {name} depends on itself")
                break
            if x not in seen:
                seen.add(x)
                todo += deps.get(x, ())
    return errors


def _check_meter_vars(where: str, variables: list[dict]) -> list[str]:
    """Settlement compares the two pipe meters: their variables are real, required sensors."""
    return [f"{where}: {v['name']} must be a measured, non-optional sensor (settlement depends on it)"
            for v in variables if v["name"] in METER_VARS and (v["kind"] != "measured" or v.get("optional"))]


def _check_sensors(machines: dict[str, tuple[dict, dict]], raw: dict[str, dict],
                   meter_names: set[str] = frozenset()) -> list[str]:
    """variable_overrides and shared_sensor of every instance (needs all machines resolved)."""
    errors = []
    for mid, (s, r) in machines.items():
        if r.get("unresolved"):
            continue
        m = raw[mid]
        names = {v["name"]: v for v in r["variables"]}
        overrides, shared = m.get("variable_overrides", {}), m.get("shared_sensor", {})
        for var in sorted(set(overrides) | set(shared)):
            if var not in names:
                what = "variable_overrides" if var in overrides else "shared_sensor"
                errors.append(f"{mid}.{what}.{var}: not a variable of type {r['type']}")
        if overrides:
            known = {k: v for k, v in names.items() if k in overrides}
            errors += _check_kinds(mid, list(known.values()), r["param_specs"], meter_names,
                                   all_variables=r["variables"])
            if r["type"] == METER_TYPE:
                errors += _check_meter_vars(mid, list(known.values()))
        if shared and r["type"] == METER_TYPE:
            errors.append(f"{mid}: a pipe meter cannot use a shared sensor (settlement compares the two ends "
                          "of a pipe: each needs its own physical sensor)")
            continue
        for var, ref in sorted(shared.items()):
            if var not in names:
                continue
            where = f"{mid}.shared_sensor.{var}"
            if var in overrides:
                errors.append(f"{where}: a shared variable cannot also be overridden")
            src_id, src_var = ref.split(".", 1)
            if src_id == mid:
                errors.append(f"{where}: points at its own machine")
                continue
            if src_id not in machines or machines[src_id][1].get("unresolved"):
                errors.append(f"{where}: unknown machine {src_id!r}")
                continue
            src_site, src = machines[src_id]
            if src_site["id"] != s["id"] or src["device"] != r["device"]:
                errors.append(f"{where}: {src_id} must be on the same site and board ({s['id']}, {r['device']}): "
                              "one physical sensor is read once, by one STM32")
                continue
            sv = {v["name"]: v for v in src["variables"]}.get(src_var)
            if sv is None:
                errors.append(f"{where}: {src_id} has no variable {src_var!r}")
            elif sv["unit"] != names[var]["unit"]:
                errors.append(f"{where}: unit {names[var]['unit']} but {ref} is {sv['unit']}")
            elif sv.get("shared") or sv["kind"] != "measured" or sv.get("optional"):
                errors.append(f"{where}: {ref} must be a real sensor (measured, non-optional, not itself shared)")
    return errors


def _check_params(mid: str, m: dict, r: dict) -> list[str]:
    """Units, presence, limits and order rules of an instance's parameters."""
    errors = []
    specs, given = r["params"], m.get("params", {})
    for name in sorted(given):
        if name not in specs:
            errors.append(f"{mid}.params.{name}: unknown parameter for type {m['type']}")
            continue
        spec, p = specs[name], given[name]
        if p["unit"] != spec["unit"]:
            errors.append(f"{mid}.params.{name}: unit {p['unit']!r} but type {m['type']} declares {spec['unit']!r}")
            continue
        v = p["value"]
        if "exclusive_min" in spec and not v > spec["exclusive_min"]:
            errors.append(f"{mid}.params.{name}: {v} {spec['unit']} must be > {spec['exclusive_min']}")
        if "min" in spec and v < spec["min"]:
            errors.append(f"{mid}.params.{name}: {v} {spec['unit']} below the minimum {spec['min']}")
        if "max" in spec and v > spec["max"]:
            errors.append(f"{mid}.params.{name}: {v} {spec['unit']} above the maximum {spec['max']}")
    for name in sorted(specs):
        if specs[name].get("required", True) and name not in given:
            errors.append(f"{mid}.params.{name}: missing (required by type {m['type']}, unit {specs[name]['unit']})")
    ok = {k: given[k]["value"] for k in given if k in specs and given[k]["unit"] == specs[k]["unit"]}
    for a, op, b in r["rules"]:
        if a in ok and b in ok and not _OPS[op](ok[a], ok[b]):
            errors.append(f"{mid}: {a} ({ok[a]}) must be {op} {b} ({ok[b]})")
    return errors


def _check_machines(dep, carriers, known_kids) -> tuple[list[str], dict[str, tuple[dict, dict]]]:
    """Returns errors and machine id -> (site, resolved machine). A machine whose
    template cannot be resolved has no ports (no follow-up link/port errors)."""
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
        if "drift_cusum" in s and s["source"] != "simulated":
            errors.append(f"{s['id']}: drift_cusum only makes sense on a simulated (twin) site")
        for unit, c in (s.get("drift_cusum") or {}).items():
            thr = (s.get("divergence_thresholds") or {}).get(unit)
            if thr is None:
                errors.append(f"{s['id']}: drift_cusum[{unit!r}] without a divergence threshold for that unit "
                              "(the unit is not compared)")
            elif c["margin"] >= thr:
                errors.append(f"{s['id']}: drift_cusum[{unit!r}] margin {c['margin']} must be below the divergence "
                              f"threshold {thr} (a drift is a residual smaller than a divergence)")
        n_amb = sum(1 for m in s["machines"] if m["type"] == AMBIENT_TYPE)
        if n_amb != 1:
            errors.append(f"{s['id']}: needs exactly one {AMBIENT_TYPE} machine (T_amb per site), has {n_amb}")
        for m in s["machines"]:
            mid = m["id"]
            if mid in machines:
                errors.append(f"duplicate machine id {mid!r} (ids are unique across all sites)")
            if mid in RESERVED_IDS:
                errors.append(f"machine id {mid!r} is reserved (gateway subject)")
            kid_sites.setdefault(m["device"], set()).add(s["id"])
            try:
                t = resolve_type(dep, m["type"], m.get("variant"))
            except TemplateError as e:
                errors.append(f"{mid}: {e}")
                machines[mid] = (s, {"id": mid, "type": m["type"], "variant": m.get("variant"),
                                     "inputs": [], "outputs": [], "variables": [], "unresolved": True,
                                     "twin_of": m.get("twin_of")})
                continue
            errors += _check_params(mid, m, t)
            machines[mid] = (s, resolve_machine(dep, m))
    errors += _check_sensors(machines, {m["id"]: m for _, m in iter_machines(dep)}, _meter_names(dep))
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
            other = machines[target][1]
            mine = (m["type"], m.get("variant"))
            theirs = (other["type"], other.get("variant"))
            if mine != theirs:
                def fmt(tv):
                    return tv[0] + (f"/{tv[1]}" if tv[1] else "")
                errors.append(f"{mid}: twin_of {target} must have the same type ({fmt(theirs)}), not {fmt(mine)}")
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
            if machines[src][1].get("unresolved") or machines[dst][1].get("unresolved"):
                continue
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
            pm = machines.get(p["machine"])
            if pm and not pm[1].get("unresolved") and not _ports_of(pm[1], p["carrier"], p["direction"]):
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


def _check_formula_meters(dep, machines) -> list[str]:
    """A formula using meter.<x> runs on the machine's ESP32 from the pipe meter on its
    own site port: exactly one such port, and the meter on the same board."""
    errors = []
    for mid, (s, r) in machines.items():
        if r.get("unresolved"):
            continue
        users = []
        for v in r["variables"]:
            try:
                if v["kind"] == "estimated" and any(n.startswith(METER_NS + ".") for n in formula_names(v["formula"])):
                    users.append(v["name"])
            except (KeyError, ValueError):
                continue  # reported by _check_kinds
        if not users:
            continue
        own = [p for p in s["ports"] if p["machine"] == mid]
        if len(own) != 1:
            errors.append(f"{mid}: {', '.join(users)} use {METER_NS}.<x> (the pipe meter on the machine's site "
                          f"port), but {mid} is on {len(own)} ports of {s['id']}")
            continue
        meter = own[0]["meter"]
        if meter in machines and machines[meter][1].get("device") != r["device"]:
            errors.append(f"{mid}: {meter} must be on the same board ({r['device']}): its ESP32 computes "
                          f"{', '.join(users)} from the meter's window values")
    return errors


def _check_control(dep) -> list[str]:
    c = dep["control"]
    errors = []
    if c["setpoint_keepalive_s"] >= c["setpoint_timeout_s"]:
        errors.append(f"control: setpoint_keepalive_s ({c['setpoint_keepalive_s']}) must be below "
                      f"setpoint_timeout_s ({c['setpoint_timeout_s']}), or every node falls back to local")
    if c["decision_period_s"] < c["setpoint_keepalive_s"]:
        errors.append("control: decision_period_s must not be shorter than setpoint_keepalive_s")
    if c["setpoint_request_stale_s"] < c["decision_period_s"]:
        errors.append(f"control: setpoint_request_stale_s ({c['setpoint_request_stale_s']}) must not be shorter than "
                      f"decision_period_s ({c['decision_period_s']}), or the plan goes stale between two decisions")
    if c["setpoint_request_stale_s"] <= c["setpoint_timeout_s"]:
        errors.append("control: setpoint_request_stale_s must be longer than setpoint_timeout_s")
    for _, m in iter_machines(dep):
        clamp = m.get("params", {}).get(CLAMP_PARAM, {}).get("value")
        if isinstance(clamp, (int, float)) and not c["T_max_mpc"] < clamp:
            errors.append(f"control: T_max_mpc ({c['T_max_mpc']} degC) must be below {m['id']}.{CLAMP_PARAM} "
                          f"({clamp} degC): the MPC bound sits under the STM32 clamp, itself under the KSD301 cutoff")
        trip = c.get(SAFE_TRIP_PARAM)
        if isinstance(clamp, (int, float)) and isinstance(trip, (int, float)) and not trip < clamp:
            errors.append(f"control: {SAFE_TRIP_PARAM} ({trip} degC) must be below {m['id']}.{CLAMP_PARAM} "
                          f"({clamp} degC): the safety trip comes before the heater clamp")
    trip = c.get(SAFE_TRIP_PARAM)
    if isinstance(trip, (int, float)) and not c["T_max_mpc"] <= trip:
        errors.append(f"control: {SAFE_TRIP_PARAM} ({trip} degC) must not be below T_max_mpc ({c['T_max_mpc']} degC): "
                      f"a plan inside the MPC bound must never trip the node")
    return errors


def validate_site(site: Any, known_kids: Iterable[str] | None = None) -> list[str]:
    """Return human-readable errors; an empty list means valid."""
    v = jsonschema.Draft202012Validator(_schema())
    errors = [f"schema: {'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}"
              for e in sorted(v.iter_errors(site), key=lambda e: list(map(str, e.absolute_path)))]
    if errors:
        return errors
    carriers = set(site["carriers"])
    errors += _check_types(site, carriers)
    errs, machines = _check_machines(site, carriers, known_kids)
    errors += errs
    errors += _check_links(site, carriers, machines)
    errs, ports = _check_ports(site, carriers, machines)
    errors += errs
    errors += _check_pipes(site, carriers, machines, ports)
    errors += _check_formula_meters(site, machines)
    errors += _check_control(site)
    return errors
