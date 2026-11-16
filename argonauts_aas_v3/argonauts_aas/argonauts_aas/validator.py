"""Validation de site.json : structure, unites, plages, et link type check (Demo 5).

Regle du link type check (note 01) :
  lien (A -> B) valide seulement si
    - carrier_out(A) == carrier_in(B) == link.carrier
    - chaleur : T_out(A) >= T_in_min(B)
    - froid   : T_out(A) <= T_in_max(B)     (extension : le froid se lit a l'envers)
    - elec    : pas de test de temperature
Un lien qui touche une machine simulee (site3) doit declarer "virtual": true
(Demo 8 : tuyau virtuel -> settlement_sim).
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field

CARRIERS = {"heat", "cold", "elec"}
LINK_KINDS = {"internal", "pipe"}

# parametre -> (unite attendue, min, max)
PARAM_SPEC = {
    "volume_L":            ("L",     0.01, 1e6),
    "UA_W_per_K":          ("W/K",   0.0,  1e6),
    "layers":              ("-",     1,    20),
    "SOC_min":             ("-",     0.0,  1.0),
    "SOC_max":             ("-",     0.0,  1.0),
    "COP":                 ("-",     0.05, 10.0),
    "eta":                 ("-",     0.0,  1.0),
    "P_nom_W":             ("W",     0.0,  1e9),
    "T_in_min_C":          ("degC", -50,   400),
    "T_in_max_C":          ("degC", -50,   400),
    "T_out_C":             ("degC", -50,   400),
    "flow_max_L_per_min":  ("L/min", 0.0,  1e5),
}


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def text(self) -> str:
        lines = [("ACCEPTE" if self.ok else "REJETE")]
        lines += [f"  ERREUR  : {e}" for e in self.errors]
        lines += [f"  ATTENTION: {w}" for w in self.warnings]
        return "\n".join(lines)


def _val(machine: dict, name: str):
    p = machine.get("params", {}).get(name)
    return None if p is None else p.get("value")


def validate(cfg: dict) -> Report:
    r = Report()
    sites = {s["id"]: s for s in cfg.get("sites", [])}
    if not sites:
        r.errors.append("aucun site declare")
    machines = {}
    for m in cfg.get("machines", []):
        mid = m.get("id")
        if not mid:
            r.errors.append("machine sans id")
            continue
        if mid in machines:
            r.errors.append(f"machine '{mid}' declaree deux fois")
        machines[mid] = m
        if m.get("site") not in sites:
            r.errors.append(f"machine '{mid}': site inconnu '{m.get('site')}'")
        for key in ("carrier_in", "carrier_out"):
            c = m.get(key)
            if c is not None and c not in CARRIERS:
                r.errors.append(f"machine '{mid}': {key}='{c}' invalide (attendu {sorted(CARRIERS)} ou null)")
        for pname, p in m.get("params", {}).items():
            if pname not in PARAM_SPEC:
                r.warnings.append(f"machine '{mid}': parametre inconnu '{pname}' (ignore par le controle de plage)")
                continue
            unit, lo, hi = PARAM_SPEC[pname]
            if not isinstance(p, dict) or "value" not in p or "unit" not in p:
                r.errors.append(f"machine '{mid}': parametre '{pname}' doit etre {{value, unit}}")
                continue
            if p["unit"] != unit:
                r.errors.append(f"machine '{mid}': '{pname}' en '{p['unit']}', attendu '{unit}'")
            v = p["value"]
            if not isinstance(v, (int, float)) or isinstance(v, bool):
                r.errors.append(f"machine '{mid}': '{pname}' doit etre numerique")
            elif not lo <= v <= hi:
                r.errors.append(f"machine '{mid}': '{pname}'={v} hors plage [{lo}, {hi}]")
        smin, smax = _val(m, "SOC_min"), _val(m, "SOC_max")
        if smin is not None and smax is not None and smin >= smax:
            r.errors.append(f"machine '{mid}': SOC_min >= SOC_max")

    seen_links = set()
    for l in cfg.get("links", []):
        lid = l.get("id", "?")
        if lid in seen_links:
            r.errors.append(f"lien '{lid}' declare deux fois")
        seen_links.add(lid)
        a, b = machines.get(l.get("from")), machines.get(l.get("to"))
        if a is None or b is None:
            r.errors.append(f"lien '{lid}': machine inconnue ({l.get('from')} -> {l.get('to')})")
            continue
        car = l.get("carrier")
        if l.get("kind") not in LINK_KINDS:
            r.errors.append(f"lien '{lid}': kind '{l.get('kind')}' invalide")
        if car not in CARRIERS:
            r.errors.append(f"lien '{lid}': carrier '{car}' invalide")
            continue
        if a.get("carrier_out") != car or b.get("carrier_in") != car:
            r.errors.append(
                f"lien '{lid}': porteurs incompatibles ({a['id']} sort '{a.get('carrier_out')}', "
                f"{b['id']} attend '{b.get('carrier_in')}', lien '{car}')")
            continue
        if car == "heat":
            t_out, t_min = _val(a, "T_out_C"), _val(b, "T_in_min_C")
            if t_out is None or t_min is None:
                r.errors.append(f"lien '{lid}': T_out_C de {a['id']} et T_in_min_C de {b['id']} requis")
            elif t_out < t_min:
                r.errors.append(
                    f"lien '{lid}': {a['id']} fournit {t_out} degC mais {b['id']} exige au moins {t_min} degC")
        elif car == "cold":
            t_out, t_max = _val(a, "T_out_C"), _val(b, "T_in_max_C")
            if t_out is None or t_max is None:
                r.errors.append(f"lien '{lid}': T_out_C de {a['id']} et T_in_max_C de {b['id']} requis")
            elif t_out > t_max:
                r.errors.append(
                    f"lien '{lid}': {a['id']} fournit du froid a {t_out} degC mais {b['id']} accepte au plus {t_max} degC")
        sim_a = sites.get(a.get("site"), {}).get("simulated", False)
        sim_b = sites.get(b.get("site"), {}).get("simulated", False)
        if (sim_a or sim_b) and not l.get("virtual"):
            r.errors.append(
                f"lien '{lid}': touche un site simule, il doit declarer \"virtual\": true (settlement_sim)")
        if l.get("kind") == "pipe" and "loss_tolerance_pct" not in l:
            r.warnings.append(f"lien '{lid}': pas de loss_tolerance_pct (seuil de mismatch par defaut)")
    return r


def merge(base: dict, patch: dict) -> dict:
    """Retourne base + machines/liens de patch (sans modifier base)."""
    out = copy.deepcopy(base)
    out.setdefault("machines", []).extend(copy.deepcopy(patch.get("machines", [])))
    out.setdefault("links", []).extend(copy.deepcopy(patch.get("links", [])))
    out.setdefault("sites", []).extend(copy.deepcopy(patch.get("sites", [])))
    return out
