"""Genere les AAS (Types + Instances) a partir de site.json avec basyx-python-sdk.

Un AAS Type par type de machine (modele generique, kind=TEMPLATE) ;
un AAS Instance par machine (kind=INSTANCE), lie au Type par derivedFrom.

Sous-modeles d'une Instance :
  Nameplate, TechnicalData, EnergyModel, Topology, Provenance
Les semantic IDs sont PROVISOIRES (urn:argonauts:...) : a remplacer par des
identifiants ECLASS / IEC 61360 une fois valides (fonction sem() ci-dessous).
"""
from __future__ import annotations

import json

from basyx.aas import model
from basyx.aas.adapter.json import write_aas_json_file

from .validator import PARAM_SPEC

# --- semantic IDs provisoires (a valider avec ECLASS / IEC 61360) ---------------
SEM_PREFIX = "urn:argonauts:semantic:"


def sem(name: str) -> model.ExternalReference:
    return model.ExternalReference((model.Key(model.KeyTypes.GLOBAL_REFERENCE, SEM_PREFIX + name),))


def aas_id(kind: str, name: str) -> str:
    return f"urn:argonauts:aas:{kind}:{name}"


def sm_id(owner: str, name: str) -> str:
    return f"urn:argonauts:sm:{owner}:{name}"


def _prop(id_short, value_type, value, semantic=None, unit=None):
    p = model.Property(
        id_short=id_short,
        value_type=value_type,
        value=value,
        semantic_id=sem(semantic or id_short),
    )
    if unit is not None:
        p.qualifier.add(model.Qualifier(type_="unit", value_type=str, value=unit))
    return p


def _params_props(params: dict, with_values: bool) -> list:
    props = []
    for name, p in params.items():
        unit = p.get("unit") if isinstance(p, dict) else PARAM_SPEC.get(name, ("-",))[0]
        value = p.get("value") if (with_values and isinstance(p, dict)) else None
        vt = int if name == "layers" else float
        if value is not None:
            value = vt(value)
        props.append(_prop(name, vt, value, semantic=name, unit=unit))
    return props


def _technical_data(owner: str, params: dict, template: bool) -> model.Submodel:
    return model.Submodel(
        id_=sm_id(owner, "TechnicalData"),
        id_short="TechnicalData",
        submodel_element=_params_props(params, with_values=not template),
        semantic_id=sem("TechnicalData"),
        kind=model.ModellingKind.TEMPLATE if template else model.ModellingKind.INSTANCE,
    )


def _nameplate(machine: dict, site: dict) -> model.Submodel:
    return model.Submodel(
        id_=sm_id(machine["id"], "Nameplate"),
        id_short="Nameplate",
        submodel_element=[
            _prop("MachineId", str, machine["id"]),
            _prop("MachineType", str, machine["type"]),
            _prop("SiteId", str, site["id"]),
            _prop("Simulated", bool, bool(site.get("simulated", False))),
            _prop("CarrierIn", str, machine.get("carrier_in") or "none"),
            _prop("CarrierOut", str, machine.get("carrier_out") or "none"),
        ],
        semantic_id=sem("Nameplate"),
    )


def _energy_model(machine: dict) -> model.Submodel:
    theta = model.SubmodelElementCollection(id_short="theta", semantic_id=sem("theta"))
    for name in ("UA_W_per_K", "COP", "eta"):
        p = machine.get("params", {}).get(name)
        if p is not None:
            theta.value.add(_prop(name, float, float(p["value"]), unit=p["unit"]))
    return model.Submodel(
        id_=sm_id(machine["id"], "EnergyModel"),
        id_short="EnergyModel",
        submodel_element=[
            _prop("ModelVersion", str, "0.1-nominal"),
            _prop("Identified", bool, False),  # passe a True apres identification sur donnees rig (T1)
            theta,
        ],
        semantic_id=sem("EnergyModel"),
    )


def _topology(machine: dict, links: list) -> model.Submodel:
    coll = model.SubmodelElementCollection(id_short="Pipes", semantic_id=sem("Pipes"))
    for l in links:
        if l["from"] != machine["id"]:
            continue
        c = model.SubmodelElementCollection(id_short=l["id"], semantic_id=sem("Link"))
        c.value.add(_prop("Target", str, l["to"]))
        c.value.add(_prop("Carrier", str, l["carrier"]))
        c.value.add(_prop("Kind", str, l["kind"]))
        c.value.add(_prop("Virtual", bool, bool(l.get("virtual", False))))
        if "loss_tolerance_pct" in l:
            c.value.add(_prop("LossTolerancePct", float, float(l["loss_tolerance_pct"]), unit="%"))
        coll.value.add(c)
    return model.Submodel(
        id_=sm_id(machine["id"], "Topology"), id_short="Topology",
        submodel_element=[coll], semantic_id=sem("Topology"))


def _provenance(machine: dict, prov: dict) -> model.Submodel:
    return model.Submodel(
        id_=sm_id(machine["id"], "Provenance"), id_short="Provenance",
        submodel_element=[
            _prop("HederaTopic", str, str(prov.get("hedera_topic") or "")),
            _prop("LatestRoot", str, str(prov.get("latest_root") or "")),
            _prop("CalibrationCertificate", str, ""),
        ],
        semantic_id=sem("Provenance"))


def build(cfg: dict) -> model.DictObjectStore:
    store = model.DictObjectStore()
    sites = {s["id"]: s for s in cfg["sites"]}
    links = cfg.get("links", [])
    prov = cfg.get("provenance", {})

    # 1. Types (un par type de machine, parametres fusionnes sur toutes les instances du type)
    type_aas: dict[str, model.AssetAdministrationShell] = {}
    by_type: dict[str, dict] = {}
    for m in cfg["machines"]:
        by_type.setdefault(m["type"], {}).update(m.get("params", {}))
    for t, params in by_type.items():
        td = _technical_data("type_" + t, params, template=True)
        store.add(td)
        aas = model.AssetAdministrationShell(
            id_=aas_id("type", t), id_short="Type_" + t,
            asset_information=model.AssetInformation(
                asset_kind=model.AssetKind.TYPE, global_asset_id=f"urn:argonauts:asset:type:{t}"),
            submodel={model.ModelReference.from_referable(td)})
        store.add(aas)
        type_aas[t] = aas

    # 2. Instances
    for m in cfg["machines"]:
        site = sites[m["site"]]
        sms = [
            _nameplate(m, site),
            _technical_data(m["id"], m.get("params", {}), template=False),
            _energy_model(m),
            _topology(m, links),
            _provenance(m, prov),
        ]
        for sm in sms:
            store.add(sm)
        aas = model.AssetAdministrationShell(
            id_=aas_id("instance", m["id"]), id_short=m["id"],
            asset_information=model.AssetInformation(
                asset_kind=model.AssetKind.INSTANCE, global_asset_id=f"urn:argonauts:asset:{m['id']}"),
            submodel={model.ModelReference.from_referable(sm) for sm in sms},
            derived_from=model.ModelReference.from_referable(type_aas[m["type"]]))
        store.add(aas)
    return store


def export_json(store: model.DictObjectStore, path: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        write_aas_json_file(f, store)


def summary(store: model.DictObjectStore) -> dict:
    shells = [o for o in store if isinstance(o, model.AssetAdministrationShell)]
    subs = [o for o in store if isinstance(o, model.Submodel)]
    return {
        "type_shells": sum(1 for s in shells if s.asset_information.asset_kind == model.AssetKind.TYPE),
        "instance_shells": sum(1 for s in shells if s.asset_information.asset_kind == model.AssetKind.INSTANCE),
        "submodels": len(subs),
    }
