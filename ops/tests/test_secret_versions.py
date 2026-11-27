"""ops/gcp/secret_versions.py disables superseded Secret Manager versions (#2233, IAM plan step 4).

A fake gcloud serves a few secrets and logs every call: the dry run disables nothing, --apply disables exactly the
ENABLED versions older than each secret's newest, a secret whose newest version is not ENABLED is left alone, and no
call ever reads a value (`access`) or destroys a version.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "ops" / "gcp" / "secret_versions.py"
VERSIONS = {
    "A": [("1", "ENABLED", "2026-10-30T10:00:00Z"), ("2", "ENABLED", "2026-11-02T10:00:00Z"),
          ("3", "ENABLED", "2026-11-10T10:00:00Z")],
    "B": [("1", "ENABLED", "2026-10-30T10:00:00Z")],
    "C": [("1", "ENABLED", "2026-10-30T10:00:00Z"), ("2", "DISABLED", "2026-11-01T10:00:00Z")],
    "D": [("1", "DISABLED", "2026-10-30T10:00:00Z"), ("2", "ENABLED", "2026-11-01T10:00:00Z"),
          ("3", "ENABLED", "2026-11-05T10:00:00Z")],
}
FAKE = r'''import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(args) + "\n")
data = json.loads(os.environ["FAKE_VERSIONS"])
if args[:2] == ["secrets", "list"]:
    print("\n".join(data))
elif args[:3] == ["secrets", "versions", "list"]:
    print(json.dumps([{"name": f"projects/123/secrets/{args[3]}/versions/{n}", "state": s, "createTime": t}
                      for n, s, t in data[args[3]]]))
'''


class SecretVersions(unittest.TestCase):
    def run_script(self, *args):
        with tempfile.TemporaryDirectory() as d:
            fake = Path(d) / "gcloud.py"
            fake.write_text(FAKE, encoding="utf-8")
            log = Path(d) / "calls.log"
            env = {**os.environ, "PROJECT": "proj-test", "FAKE_LOG": str(log), "FAKE_VERSIONS": json.dumps(VERSIONS),
                   "GCLOUD": f'"{Path(sys.executable).as_posix()}" "{fake.as_posix()}"'}
            done = subprocess.run([sys.executable, str(SCRIPT), *args], env=env, capture_output=True, text=True)
            calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
            return done, calls

    def test_dry_run_lists_and_disables_nothing(self):
        done, calls = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([c for c in calls if "disable" in c], [])
        self.assertIn("A\t1\t2026-10-30", done.stdout)
        self.assertIn("A\t2\t2026-11-02", done.stdout)
        self.assertIn("D\t2\t2026-11-01", done.stdout)
        self.assertIn("3 superseded version(s) to disable", done.stdout)

    def test_apply_disables_only_enabled_versions_older_than_the_newest(self):
        done, calls = self.run_script("--apply")
        self.assertEqual(done.returncode, 0, done.stderr)
        got = sorted((next(a for a in c if a.startswith("--secret=")).split("=", 1)[1], c[3]) for c in calls
                     if c[:3] == ["secrets", "versions", "disable"])
        self.assertEqual(got, [("A", "1"), ("A", "2"), ("D", "2")])

    def test_a_secret_whose_newest_is_not_enabled_is_left_alone(self):
        done, calls = self.run_script("--apply")
        self.assertIn("C: newest version is DISABLED: left alone", done.stdout)
        self.assertFalse(any("--secret=C" in c for c in calls))

    def test_no_call_reads_a_value_or_destroys_a_version(self):
        for args in ((), ("--apply",)):
            _, calls = self.run_script(*args)
            for c in calls:
                self.assertNotIn("access", c)
                self.assertNotIn("destroy", c)
                self.assertIn(c[:2] if c[:2] == ["secrets", "list"] else c[:3],
                              (["secrets", "list"], ["secrets", "versions", "list"], ["secrets", "versions", "disable"]))


if __name__ == "__main__":
    unittest.main()
