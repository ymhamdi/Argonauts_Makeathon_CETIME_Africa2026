"""AAS (IEC 63278, basyx-python-sdk) built from contract/site.example.json (v4). Author: Ons Sassi.

  * 1 AAS Type par machine_type du contrat (v4 : 7) : heater, tank, pump, chiller, pipe_meter, ambient, teg
      sous-modeles TechnicalData (template, parametres + unite) et OperationalData (template, variables)
  * 1 AAS Instance par machine (v4 : 17), derivedFrom son Type, avec :
      Nameplate       MachineId, MachineType, Variant, SiteId, Device, Source, Simulated, TwinOf, Emulates
      TechnicalData   un Property par parametre : valeur + qualifiers unit, source | estimated_by, to_measure, note
      EnergyModel     theta = parametres estimated_by (UA_loss, COP_nominal), Identified = true si estimated_by
      OperationalData une variable par Property (unite, kind, agg, formula, shared_from) ; valeur live = OPC UA
      Topology        liens internes (Feeds / FedBy) + tuyaux entre sites (pipe_12 reel, pipe_13 virtuel)
      Provenance      HederaTopic, ContractHash, LatestRoot (vide ici : rempli en live par proof.status)

Semantic IDs provisoires (urn:argonauts:semantic:<nom>) : a remplacer par ECLASS / IEC 61360.
"""
from __future__ import annotations

import io
import json

from basyx.aas import model
from basyx.aas.adapter.json import write_aas_json_file

from . import contract as c3

SEM_PREFIX = "urn:argonauts:semantic:"


def sem(name: str) -> model.ExternalReference:
    return model.ExternalReference((model.Key(model.KeyTypes.GLOBAL_REFERENCE, SEM_PREFIX + name),))


def aas_id(kind: str, name: str) -> str:
    return f"urn:argonauts:aas:{kind}:{name}"


def sm_id(owner: str, name: str) -> str:
    return f"urn:argonauts:sm:{owner}:{name}"


def _q(type_: str, value) -> model.Qualifier:
    return model.Qualifier(type_=type_, value_type=str, value=str(value))


def _prop(id_short, value_type, value, semantic=None, unit=None, quals: dict | None = None, desc: str | None = None):
    p = model.Property(id_short=id_short, value_type=value_type, value=value, semantic_id=sem(semantic or id_short))
    if unit is not None:
        p.qualifier.add(_q("unit", unit))
    for k, v in (quals or {}).items():
        if v is not None:
            p.qualifier.add(_q(k, v))
    if desc:
        p.description = model.MultiLanguageTextType({"en": desc[:1023]})
    return p


def _coll(id_short, items, semantic=None):
    c = model.SubmodelElementCollection(id_short=id_short, semantic_id=sem(semantic or id_short))
    for it in items:
        c.value.add(it)
    return c


def _sm(owner, name, elements, template=False):
    return model.Submodel(
        id_=sm_id(owner, name), id_short=name, submodel_element=elements, semantic_id=sem(name),
        kind=model.ModellingKind.TEMPLATE if template else model.ModellingKind.INSTANCE)


def _vtype(unit: str):
    return bool if unit == "bool" else float


# --- Types ------------------------------------------------------------------------------------------

def _type_shell(dep: dict, type_: str) -> tuple[model.AssetAdministrationShell, list[model.Submodel]]:
    t = dep["machine_types"][type_]
    owner = "type_" + type_
    td = _sm(owner, "TechnicalData", [
        _prop(n, float, None, unit=s["unit"], desc=s.get("description"),
              quals={"variant": s["variant"], "required": s.get("required")})
        for n, s in c3.type_params(dep, type_).items()], template=True)
    od = _sm(owner, "OperationalData", [
        _prop(v["name"], _vtype(v["unit"]), None, unit=v["unit"], desc=v.get("description"),
              quals={"kind": v["kind"], "agg": v.get("agg"), "variant": v["variant"],
                     "optional": v.get("optional"), "formula": v.get("formula")})
        for v in c3.type_variables(dep, type_)], template=True)
    aas = model.AssetAdministrationShell(
        id_=aas_id("type", type_), id_short="Type_" + type_,
        asset_information=model.AssetInformation(
            asset_kind=model.AssetKind.TYPE, global_asset_id=f"urn:argonauts:asset:type:{type_}"),
        submodel={model.ModelReference.from_referable(td), model.ModelReference.from_referable(od)},
        description=model.MultiLanguageTextType({"en": t.get("description", type_)[:1023]}))
    return aas, [td, od]


