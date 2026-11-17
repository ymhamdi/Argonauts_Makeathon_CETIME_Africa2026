"""The deployment contract (contract/site.example.json, v4) as the AAS / OPC UA side reads it.

Validation, hash and variable resolution are the stack's own (``argosec.siteconfig``: the
config check the gateway runs), so the AAS can never accept a contract the gateway
refuses, and ``contract_hash`` is the gateway's ``verified.contract_hash``. This module
only adds the read-only views the AAS builder and the OPC UA server need.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

from argosec.siteconfig import (CONTRACT_DIR, DEFAULT_MARGIN_PCT, load_site, resolve_machine,
                                site_hash, validate_site)

DEFAULT_SITE = CONTRACT_DIR / "site.example.json"
INVALID_SITE = CONTRACT_DIR / "site.invalid.example.json"     # demo 5: chiller needs 75 degC, pipe_12 gives 55

# Hedera (docs/hedera.md): public, nothing secret
HEDERA_NETWORK = "testnet"
HEDERA_TOPIC = "0.0.11444106"
HASHSCAN_TOPIC = "https://hashscan.io/testnet/topic/" + HEDERA_TOPIC


def load(path: str | Path | None = None) -> dict:
    return load_site(path or DEFAULT_SITE)


def contract_hash(dep: dict) -> str:
    """SHA-256 of the canonical JSON: the gateway's ``verified.contract_hash``."""
    return site_hash(dep)


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def text(self) -> str:
        return "\n".join(["ACCEPTED" if self.ok else "REJECTED"] + [f"  ERROR: {e}" for e in self.errors])


def validate(dep: Any) -> Report:
    """The gateway's config check (schema + every semantic rule of contract/README.md)."""
    return Report(validate_site(dep))


# ----------------------------------------------------------------------------- views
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


def type_params(dep: dict, type_: str) -> dict:
    """Parameter specs of a type and all its variants, each tagged with its variant (None = base)."""
    t = dep["machine_types"][type_]
    out = {k: dict(v, variant=None) for k, v in t.get("params", {}).items()}
    for vname in sorted(t.get("variants", {})):
        out.update({k: dict(s, variant=vname) for k, s in t["variants"][vname].get("params", {}).items()
                    if k not in out})
    return out


def type_variables(dep: dict, type_: str) -> list[dict]:
    """Variables of a type (variant None) then of each of its variants, tagged with it."""
    t = dep["machine_types"][type_]
    out = [dict(v, variant=None) for v in t.get("variables", [])]
    for vname in sorted(t.get("variants", {})):
        out += [dict(v, variant=vname) for v in t["variants"][vname].get("variables", [])]
    return out


def machine_variables(dep: dict, m: Machine) -> list[dict]:
    """A machine's variables as the gateway sees them (siteconfig.resolve_machine: type +
    variant + variable_overrides + shared_sensor), with ``shared_from`` = the variable that
    really signs it (v4: chiller_1.T_drive = meter_in_2.T_supply)."""
    out = []
    for v in resolve_machine(dep, m.raw)["variables"]:
        v = dict(v)
        if "shared" in v:
            v["shared_from"] = v.pop("shared")
        out.append(v)
    return out


def internal_links(dep: dict) -> list[dict]:
    return [dict(link, site=s["id"]) for s in dep["sites"] for link in s.get("links", [])]


def resolve_port(dep: dict, ref: str) -> dict:
    """'site1.out' -> that site's port (machine + meter)."""
    sid, pid = ref.split(".", 1)
    site = next(s for s in dep["sites"] if s["id"] == sid)
    port = next(p for p in site.get("ports", []) if p["id"] == pid)
    return dict(port, site=sid)


def pipes(dep: dict) -> list[dict]:
    """Pipes between sites with resolved ends and the settlement tolerance (gateway rule:
    expected_loss_pct + margin unless the pipe sets tolerance_pct)."""
    out = []
    for p in dep.get("pipes", []):
        a, b = resolve_port(dep, p["from"]), resolve_port(dep, p["to"])
        exp = float(p.get("expected_loss_pct", 0.0))
        out.append(dict(p, from_port=a, to_port=b, virtual=p.get("kind") == "virtual", expected_loss_pct=exp,
                        loss_tolerance_pct=float(p.get("tolerance_pct", exp + DEFAULT_MARGIN_PCT))))
    return out
