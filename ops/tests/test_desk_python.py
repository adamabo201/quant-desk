"""ops/desk_python.sh: the one Python resolution ops/release.sh and ops/live_smoke.sh share (#3626)."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / "ops/desk_python.sh"


def fake_python(path, linux=True):
    """A stand-in that answers the platform probe as Linux (exit 0) or as Windows Python would (exit 1)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\nexit {0 if linux else 1}\n")
    path.chmod(0o755)
    return str(path)


class DeskPython(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="desk-python-"))
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(self.tmp)]))

    def resolve(self, *candidates, desk_python=None):
        env = {k: v for k, v in os.environ.items() if k != "DESK_PYTHON"}
        if desk_python is not None:
            env["DESK_PYTHON"] = desk_python
        script = f'. "{HELPER}"; desk_python test "$@"; rc=$?; echo "rc=$rc PY=${{PY:-}}"'
        r = subprocess.run(["bash", "-c", script, "bash", *candidates], env=env, capture_output=True, text=True)
        return r.stdout.strip().splitlines()

    def test_desk_python_wins_over_every_candidate(self):
        venv = fake_python(self.tmp / ".venv/bin/python")
        override = fake_python(self.tmp / "override/python")
        self.assertEqual(self.resolve(venv, desk_python=override), [f"rc=0 PY={override}"])

    def test_a_desk_python_that_is_not_linux_is_refused_not_passed_over(self):
        venv = fake_python(self.tmp / ".venv/bin/python")
        windows = fake_python(self.tmp / "win/python", linux=False)
        out = self.resolve(venv, desk_python=windows)
        self.assertEqual(out, [f"test: DESK_PYTHON={windows} is not a working Linux Python", "rc=2 PY="])

    def test_the_first_working_candidate_in_order(self):
        venv = fake_python(self.tmp / ".venv/bin/python")
        desk = fake_python(self.tmp / "home/.venvs/desk/bin/python")
        self.assertEqual(self.resolve(venv, desk), [f"rc=0 PY={venv}"])

    def test_a_fresh_clone_without_a_venv_falls_back_to_the_next_candidate(self):
        missing = str(self.tmp / ".venv/bin/python")
        windows = fake_python(self.tmp / "main/.venv/bin/python", linux=False)
        desk = fake_python(self.tmp / "home/.venvs/desk/bin/python")
        self.assertEqual(self.resolve(missing, windows, desk), [f"rc=0 PY={desk}"])

    def test_no_working_python_is_one_line_naming_what_was_tried(self):
        missing = str(self.tmp / ".venv/bin/python")
        windows = fake_python(self.tmp / "win/python", linux=False)
        out = self.resolve(missing, windows)
        self.assertEqual(out, [f"test: no Linux Python found (tried {missing} {windows}; set DESK_PYTHON)", "rc=2 PY="])

    def test_both_scripts_use_this_copy_and_keep_no_variant_of_their_own(self):
        for script in ("ops/release.sh", "ops/live_smoke.sh"):
            text = (ROOT / script).read_text()
            self.assertIn('. "$ROOT/ops/desk_python.sh"', text, script)
            self.assertNotIn("linux_py()", text, script)
            self.assertNotIn("sys.platform", text, script)


if __name__ == "__main__":
    unittest.main()