# --- Instances ----------------------------------------------------------------------------------------

def _nameplate(m: c3.Machine, dep: dict) -> model.Submodel:
    t = dep["machine_types"][m.type]
    return _sm(m.id, "Nameplate", [
        _prop("MachineId", str, m.id),
        _prop("MachineType", str, m.type),
        _prop("Variant", str, m.variant or ""),
        _prop("SiteId", str, m.site["id"]),
        _prop("SiteName", str, m.site.get("name", "")),
        _prop("Device", str, m.device or ""),
        _prop("Source", str, m.site.get("source", "")),
        _prop("Simulated", bool, m.simulated),
        _prop("TwinOf", str, m.twin_of or ""),
        _prop("Emulates", str, t.get("emulates", "")),
        _prop("Deployment", str, dep.get("deployment", "")),
    ])


def _param_quals(p: dict) -> dict:
    """Provenance of a parameter: source | estimated_by, and v4 to_measure (a placeholder still to
    be measured on the rig) + note."""
    return {"source": p.get("source"), "estimated_by": p.get("estimated_by"),
            "to_measure": p.get("to_measure"), "note": p.get("note")}


def _technical_data(m: c3.Machine) -> model.Submodel:
    return _sm(m.id, "TechnicalData", [
        _prop(n, float, float(p["value"]), unit=p["unit"], quals=_param_quals(p)) for n, p in m.params.items()])


def _energy_model(m: c3.Machine, model_version: str) -> model.Submodel:
    est = {n: p for n, p in m.params.items() if "estimated_by" in p}
    theta = _coll("theta", [
        _prop(n, float, float(p["value"]), unit=p["unit"], quals=_param_quals(p)) for n, p in est.items()])
    return _sm(m.id, "EnergyModel", [
        _prop("ModelVersion", str, model_version),
        # consigne de Mayssam : Identified = true des qu'un parametre porte estimated_by (rls)
        _prop("Identified", bool, bool(est)),
        _prop("Estimator", str, ",".join(sorted({p["estimated_by"] for p in est.values()}))),
        theta,
    ])


def _operational_data(m: c3.Machine, dep: dict) -> model.Submodel:
    els = []
    for v in c3.machine_variables(dep, m):
        els.append(_prop(
            v["name"], _vtype(v["unit"]), None, unit=v["unit"], desc=v.get("description"),
            quals={"kind": v["kind"], "agg": v.get("agg"), "optional": v.get("optional"),
                   "formula": v.get("formula"), "shared_from": v.get("shared_from"),
                   "opcua_path": f"Argonauts/{m.site['id']}/{m.id}/Telemetry/{v['name']}"}))
    return _sm(m.id, "OperationalData", els)


def _pipe_coll(p: dict) -> model.SubmodelElementCollection:
    a, b = p["from_port"], p["to_port"]
    return _coll(p["id"], [
        _prop("From", str, p["from"]), _prop("To", str, p["to"]),
        _prop("FromMachine", str, a["machine"]), _prop("ToMachine", str, b["machine"]),
        _prop("FromMeter", str, a["meter"]), _prop("ToMeter", str, b["meter"]),
        _prop("Carrier", str, p["carrier"]), _prop("Kind", str, p["kind"]),
        _prop("Virtual", bool, p["virtual"]),
        _prop("ExpectedLossPct", float, p["expected_loss_pct"], unit="%"),
        _prop("LossTolerancePct", float, p["loss_tolerance_pct"], unit="%",
              desc="settlement ok if -margin <= loss_pct <= this (expected_loss_pct + margin, gateway default margin 5 %)"),
        _prop("Settlement", str, "settlement_sim" if p["virtual"] else "settlement"),
    ], semantic="Pipe")


