"""
Etape 6 - integration controlee d'un nouvel equipement dans une installation.

Dependance:
    pip install jsonschema

Placez ce script dans le meme dossier que:
- etape4_schema_validation_machine.json
- etape5_regles_compatibilite_physique.json
- validate_plant.py

Usage:
    python integrate_asset.py installation_existante.json nouvelle_machine.json

Le script:
1. lit l'installation existante et la nouvelle machine;
2. verifie le schema JSON de la machine;
3. verifie les controles physiques configurables;
4. verifie l'unicite de l'identifiant;
5. verifie a nouveau les connexions de l'installation;
6. enregistre une nouvelle installation uniquement si tous les controles passent.

Le fichier source n'est jamais ecrase. La sortie est installation_acceptee.json.
"""
import json
import sys
from pathlib import Path
from jsonschema import Draft202012Validator, FormatChecker

HERE = Path(__file__).resolve().parent
SCHEMA_PATH = HERE.parent / "etape4_validation" / "etape4_schema_validation_machine.json"
RULES_PATH = HERE.parent / "etape5_compatibilite" / "etape5_regles_compatibilite_physique.json"
OUTPUT_PATH = HERE / "installation_acceptee.json"

def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)

def value_of(asset, field):
    value = asset.get("family_specific", {}).get(field)
    return value.get("value") if isinstance(value, dict) else value

def validate_schema(asset, schema):
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    errors = []
    for error in validator.iter_errors(asset):
        field = ".".join(str(part) for part in error.absolute_path) or "<racine>"
        errors.append(f"{field}: {error.message}")
    return errors

def validate_physics(asset, rules):
    errors = []
    positive_fields = {
        "rated_thermal_power", "rated_electric_power", "rated_cooling_capacity",
        "heat_transfer_capacity", "rated_heat_rejection", "fan_electric_power",
        "tank_volume", "rated_flow_rate", "rated_head"
    }
    for field in positive_fields:
        value = value_of(asset, field)
        if value is not None and value <= 0:
            errors.append(f"{field}: la valeur doit etre strictement positive")

    for field in ("thermal_efficiency", "electrical_efficiency", "pump_efficiency"):
        value = value_of(asset, field)
        if value is not None and not (0 < value <= 100):
            errors.append(f"{field}: la valeur doit etre comprise dans ]0, 100] %")

    cop = value_of(asset, "cooling_cop")
    if cop is not None and cop <= 0:
        errors.append("cooling_cop: la valeur doit etre strictement positive")

    min_temp = value_of(asset, "minimum_temperature")
    max_temp = value_of(asset, "maximum_temperature")
    if min_temp is not None and max_temp is not None and min_temp >= max_temp:
        errors.append("minimum_temperature doit etre inferieure a maximum_temperature")

    limits = rules.get("asset_parameter_limits", {}).get(asset.get("asset_type"), {})
    for field, bounds in limits.items():
        value = value_of(asset, field)
        if value is None:
            continue
        if "min" in bounds and value < bounds["min"]:
            errors.append(f"{field}: {value} est inferieur au minimum configure ({bounds['min']})")
        if "max" in bounds and value > bounds["max"]:
            errors.append(f"{field}: {value} depasse le maximum configure ({bounds['max']})")
    return errors

def validate_connections(assets, connections, rules):
    errors = []
    by_id = {asset.get("asset_id"): asset for asset in assets}
    carriers = rules.get("connection_rules", {}).get("carrier_compatibility", {})
    for connection in connections:
        cid = connection.get("connection_id", "<sans_id>")
        source_id = connection.get("from_asset_id")
        target_id = connection.get("to_asset_id")
        if source_id not in by_id:
            errors.append(f"{cid}: equipement source introuvable ({source_id})")
            continue
        if target_id not in by_id:
            errors.append(f"{cid}: equipement destination introuvable ({target_id})")
            continue
        carrier = connection.get("carrier")
        if carrier not in carriers:
            errors.append(f"{cid}: vecteur energetique non configure ({carrier})")
        source_temp = connection.get("source_temperature_c")
        target_temp = connection.get("target_min_temperature_c")
        if source_temp is not None and target_temp is not None and source_temp < target_temp:
            errors.append(f"{cid}: temperature source insuffisante ({source_temp} < {target_temp} °C)")
        available = connection.get("available_capacity_kw")
        required = connection.get("required_capacity_kw")
        if available is not None and required is not None and available < required:
            errors.append(f"{cid}: capacite insuffisante ({available} < {required} kW)")
    return errors

def main(existing_path, candidate_path):
    schema = load_json(SCHEMA_PATH)
    rules = load_json(RULES_PATH)
    plant = load_json(existing_path)
    candidate = load_json(candidate_path)

    errors = []
    if not isinstance(plant.get("assets"), list) or not isinstance(plant.get("connections", []), list):
        print("INTEGRATION REFUSEE: format de l'installation incorrect.")
        return 1

    errors.extend(validate_schema(candidate, schema))
    errors.extend(validate_physics(candidate, rules))

    existing_ids = {asset.get("asset_id") for asset in plant["assets"]}
    candidate_id = candidate.get("asset_id")
    if candidate_id in existing_ids:
        errors.append(f"asset_id deja utilise dans l'installation: {candidate_id}")

    if candidate.get("site_id") not in {a.get("site_id") for a in plant["assets"]}:
        errors.append("site_id: le site de la nouvelle machine ne correspond pas au site de l'installation")

    if errors:
        print("INTEGRATION REFUSEE:")
        for error in errors:
            print("-", error)
        return 1

    proposed = {
        "assets": plant["assets"] + [candidate],
        "connections": plant.get("connections", [])
    }
    errors.extend(validate_connections(proposed["assets"], proposed["connections"], rules))

    if errors:
        print("INTEGRATION REFUSEE:")
        for error in errors:
            print("-", error)
        return 1

    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(proposed, f, ensure_ascii=False, indent=2)

    print("INTEGRATION ACCEPTEE")
    print(f"Nouvel equipement: {candidate_id}")
    print(f"Nombre total d'equipements: {len(proposed['assets'])}")
    print(f"Installation enregistree dans: {OUTPUT_PATH.name}")
    return 0

if __name__ == "__main__":
    if len(sys.argv) != 3:
        print("Usage: python integrate_asset.py installation_existante.json nouvelle_machine.json")
        sys.exit(2)
    sys.exit(main(sys.argv[1], sys.argv[2]))
