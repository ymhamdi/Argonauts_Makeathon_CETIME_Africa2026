"""Lecture de contract/site.json v3 (le contrat de Mayssam, branche mayssam/multi-node).

v3 = machine_types (6 types : heater, tank, pump, chiller, pipe_meter, ambient) + sites
(chaque site porte ses machines, ses liens internes et ses ports) + pipes entre sites.
Chaque parametre est {value, unit, source} ou {value, unit, estimated_by: "rls"}.

Ce module ne fait que LIRE le contrat et le controler (controle leger, cote AAS) :
la reference reste le config check de la gateway (argosec.siteconfig, `config_check.py`).
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

UNITS = {"degC", "W", "L/min", "ratio", "bool", "m3", "W/K", "J/(kg*K)", "kg/L"}
CARRIERS = {"heat", "cold", "elec"}
# tolerance de settlement = expected_loss_pct + marge (gateway : SETTLEMENT_MARGIN_PCT, 5 par defaut)
DEFAULT_MARGIN_PCT = 5.0

# Hedera (docs/hedera.md) : public, rien de secret
HEDERA_NETWORK = "testnet"
HEDERA_TOPIC = "0.0.11444106"
HASHSCAN_TOPIC = "https://hashscan.io/testnet/topic/" + HEDERA_TOPIC


def load(path: str | Path) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# --- hash du contrat : meme calcul que la gateway (argosec.canonical + siteconfig.site_hash) ---------

def _norm(obj: Any) -> Any:
    if isinstance(obj, bool) or obj is None or isinstance(obj, (int, str)):
        return obj
    if isinstance(obj, float):
        if not math.isfinite(obj):
            raise ValueError("NaN/Infinity")
        r = round(obj, 6)
        return 0.0 if r == 0 else r
    if isinstance(obj, dict):
        return {k: _norm(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_norm(v) for v in obj]
    raise TypeError(type(obj).__name__)


def contract_hash(dep: dict) -> str:
    """SHA-256 du JSON canonique : c'est le `verified.contract_hash` des messages de la gateway."""
    raw = json.dumps(_norm(dep), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# --- vues pratiques -----------------------------------------------------------------------------

@dataclass
class Machine:
    id: str
    type: str
    site: dict
    raw: dict
    variant: str | None = None

    @property
    def params(self) -> dict:
        return self.raw.get("params", {})

    @property
    def simulated(self) -> bool:
        return self.site.get("source") == "simulated"

    @property
    def device(self) -> str | None:
        return self.raw.get("device")

    @property
    def twin_of(self) -> str | None:
        return self.raw.get("twin_of")


def machines(dep: dict) -> Iterator[Machine]:
    for s in dep["sites"]:
        for m in s["machines"]:
            yield Machine(m["id"], m["type"], s, m, m.get("variant"))


def machine_index(dep: dict) -> dict[str, Machine]:
    return {m.id: m for m in machines(dep)}


def type_params(dep: dict, type_: str, variant: str | None = None) -> dict:
    """Specs des parametres d'un type (+ ceux de la variante). Sans variante : tous, chacun avec 'variant'."""
    t = dep["machine_types"][type_]
    out = {k: dict(v, variant=None) for k, v in t.get("params", {}).items()}
    for vname, v in t.get("variants", {}).items():
        if variant is None or vname == variant:
            out.update({k: dict(spec, variant=vname) for k, spec in v.get("params", {}).items()})
    return out


def type_variables(dep: dict, type_: str, variant: str | None = None) -> list[dict]:
    t = dep["machine_types"][type_]
    out = [dict(v, variant=None) for v in t.get("variables", [])]
    for vname, v in t.get("variants", {}).items():
        if variant is None or vname == variant:
            out += [dict(x, variant=vname) for x in v.get("variables", [])]
    return out


def type_side(dep: dict, type_: str, variant: str | None, key: str) -> list[dict]:
    """inputs / outputs d'un type (ceux de la variante si le type en a)."""
    t = dep["machine_types"][type_]
    if variant and variant in t.get("variants", {}):
        return t["variants"][variant].get(key, t.get(key, []))
    return t.get(key, [])


def machine_variables(dep: dict, m: Machine) -> list[dict]:
    """Variables d'une machine : celles de son type/variante, avec variable_overrides et shared_sensor."""
    over = m.raw.get("variable_overrides", {})
    shared = m.raw.get("shared_sensor", {})
    out = []
    for v in type_variables(dep, m.type, m.variant):
        v = dict(v)
        v.update({k: x for k, x in over.get(v["name"], {}).items()})
        if v["name"] in shared:
            v["shared_from"] = shared[v["name"]]
        out.append(v)
    return out


def internal_links(dep: dict) -> list[dict]:
    return [dict(l, site=s["id"]) for s in dep["sites"] for l in s.get("links", [])]


def resolve_port(dep: dict, ref: str) -> dict:
    """'site1.out' -> le port (machine + compteur) de ce site."""
    sid, pid = ref.split(".", 1)
    site = next(s for s in dep["sites"] if s["id"] == sid)
    port = next(p for p in site.get("ports", []) if p["id"] == pid)
    return dict(port, site=sid)


def pipes(dep: dict) -> list[dict]:
    """Tuyaux entre sites avec leurs extremites resolues et la tolerance de settlement."""
    out = []
    for p in dep.get("pipes", []):
        a, b = resolve_port(dep, p["from"]), resolve_port(dep, p["to"])
        exp = float(p.get("expected_loss_pct", 0.0))
        out.append(dict(
            p, from_port=a, to_port=b,
            virtual=p.get("kind") == "virtual",
            expected_loss_pct=exp,
            # meme regle que la gateway : tolerance = expected + marge sauf si le tuyau fixe tolerance_pct
            loss_tolerance_pct=float(p.get("tolerance_pct", exp + DEFAULT_MARGIN_PCT)),
        ))
    return out


# --- controle leger (le config check de la gateway reste la reference) ----------------------------

@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def text(self) -> str:
        lines = ["ACCEPTE" if self.ok else "REJETE"]
        lines += [f"  ERREUR  : {e}" for e in self.errors]
        lines += [f"  ATTENTION: {w}" for w in self.warnings]
        return "\n".join(lines)


_OPS = {"<": lambda a, b: a < b, "<=": lambda a, b: a <= b, ">": lambda a, b: a > b, ">=": lambda a, b: a >= b}


def validate(dep: dict) -> Report:
    r = Report()
    if dep.get("version") != 3:
        r.errors.append(f"version {dep.get('version')!r} : ce module lit le contrat v3")
        return r
    types = dep.get("machine_types", {})
    idx: dict[str, Machine] = {}
    for m in machines(dep):
        if m.id in idx:
            r.errors.append(f"machine '{m.id}' declaree deux fois")
        idx[m.id] = m
        if m.type not in types:
            r.errors.append(f"machine '{m.id}' : type inconnu '{m.type}'")
            continue
        if types[m.type].get("variants") and m.variant not in types[m.type]["variants"]:
            r.errors.append(f"machine '{m.id}' : variante '{m.variant}' inconnue pour '{m.type}'")
            continue
        spec = type_params(dep, m.type, m.variant)
        for name, s in spec.items():
            if s.get("required") and name not in m.params:
                r.errors.append(f"machine '{m.id}' : parametre requis '{name}' absent")
        for name, p in m.params.items():
            if name not in spec:
                r.errors.append(f"machine '{m.id}' : parametre '{name}' inconnu pour le type '{m.type}'")
                continue
            if not isinstance(p, dict) or "value" not in p or "unit" not in p:
                r.errors.append(f"machine '{m.id}' : '{name}' doit etre {{value, unit, source|estimated_by}}")
                continue
            if p["unit"] != spec[name]["unit"]:
                r.errors.append(f"machine '{m.id}' : '{name}' en '{p['unit']}', attendu '{spec[name]['unit']}'")
            if ("source" in p) == ("estimated_by" in p):
                r.errors.append(f"machine '{m.id}' : '{name}' doit avoir soit 'source' soit 'estimated_by'")
            v = p["value"]
            if not isinstance(v, (int, float)) or isinstance(v, bool):
                r.errors.append(f"machine '{m.id}' : '{name}' doit etre numerique")
                continue
            lo, hi = spec[name].get("min"), spec[name].get("max")
            xlo = spec[name].get("exclusive_min")
            if (lo is not None and v < lo) or (hi is not None and v > hi) or (xlo is not None and v <= xlo):
                r.errors.append(f"machine '{m.id}' : '{name}'={v} hors plage")
        t = types[m.type]
        rules = list(t.get("rules", [])) + list(t.get("variants", {}).get(m.variant or "", {}).get("rules", []))
        for a, op, b in rules:
            va, vb = m.params.get(a, {}).get("value"), m.params.get(b, {}).get("value")
            if va is not None and vb is not None and not _OPS[op](va, vb):
                r.errors.append(f"machine '{m.id}' : regle {a} {op} {b} violee ({va} {op} {vb})")
    for m in idx.values():
        if m.twin_of and (m.twin_of not in idx or idx[m.twin_of].type != m.type):
            r.errors.append(f"machine '{m.id}' : twin_of '{m.twin_of}' absent ou d'un autre type")
    for l in internal_links(dep):
        missing = [l[e] for e in ("from", "to") if l[e] not in idx]
        if missing:
            r.errors.append(f"lien {l['from']} -> {l['to']} : machine inconnue {missing}")
            continue
        _type_check(dep, f"lien {l['from']} -> {l['to']}", idx[l["from"]], idx[l["to"]], l.get("carrier"), r)
    sites = {s["id"]: s for s in dep["sites"]}
    for p in dep.get("pipes", []):
        try:
            a, b = resolve_port(dep, p["from"]), resolve_port(dep, p["to"])
        except (StopIteration, ValueError):
            r.errors.append(f"tuyau '{p.get('id')}' : port introuvable ({p.get('from')} -> {p.get('to')})")
            continue
        if p.get("carrier") not in CARRIERS or not (a["carrier"] == b["carrier"] == p["carrier"]):
            r.errors.append(f"tuyau '{p['id']}' : porteurs incompatibles")
        elif a["machine"] in idx and b["machine"] in idx:
            _type_check(dep, f"tuyau '{p['id']}'", idx[a["machine"]], idx[b["machine"]], p["carrier"], r)
        touches_sim = any(sites[x["site"]].get("source") == "simulated" for x in (a, b))
        if touches_sim and p.get("kind") != "virtual":
            r.errors.append(f"tuyau '{p['id']}' : touche un site simule, il doit etre 'virtual' (settlement_sim)")
    return r


def _type_check(dep: dict, label: str, a: Machine, b: Machine, carrier: str | None, r: Report) -> None:
    """Link type check (demo 5) : chaleur T_out(A) >= T_in_min(B) ; froid T_out(A) <= T_in_max(B)."""
    out = next((o for o in type_side(dep, a.type, a.variant, "outputs") if o["carrier"] == carrier), None)
    inp = next((i for i in type_side(dep, b.type, b.variant, "inputs") if i["carrier"] == carrier), None)
    if out is None or inp is None:
        r.errors.append(f"{label} : {a.id} ne sort pas '{carrier}' ou {b.id} ne l'accepte pas")
        return
    t_out = a.params.get(out.get("T_out", ""), {}).get("value")
    if carrier == "heat" and "T_in_min" in inp:
        t_min = b.params.get(inp["T_in_min"], {}).get("value")
        if t_out is not None and t_min is not None and t_out < t_min:
            r.errors.append(f"{label} : {a.id} fournit {t_out} degC mais {b.id} exige au moins {t_min} degC "
                            f"({inp['T_in_min']})")
    if carrier == "cold" and "T_in_max" in inp:
        t_max = b.params.get(inp["T_in_max"], {}).get("value")
        if t_out is not None and t_max is not None and t_out > t_max:
            r.errors.append(f"{label} : {a.id} fournit du froid a {t_out} degC mais {b.id} accepte au plus "
                            f"{t_max} degC ({inp['T_in_max']})")
