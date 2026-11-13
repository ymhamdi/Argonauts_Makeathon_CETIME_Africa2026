"""Etape 6 : integration controlee d'un actif dans une installation."""
import json
import sys
from pathlib import Path
from jsonschema import Draft202012Validator, FormatChecker

HERE = Path(__file__).resolve().parent
SCHEMA = HERE.parent / "etape4_validation" / "etape4_schema_validation_machine.json"
RULES = HERE.parent / "etape5_compatibilite" / "etape5_regles_compatibilite_physique.json"


def read_json(path):
    with open(path, encoding="utf-8") as stream:
        return json.load(stream)


def field_value(asset, name):
    value = asset.get("family_specific", {}).get(name)
    return value.get("value") if isinstance(value, dict) else value


def main(plant_path, asset_path, output_path):
    plant = read_json(plant_path)
    asset = read_json(asset_path)
    schema, rules = read_json(SCHEMA), read_json(RULES)
    errors = []
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    for error in validator.iter_errors(asset):
        path = ".".join(map(str, error.absolute_path)) or "racine"
        errors.append(f"{path}: {error.message}")

    ids = {a.get("asset_id") for a in plant.get("assets", [])}
    if asset.get("asset_id") in ids:
        errors.append(f"asset_id déjà utilisé : {asset.get('asset_id')}")
    site_ids = {a.get("site_id") for a in plant.get("assets", [])}
    if site_ids and asset.get("site_id") not in site_ids:
        errors.append("site_id différent du site de l'installation")

    positive = {"rated_thermal_power", "rated_electric_power", "rated_cooling_capacity",
                "heat_transfer_capacity", "rated_heat_rejection", "fan_electric_power",
                "tank_volume", "rated_flow_rate", "rated_head", "rated_water_flow_rate",
                "storage_capacity"}
    for name in positive:
        value = field_value(asset, name)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value <= 0:
            errors.append(f"{name}: la valeur doit être > 0")
    for name in ("thermal_efficiency", "electrical_efficiency", "pump_efficiency"):
        value = field_value(asset, name)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and not (0 < value <= 100):
            errors.append(f"{name}: la valeur doit être dans ]0, 100] %")
    cop = field_value(asset, "cooling_cop")
    if isinstance(cop, (int, float)) and not isinstance(cop, bool) and cop <= 0:
        errors.append("cooling_cop: la valeur doit être > 0")

    limits = rules.get("asset_parameter_limits", {}).get(asset.get("asset_type"), {})
    for name, bounds in limits.items():
        value = field_value(asset, name)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if "min" in bounds and value < bounds["min"]:
                errors.append(f"{name}: inférieur au minimum configuré {bounds['min']}")
            if "max" in bounds and value > bounds["max"]:
                errors.append(f"{name}: supérieur au maximum configuré {bounds['max']}")

    if errors:
        print("INTEGRATION REFUSÉE")
        for error in errors:
            print("-", error)
        return 1

    proposed = {"assets": plant.get("assets", []) + [asset],
                "connections": plant.get("connections", [])}
    # Recheck the installation's existing connections against the proposed asset set.
    by_id = {a.get("asset_id"): a for a in proposed["assets"]}
    carriers = rules.get("connection_rules", {}).get("carrier_compatibility", {})
    for conn in proposed["connections"]:
        cid = conn.get("connection_id", "<sans_id>")
        if conn.get("from_asset_id") not in by_id:
            errors.append(f"{cid}: source introuvable")
        if conn.get("to_asset_id") not in by_id:
            errors.append(f"{cid}: destination introuvable")
        carrier = conn.get("carrier")
        if carrier not in carriers or carrier not in carriers.get(carrier, []):
            errors.append(f"{cid}: vecteur énergétique non compatible ({carrier})")
        st, tt = conn.get("source_temperature_c"), conn.get("target_min_temperature_c")
        if isinstance(st, (int, float)) and isinstance(tt, (int, float)) and st < tt:
            errors.append(f"{cid}: température source insuffisante")
        av, req = conn.get("available_capacity_kw"), conn.get("required_capacity_kw")
        if isinstance(av, (int, float)) and isinstance(req, (int, float)) and av < req:
            errors.append(f"{cid}: capacité disponible insuffisante")

    if errors:
        print("INTEGRATION REFUSÉE")
        for error in errors:
            print("-", error)
        return 1

    out = Path(output_path).resolve()
    out.write_text(json.dumps(proposed, ensure_ascii=False, indent=2), encoding="utf-8")
    print("INTEGRATION ACCEPTÉE")
    print(f"Nouvel équipement : {asset.get('asset_id')}")
    print(f"Nombre d'équipements : {len(proposed['assets'])}")
    print(f"Fichier créé : {out}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 4:
        print("Usage: python integrate_asset.py installation.json machine.json sortie.json")
        sys.exit(2)
    sys.exit(main(sys.argv[1], sys.argv[2], sys.argv[3]))
