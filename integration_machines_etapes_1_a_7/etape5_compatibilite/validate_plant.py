"""
Etape 5 - controles physiques et compatibilite entre equipements.

Installation:
    pip install jsonschema

Usage:
    python validate_plant.py plant_configuration.json

Le fichier d'entree doit contenir:
{
  "assets": [ ... configurations d'actifs au format etape 3/4 ... ],
  "connections": [ ... liens entre actifs ... ]
}

Les limites min/max propres aux equipements sont a renseigner dans
etape5_regles_compatibilite_physique.json a partir des fiches techniques.
"""
import json
import sys
from pathlib import Path
from jsonschema import Draft202012Validator, FormatChecker

HERE = Path(__file__).resolve().parent
ASSET_SCHEMA_PATH = HERE.parent / "etape4_validation" / "etape4_schema_validation_machine.json"
RULES_PATH = HERE / "etape5_regles_compatibilite_physique.json"

def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)

def value_of(asset, field):
    item = asset.get("family_specific", {}).get(field)
    if isinstance(item, dict):
        return item.get("value")
    return item

def validate_asset_schema(asset, schema):
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    return list(validator.iter_errors(asset))

def validate_asset_physics(asset, rules):
    errors = []
    fs = asset.get("family_specific", {})

    positive_fields = {
        "rated_thermal_power", "rated_electric_power", "rated_cooling_capacity",
        "heat_transfer_capacity", "rated_heat_rejection", "fan_electric_power",
        "tank_volume", "rated_flow_rate", "rated_head"
    }
    for field in positive_fields:
        value = value_of(asset, field)
        if value is not None and value <= 0:
            errors.append(f"{asset.get('asset_id')}.{field}: doit etre > 0")

    for field in ("thermal_efficiency", "electrical_efficiency", "pump_efficiency"):
        value = value_of(asset, field)
        if value is not None and not (0 < value <= 100):
            errors.append(f"{asset.get('asset_id')}.{field}: doit etre dans ]0, 100] %")

    cop = value_of(asset, "cooling_cop")
    if cop is not None and cop <= 0:
        errors.append(f"{asset.get('asset_id')}.cooling_cop: doit etre > 0")

    min_temp = value_of(asset, "minimum_temperature")
    max_temp = value_of(asset, "maximum_temperature")
    if min_temp is not None and max_temp is not None and min_temp >= max_temp:
        errors.append(f"{asset.get('asset_id')}: minimum_temperature doit etre inferieure a maximum_temperature")

    # Optional manufacturer/engineering limits. Structure:
    # "pump": {"rated_flow_rate": {"min": 0.1, "max": 50}}
    limits_by_type = rules.get("asset_parameter_limits", {}).get(asset.get("asset_type"), {})
    for field, limits in limits_by_type.items():
        value = value_of(asset, field)
        if value is None:
            continue
        if "min" in limits and value < limits["min"]:
            errors.append(f"{asset.get('asset_id')}.{field}: {value} inferieur au minimum autorise {limits['min']}")
        if "max" in limits and value > limits["max"]:
            errors.append(f"{asset.get('asset_id')}.{field}: {value} superieur au maximum autorise {limits['max']}")

    return errors

def validate_connections(assets, connections, rules):
    errors = []
    by_id = {a.get("asset_id"): a for a in assets}
    carrier_map = rules.get("connection_rules", {}).get("carrier_compatibility", {})

    for conn in connections:
        cid = conn.get("connection_id", "<sans_id>")
        source_id = conn.get("from_asset_id")
        target_id = conn.get("to_asset_id")
        source = by_id.get(source_id)
        target = by_id.get(target_id)

        if source is None:
            errors.append(f"{cid}: equipement source inconnu: {source_id}")
            continue
        if target is None:
            errors.append(f"{cid}: equipement destination inconnu: {target_id}")
            continue
        if source_id == target_id:
            errors.append(f"{cid}: un equipement ne peut pas etre connecte a lui-meme")
        carrier = conn.get("carrier")
        allowed = carrier_map.get(carrier)
        if allowed is None:
            errors.append(f"{cid}: vecteur energetique non defini dans les regles: {carrier}")
        elif carrier not in allowed:
            errors.append(f"{cid}: vecteur {carrier} incompatible selon la table de compatibilite")

        source_temp = conn.get("source_temperature_c")
        target_min_temp = conn.get("target_min_temperature_c")
        if source_temp is not None and target_min_temp is not None and source_temp < target_min_temp:
            errors.append(
                f"{cid}: temperature source ({source_temp} °C) insuffisante; "
                f"minimum requis ({target_min_temp} °C)"
            )

        available = conn.get("available_capacity_kw")
        required = conn.get("required_capacity_kw")
        if available is not None and required is not None and available < required:
            errors.append(
                f"{cid}: capacite disponible ({available} kW) inferieure "
                f"a la capacite requise ({required} kW)"
            )

    return errors

def main(config_path):
    schema = load_json(ASSET_SCHEMA_PATH)
    rules = load_json(RULES_PATH)
    plant = load_json(config_path)

    assets = plant.get("assets", [])
    connections = plant.get("connections", [])
    errors = []

    if not isinstance(assets, list) or not isinstance(connections, list):
        print("CONFIGURATION REFUSEE: 'assets' et 'connections' doivent etre des listes.")
        return 1

    seen = set()
    for asset in assets:
        aid = asset.get("asset_id")
        if aid in seen:
            errors.append(f"Identifiant d'equipement duplique: {aid}")
        seen.add(aid)

        for err in validate_asset_schema(asset, schema):
            location = ".".join(str(p) for p in err.absolute_path) or "<racine>"
            errors.append(f"{aid or '<sans_id>'}.{location}: {err.message}")
        errors.extend(validate_asset_physics(asset, rules))

    errors.extend(validate_connections(assets, connections, rules))

    if errors:
        print("PLANT REFUSEE - problemes detectes:")
        for err in errors:
            print("-", err)
        return 1

    print("PLANT ACCEPTEE PAR LES CONTROLES CONFIGURES")
    print("Attention: cela ne remplace pas une validation par un ingenieur qualifie.")
    return 0

if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("Usage: python validate_plant.py plant_configuration.json")
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
