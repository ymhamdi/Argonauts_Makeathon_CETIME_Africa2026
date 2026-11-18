"""Contract -> 3D entities. Every machine, variable, unit and kind comes from contract/site.example.json
through the stack's own loader (argosec.siteconfig); the rig roles through edge_ai.rig.RigSpec. No
machine id is written in twin3d except where this module resolves it from the contract."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from argosec.siteconfig import CONTRACT_DIR, load_site, machine_index, site_index
from edge_ai.rig import RigSpec

log = logging.getLogger("twin3d")

# how a machine type is drawn (the 3D channel its variables drive)
VISUAL = {"heater": "coil_glow", "tank": "layers", "pump": "impeller", "pipe_meter": "meter",
          "ambient": "room_label", "chiller": "peltier", "teg": "teg_label"}

# the dashboard's display rule (dashboard/web/app.js: "émulé (loi COP)"): the Peltier is not an
# absorption chiller, its Q_cold is the COP law applied to Q_drive
EMULATED_VARS = {"Q_cold"}

LABEL_FR = {"measured": "mesuré", "estimated": "estimé", "emulated": "émulé (loi COP)", "simulated": "SIMULÉ",
            "model": "modèle du banc (simulé)", "waiting": "en attente de données"}


@dataclass(frozen=True)
class Var:
    name: str
    unit: str
    kind: str          # contract kind: measured | estimated
    optional: bool


@dataclass(frozen=True)
class Entity:
    machine: str
    site: str
    type: str
    device: str
    source: str        # measured | simulated (the site's)
    twin_of: str | None
    visual: str
    variables: dict[str, Var] = field(default_factory=dict)


@dataclass
class ContractMap:
    dep: dict[str, Any]
    index: dict[str, Any]
    sites: dict[str, Any]
    spec: RigSpec
    entities: dict[str, Entity]

    def label(self, machine: str, var: str) -> str:
        """measured / estimated / emulated / simulated, as the dashboard shows it."""
        e = self.entities[machine]
        if e.source == "simulated":
            return "simulated"
        if var in EMULATED_VARS:
            return "emulated"
        return e.variables[var].kind

    def unit(self, machine: str, var: str) -> str:
        return self.entities[machine].variables[var].unit

    def param(self, machine: str, name: str) -> float:
        return float(self.index[machine]["params"][name])

    def twins(self) -> dict[str, str]:
        """twin machine -> the real machine it mirrors."""
        return {m: e.twin_of for m, e in self.entities.items() if e.twin_of}

    def table(self) -> str:
        rows = [f"{'machine':<18}{'site':<7}{'type':<11}{'device':<10}{'source':<10}visual / variables"]
        for e in self.entities.values():
            rows.append(f"{e.machine:<18}{e.site:<7}{e.type:<11}{e.device:<10}{e.source:<10}{e.visual}: "
                        + ", ".join(f"{v.name}[{v.unit},{self.label(e.machine, v.name)}]" for v in e.variables.values()))
        return "\n".join(rows)


def load(site_json: Path | None = None) -> ContractMap:
    path = Path(site_json) if site_json else CONTRACT_DIR / "site.example.json"
    dep = load_site(path)
    idx, sites = machine_index(dep), site_index(dep)
    ents = {}
    for m, i in idx.items():
        if i["type"] not in VISUAL:
            raise ValueError(f"[CONTRACT] machine {m}: type {i['type']!r} has no 3D visual in twin3d.contract_map")
        ents[m] = Entity(m, i["site"], i["type"], i["device"], i["source"], i["twin_of"], VISUAL[i["type"]],
                         {v: Var(v, s["unit"], s.get("kind", "measured"), bool(s.get("optional")))
                          for v, s in i["var_specs"].items()})
    cm = ContractMap(dep, idx, sites, RigSpec.from_contract(path), ents)
    log.info("[CONTRACT] %s: %d machines, %d variables\n%s", path.name, len(ents),
             sum(len(e.variables) for e in ents.values()), cm.table())
    return cm
