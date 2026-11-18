"""Industrial-scale plant: the rig's contract with its CAPACITIES scaled (configs/factory/sizing.yaml,
labelled assumptions), validated by the stack's own contract checker, then run by the same stack code
(PlantSim, the edge_ai MPC, argogw.twin). Nothing here adds an equation: it changes parameters."""

from __future__ import annotations

import copy
import json
import logging
from dataclasses import replace
from pathlib import Path
from typing import Any

import yaml
from argosec.siteconfig import CONTRACT_DIR, load_site, validate_site

log = logging.getLogger("twin3d")
PKG = Path(__file__).resolve().parents[1]
SIZING = PKG / "configs" / "factory" / "sizing.yaml"
OUT = PKG / "build" / "site.factory.json"


def build(sizing_path: Path = SIZING) -> tuple[Path, dict[str, Any]]:
    sizing = yaml.safe_load(Path(sizing_path).read_text(encoding="utf-8"))
    dep = json.loads((CONTRACT_DIR / "site.example.json").read_text(encoding="utf-8"))
    dep = copy.deepcopy(dep)
    dep["deployment"] = f"{dep.get('deployment', 'argonauts')}-factory-sizing"
    dep["description"] = sizing["label_en"] + ". " + sizing["plant_en"]
    found = set()
    for site in dep["sites"]:
        for m in site["machines"]:
            for name, value in sizing["params"].get(m["id"], {}).items():
                if name not in m.get("params", {}):
                    raise ValueError(f"[FACTORY] {m['id']} has no contract parameter {name!r}")
                m["params"][name]["value"] = value
                if "source" in m["params"][name]:      # the schema's vocabulary: a sizing choice is "design"
                    m["params"][name]["source"] = "design"
                found.add(m["id"])
        if site.get("source") == "simulated":
            tt = sizing["twin_thresholds"]
            site["divergence_thresholds"].update(tt["divergence"])
            for unit, mt in tt["drift_cusum"].items():
                site["drift_cusum"][unit] = dict(mt)
    missing = set(sizing["params"]) - found
    if missing:
        raise ValueError(f"[FACTORY] sizing names machines the contract does not have: {sorted(missing)}")
    errors = validate_site(dep)
    if errors:
        raise ValueError("[FACTORY] the scaled contract fails the stack's validator: " + "; ".join(errors))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(dep, indent=2, ensure_ascii=False), encoding="utf-8")
    load_site(OUT)                                  # the stack's own loader accepts it
    log.info("[FACTORY] scaled contract %s (%d machines overridden), validated", OUT.name, len(found))
    return OUT, sizing


def apply_rig(plant: Any, sizing: dict[str, Any], plan: dict[str, float], twin_pump: float) -> None:
    """The two rig_model.RigParams fields the contract does not carry, on the real rig and on the
    twin (keeping the twin's own model error), then the warm start again at the new size."""
    rig = sizing["rig"]
    ratio = plant.twin.p.UA_drive / plant.rig.p.UA_drive               # the twin's deliberate model error
    plant.rig.p = replace(plant.rig.p, UA_leg=rig["UA_leg"], UA_drive=rig["UA_drive"])
    plant.twin.p = replace(plant.twin.p, UA_leg=rig["UA_leg"], UA_drive=rig["UA_drive"] * ratio)
    duty = {"heater": plan["heater_1"], "pump_1": plan["pump_1"], "chiller": plan["chiller_1"], "pump_2": plan["pump_2"]}
    plant.rig.settle(plant.t, duty, hours=24.0, dt=10.0)
    plant.twin.settle(plant.t, {**duty, "pump_1": twin_pump, "pump_2": twin_pump}, hours=24.0, dt=10.0)
