import json
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, jsonify, render_template, request
from jsonschema import Draft202012Validator, FormatChecker

BASE = Path(__file__).resolve().parent
DATA_DIR = BASE / "data"
DATA_DIR.mkdir(exist_ok=True)
SCHEMA_PATH = BASE / "etape4_schema_validation_machine.json"
RULES_PATH = BASE / "etape5_regles_compatibilite_physique.json"
TEMPLATES_PATH = BASE / "etape3_templates_json_par_famille.json"
PLANT_PATH = DATA_DIR / "installation.json"

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024


def load_json(path):
    with path.open("r", encoding="utf-8") as stream:
        return json.load(stream)


def save_json_atomic(path, obj):
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(obj, stream, ensure_ascii=False, indent=2)
    temporary.replace(path)


def value_of(asset, field):
    value = asset.get("family_specific", {}).get(field)
    return value.get("value") if isinstance(value, dict) else value


def numeric(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def validate_asset_schema(asset):
    schema = load_json(SCHEMA_PATH)
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    errors = []
    for error in sorted(validator.iter_errors(asset), key=lambda e: list(map(str, e.absolute_path))):
        field = ".".join(str(part) for part in error.absolute_path) or "racine"
        errors.append(f"{field} : {error.message}")
    return errors


def validate_asset_physics(asset):
    rules = load_json(RULES_PATH)
    errors = []
    positive_fields = {
        "rated_thermal_power", "rated_electric_power", "rated_cooling_capacity",
        "heat_transfer_capacity", "rated_heat_rejection", "fan_electric_power",
        "tank_volume", "rated_flow_rate", "rated_head", "rated_water_flow_rate",
        "storage_capacity"
    }
    for field in positive_fields:
        value = value_of(asset, field)
        if numeric(value) and value <= 0:
            errors.append(f"family_specific.{field} : la valeur doit être strictement positive.")

    for field in ("thermal_efficiency", "electrical_efficiency", "pump_efficiency"):
        value = value_of(asset, field)
        if numeric(value) and not (0 < value <= 100):
            errors.append(f"family_specific.{field} : la valeur doit être comprise dans ]0, 100] %.")

    cop = value_of(asset, "cooling_cop")
    if numeric(cop) and cop <= 0:
        errors.append("family_specific.cooling_cop : la valeur doit être strictement positive.")

    min_temp = value_of(asset, "minimum_temperature")
    max_temp = value_of(asset, "maximum_temperature")
    if numeric(min_temp) and numeric(max_temp) and min_temp >= max_temp:
        errors.append("minimum_temperature doit être inférieure à maximum_temperature.")

    limits = rules.get("asset_parameter_limits", {}).get(asset.get("asset_type"), {})
    for field, bounds in limits.items():
        value = value_of(asset, field)
        if not numeric(value):
            continue
        if "min" in bounds and value < bounds["min"]:
            errors.append(f"family_specific.{field} : {value} est inférieur au minimum configuré ({bounds['min']}).")
        if "max" in bounds and value > bounds["max"]:
            errors.append(f"family_specific.{field} : {value} dépasse le maximum configuré ({bounds['max']}).")
    return errors


def validate_connections(assets, connections):
    rules = load_json(RULES_PATH)
    errors = []
    if not isinstance(connections, list):
        return ["connections doit être une liste JSON."]
    by_id = {a.get("asset_id"): a for a in assets if isinstance(a, dict)}
    carriers = rules.get("connection_rules", {}).get("carrier_compatibility", {})
    seen_ids = set()

    for index, connection in enumerate(connections):
        if not isinstance(connection, dict):
            errors.append(f"connections[{index}] : chaque connexion doit être un objet.")
            continue
        cid = connection.get("connection_id") or f"connexion #{index + 1}"
        for required in rules.get("connection_rules", {}).get("required_fields", []):
            if not connection.get(required):
                errors.append(f"{cid} : champ obligatoire manquant ({required}).")
        conn_id = connection.get("connection_id")
        if conn_id:
            if conn_id in seen_ids:
                errors.append(f"{cid} : identifiant de connexion dupliqué.")
            seen_ids.add(conn_id)

        source_id = connection.get("from_asset_id")
        target_id = connection.get("to_asset_id")
        if source_id not in by_id:
            errors.append(f"{cid} : équipement source introuvable ({source_id}).")
            continue
        if target_id not in by_id:
            errors.append(f"{cid} : équipement destination introuvable ({target_id}).")
            continue
        if source_id == target_id:
            errors.append(f"{cid} : un équipement ne peut pas être connecté à lui-même.")

        carrier = connection.get("carrier")
        allowed = carriers.get(carrier)
        if allowed is None or carrier not in allowed:
            errors.append(f"{cid} : vecteur énergétique non compatible ou non configuré ({carrier}).")

        source_temp = connection.get("source_temperature_c")
        target_temp = connection.get("target_min_temperature_c")
        if numeric(source_temp) and numeric(target_temp) and source_temp < target_temp:
            errors.append(f"{cid} : température source insuffisante ({source_temp} < {target_temp} °C).")

        available = connection.get("available_capacity_kw")
        required = connection.get("required_capacity_kw")
        if numeric(available) and numeric(required) and available < required:
            errors.append(f"{cid} : capacité insuffisante ({available} < {required} kW).")
    return errors


def validate_candidate(asset, plant, new_connections):
    errors = []
    if not isinstance(asset, dict):
        return ["La configuration de la machine doit être un objet JSON."]
    errors.extend(validate_asset_schema(asset))
    errors.extend(validate_asset_physics(asset))

    existing_assets = plant.get("assets", [])
    existing_ids = {a.get("asset_id") for a in existing_assets if isinstance(a, dict)}
    candidate_id = asset.get("asset_id")
    if candidate_id in existing_ids:
        errors.append(f"L'identifiant {candidate_id} existe déjà dans l'installation.")

    site_ids = {a.get("site_id") for a in existing_assets if isinstance(a, dict)}
    if site_ids and asset.get("site_id") not in site_ids:
        errors.append("Le site_id de la machine ne correspond pas au site de l'installation.")

    if not isinstance(new_connections, list):
        errors.append("Les nouvelles connexions doivent être une liste JSON.")
        new_connections = []

    proposed_assets = existing_assets + [asset]
    proposed_connections = plant.get("connections", []) + new_connections
    errors.extend(validate_connections(proposed_assets, proposed_connections))
    return errors


@app.get("/")
def index():
    plant = load_json(PLANT_PATH)
    families = load_json(TEMPLATES_PATH).get("family_templates", {})
    return render_template("index.html", assets=plant.get("assets", []), families=families)


@app.get("/api/assets")
def get_assets():
    plant = load_json(PLANT_PATH)
    return jsonify(plant.get("assets", []))


@app.get("/api/templates/<family_id>")
def get_template(family_id):
    templates = load_json(TEMPLATES_PATH).get("family_templates", {})
    item = templates.get(family_id)
    if item is None:
        return jsonify({"error": "Famille de machine inconnue."}), 404
    config = deepcopy(item["configuration_template"])
    config["last_updated"] = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    return jsonify({
        "family_id": family_id,
        "required_family_fields": item.get("required_family_fields", []),
        "configuration": config
    })


@app.post("/api/validate")
def validate():
    try:
        payload = request.get_json(force=True)
        if not isinstance(payload, dict):
            return jsonify({"valid": False, "errors": ["Le corps doit être un objet JSON."]}), 400
        asset = payload.get("asset", payload)
        new_connections = payload.get("connections", []) if "asset" in payload else []
        plant = load_json(PLANT_PATH)
        errors = validate_candidate(asset, plant, new_connections)
        return jsonify({"valid": not errors, "errors": errors})
    except (ValueError, OSError, KeyError) as exc:
        return jsonify({"valid": False, "errors": [str(exc)]}), 400


@app.post("/api/integrate")
def integrate():
    try:
        payload = request.get_json(force=True)
        if not isinstance(payload, dict):
            return jsonify({"success": False, "errors": ["Le corps doit être un objet JSON."]}), 400
        asset = payload.get("asset", payload)
        new_connections = payload.get("connections", []) if "asset" in payload else []
        plant = load_json(PLANT_PATH)
        errors = validate_candidate(asset, plant, new_connections)
        if errors:
            return jsonify({"success": False, "errors": errors}), 400

        updated = {
            "assets": plant.get("assets", []) + [asset],
            "connections": plant.get("connections", []) + new_connections
        }
        save_json_atomic(PLANT_PATH, updated)
        return jsonify({
            "success": True,
            "message": "Machine intégrée avec succès.",
            "asset_id": asset.get("asset_id"),
            "asset_count": len(updated["assets"]),
            "connection_count": len(updated["connections"])
        })
    except (ValueError, OSError, KeyError) as exc:
        return jsonify({"success": False, "errors": [str(exc)]}), 400


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
