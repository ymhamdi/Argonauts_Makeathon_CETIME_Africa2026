import json
import shutil
import tempfile
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

ROOT = Path(__file__).resolve().parents[1]
STAGE4 = ROOT / "etape4_validation"
STAGE5 = ROOT / "etape5_compatibilite"
STAGE6 = ROOT / "etape6_integration"
WEB = ROOT / "etape7_interface"


class ProjectSmokeTests(unittest.TestCase):
    def test_stage4_example_matches_schema(self):
        schema = json.loads((STAGE4 / "etape4_schema_validation_machine.json").read_text(encoding="utf-8"))
        asset = json.loads((STAGE4 / "exemple_configuration_pompe_etape4.json").read_text(encoding="utf-8"))
        errors = list(Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(asset))
        self.assertEqual(errors, [])

    def test_stage5_example_is_well_formed(self):
        rules = json.loads((STAGE5 / "etape5_regles_compatibilite_physique.json").read_text(encoding="utf-8"))
        plant = json.loads((STAGE5 / "exemple_plant_compatibilite_etape5.json").read_text(encoding="utf-8"))
        self.assertIsInstance(plant["assets"], list)
        self.assertIsInstance(plant["connections"], list)
        self.assertIn("carrier_compatibility", rules["connection_rules"])

    def test_all_eight_stage3_templates_exist(self):
        templates = json.loads((WEB / "etape3_templates_json_par_famille.json").read_text(encoding="utf-8"))
        self.assertEqual(len(templates["family_templates"]), 8)

    def test_flask_endpoints_and_template_generation(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("integration_app", WEB / "app.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as temp:
            temp_plant = Path(temp) / "installation.json"
            shutil.copy2(WEB / "data" / "installation.json", temp_plant)
            module.PLANT_PATH = temp_plant
            client = module.app.test_client()
            self.assertEqual(client.get("/").status_code, 200)
            response = client.get("/api/templates/pump")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json()["configuration"]["asset_type"], "pump")
            self.assertEqual(client.get("/api/assets").status_code, 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)
