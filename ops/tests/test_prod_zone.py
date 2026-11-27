"""The deploy reads production's zone from terraform/ (ops/gcp/prod_zone.py), not from a literal in deploy.yml (#2581)."""
import importlib.util
import re
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("prod_zone", ROOT / "ops" / "gcp" / "prod_zone.py")
prod_zone = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prod_zone)

VARIABLES = 'variable "prod_region" {\n  description = "x"\n  type        = string\n  default     = "europe-west4"\n}\n'
PROD_VM = 'variable "prod_zone" {\n  description = "y"\n  type        = string\n  default     = ""\n}\n'


class ProdZone(unittest.TestCase):
    def root(self, tfvars: str) -> Path:
        d = Path(self.tmp.name)
        (d / "terraform").mkdir(exist_ok=True)
        for name, text in (("variables.tf", VARIABLES), ("prod_vm.tf", PROD_VM), ("production.tfvars", tfvars)):
            (d / "terraform" / name).write_text(text, encoding="utf-8")
        return d

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_repository_gives_the_zone_the_vm_runs_in(self):
        self.assertEqual(prod_zone.prod_zone(), "europe-west4-a")

    def test_defaults_then_tfvars_as_terraform_reads_them(self):
        self.assertEqual(prod_zone.prod_zone(self.root('project_id = "p"\n')), "europe-west4-a")
        self.assertEqual(prod_zone.prod_zone(self.root('prod_region = "europe-west1"\n')), "europe-west1-a")
        self.assertEqual(prod_zone.prod_zone(self.root('prod_region = "europe-west1"\nprod_zone = "europe-west1-c"\n')),
                         "europe-west1-c")

    def test_the_rule_is_the_one_prod_vm_tf_applies(self):
        tf = (ROOT / "terraform" / "prod_vm.tf").read_text(encoding="utf-8")
        self.assertIn('prod_zone = var.prod_zone != "" ? var.prod_zone : "${var.prod_region}-a"', tf)

    def test_the_deploy_holds_no_zone_of_its_own(self):
        workflow = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
        self.assertNotRegex(workflow, r"(?m)^\s*ZONE:")
        self.assertIsNone(re.search(r"\b[a-z]+-[a-z]+\d-[a-z]\b", workflow))
        cd = (ROOT / "ops" / "gcp" / "cd.sh").read_text(encoding="utf-8")
        self.assertIn('ZONE=${ZONE:-$(python3 "$(dirname "$0")/prod_zone.py")}', cd)


if __name__ == "__main__":
    unittest.main()