def _topology(m: c3.Machine, dep: dict, pipes: list[dict]) -> model.Submodel:
    links = c3.internal_links(dep)
    feeds = [_coll(f"to_{l['to']}", [_prop("Target", str, l["to"]), _prop("Carrier", str, l["carrier"])], "Link")
             for l in links if l["from"] == m.id]
    fed = [_coll(f"from_{l['from']}", [_prop("Source", str, l["from"]), _prop("Carrier", str, l["carrier"])], "Link")
           for l in links if l["to"] == m.id]
    mine = [p for p in pipes if m.id in (p["from_port"]["machine"], p["to_port"]["machine"],
                                         p["from_port"]["meter"], p["to_port"]["meter"])]
    return _sm(m.id, "Topology", [_coll("Feeds", feeds), _coll("FedBy", fed),
                                  _coll("Pipes", [_pipe_coll(p) for p in mine])])


def _provenance(m: c3.Machine, chash: str) -> model.Submodel:
    return _sm(m.id, "Provenance", [
        _prop("HederaNetwork", str, c3.HEDERA_NETWORK),
        _prop("HederaTopic", str, c3.HEDERA_TOPIC),
        _prop("HederaTopicUrl", str, c3.HASHSCAN_TOPIC),
        _prop("ContractHash", str, chash, desc="sha256 of canonical site.json = verified.contract_hash"),
        _prop("SignedBy", str, m.device or ""),
        _prop("NatsSubject", str, f"argonauts.{m.site['id']}.{m.id}.verified"),
        # rempli en live (OPC UA) depuis argonauts.<site>.proof.status (kind batch, state anchored)
        _prop("LatestRoot", str, ""),
        _prop("CalibrationCertificate", str, ""),
    ])


def build(dep: dict) -> model.DictIdentifiableStore:
    store = model.DictIdentifiableStore()
    chash = c3.contract_hash(dep)
    pipes = c3.pipes(dep)
    types = {}
    for t in dep["machine_types"]:
        aas, sms = _type_shell(dep, t)
        for sm in sms:
            store.add(sm)
        store.add(aas)
        types[t] = aas
    for m in c3.machines(dep):
        sms = [_nameplate(m, dep), _technical_data(m), _energy_model(m, f"site.json-v{dep.get('version')}"),
               _operational_data(m, dep),
               _topology(m, dep, pipes), _provenance(m, chash)]
        for sm in sms:
            store.add(sm)
        store.add(model.AssetAdministrationShell(
            id_=aas_id("instance", m.id), id_short=m.id,
            asset_information=model.AssetInformation(
                asset_kind=model.AssetKind.INSTANCE, global_asset_id=f"urn:argonauts:asset:{m.id}"),
            submodel={model.ModelReference.from_referable(sm) for sm in sms},
            derived_from=model.ModelReference.from_referable(types[m.type])))
    return store


def _sorted(obj):
    """Stable order: shells, submodels and references are sets in the SDK (their order changes
    with the interpreter's hash seed), qualifiers too. Element order inside a submodel is kept."""
    if isinstance(obj, dict):
        out = {k: _sorted(v) for k, v in obj.items()}
        for key, by in (("assetAdministrationShells", "id"), ("submodels", "id"), ("qualifiers", "type")):
            if isinstance(out.get(key), list) and all(isinstance(x, dict) and by in x for x in out[key]):
                out[key] = sorted(out[key], key=lambda x: x[by])
        if isinstance(out.get("submodels"), list) and all("keys" in x for x in out["submodels"]):
            out["submodels"] = sorted(out["submodels"], key=lambda x: x["keys"][0]["value"])
        return out
    if isinstance(obj, list):
        return [_sorted(v) for v in obj]
    return obj


def to_json(store: model.DictIdentifiableStore) -> dict:
    buf = io.StringIO()
    write_aas_json_file(buf, store)
    return _sorted(json.loads(buf.getvalue()))


def export_json(store: model.DictIdentifiableStore, path: str) -> None:
    """Deterministic file: the same contract always gives the same bytes."""
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(to_json(store), f, indent=1, ensure_ascii=False)
        f.write("\n")


def summary(store: model.DictIdentifiableStore) -> dict:
    shells = [o for o in store if isinstance(o, model.AssetAdministrationShell)]
    return {
        "type_shells": sum(1 for s in shells if s.asset_information.asset_kind == model.AssetKind.TYPE),
        "instance_shells": sum(1 for s in shells if s.asset_information.asset_kind == model.AssetKind.INSTANCE),
        "submodels": sum(1 for o in store if isinstance(o, model.Submodel)),
    }
