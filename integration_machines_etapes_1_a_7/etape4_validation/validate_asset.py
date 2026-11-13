"""
Validateur de configuration d'une machine de trigeneration.
Installation:
    pip install jsonschema

Utilisation:
    python validate_asset.py configuration_machine.json

Le fichier JSON doit suivre la structure des templates de l'etape 3.
"""
import json
import sys
from pathlib import Path
from jsonschema import Draft202012Validator, FormatChecker

SCHEMA_PATH = Path(__file__).with_name("etape4_schema_validation_machine.json")

def validate_asset(config_path: str):
    with SCHEMA_PATH.open(encoding="utf-8") as f:
        schema = json.load(f)

    with open(config_path, encoding="utf-8") as f:
        asset = json.load(f)

    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    errors = sorted(validator.iter_errors(asset), key=lambda e: list(map(str, e.absolute_path)))

    if errors:
        print("CONFIGURATION REFUSEE")
        for error in errors:
            location = ".".join(str(part) for part in error.absolute_path) or "<racine>"
            print(f"- {location}: {error.message}")
        return False

    print("CONFIGURATION ACCEPTEE PAR LE SCHEMA")
    return True

if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("Usage: python validate_asset.py configuration_machine.json")
        sys.exit(2)
    sys.exit(0 if validate_asset(sys.argv[1]) else 1)
