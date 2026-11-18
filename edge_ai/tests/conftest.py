"""The MPC is validated on the DESIGN rig of contract v4 (300 W heater, 60 W Peltier on PWM,
2 L hot tank, 1 L cold tank), not on the jury prototype the contract now describes (no
heating element, 17 W Peltier on a relay, 1 L thermos, 33 cl can: contract/site.example.json,
18 Nov). A planner that heats has nothing to plan on a rig without a heater, so these tests
run on a copy of the contract with the design values put back; everything else (names,
units, rules, control) is the current contract. Retuning the MPC for the prototype is open
work for edge_ai (docs/DEMO_RUNBOOK.md, "reste à faire")."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
DESIGN_V4 = {("chiller_1", "P_nominal"): 60, ("twin_chiller_1", "P_nominal"): 60,
             ("tank_hot_1", "volume_m3"): 0.002, ("twin_tank_hot_1", "volume_m3"): 0.002,
             ("tank_cold_1", "volume_m3"): 0.001, ("twin_tank_cold_1", "volume_m3"): 0.001}


def design_contract(dst: Path) -> Path:
    dep = json.loads((REPO / "contract" / "site.example.json").read_text(encoding="utf-8"))
    for site in dep["sites"]:
        for m in site["machines"]:
            for (mid, name), v in DESIGN_V4.items():
                if m["id"] == mid:
                    m["params"][name]["value"] = v
    dst.write_text(json.dumps(dep, indent=2), encoding="utf-8")
    return dst


@pytest.fixture(scope="session", autouse=True)
def design_rig_contract(tmp_path_factory):
    path = design_contract(tmp_path_factory.mktemp("contract") / "site.design-v4.json")
    old = os.environ.get("SITE_JSON")
    os.environ["SITE_JSON"] = str(path)
    for p in (REPO / "security", REPO / "security" / "tools"):
        if str(p) not in sys.path:
            sys.path.insert(0, str(p))
    import sim_nodes
    from argosec.siteconfig import load_site, machine_index
    saved = sim_nodes._INDEX
    sim_nodes._INDEX = machine_index(load_site(path))      # PlantSim(None) follows it too
    yield path
    sim_nodes._INDEX = saved
    if old is None:
        os.environ.pop("SITE_JSON", None)
    else:
        os.environ["SITE_JSON"] = old
