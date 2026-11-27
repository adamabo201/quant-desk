"""The desk image registry never lets a pushed tag move (#2537): cd.sh trusts a kept `desk:<sha12>` without rebuilding."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class Registry(unittest.TestCase):
    def test_desk_tags_are_immutable(self):
        tf = (ROOT / "terraform" / "global" / "artifact_registry.tf").read_text(encoding="utf-8")
        block = tf[tf.index('resource "google_artifact_registry_repository" "desk"'):]
        block = block[:block.index("\n}\n")]
        self.assertRegex(block, re.compile(r"docker_config \{\s*immutable_tags = true\s*\}"))


if __name__ == "__main__":
    unittest.main()
