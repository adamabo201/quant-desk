import subprocess
import tempfile
import unittest
from pathlib import Path

from ops.github import image_check as ic

ROOT = Path(__file__).resolve().parents[2]


class DockerIgnore(unittest.TestCase):
    RULES = ic.ignore_rules((ROOT / ".dockerignore").read_text())

    def test_the_repository_rules(self):
        for path, out in (("lab/trading/live.py", False), ("terminal/static/app.js", False), ("ops/jobs/alerts.py", False),
                          ("docs/releases/x.md", False), ("docs/wiki/Home.md", False), ("docs/wiki/Sessions/2026-11-09.md", False), ("docs/architecture/diagrams/runtime.svg", False), ("docs/architecture/diagrams/README.md", True), ("AGENTS.md", False), ("docs/decisions/LEDGER.md", False),
                          ("docs/decisions/0001.md", True), ("requirements.lock", False), ("requirements.txt", True),
                          ("ops/release.sh", True), ("tests/test_x.py", True), ("docs/operations/ops.md", True),
                          ("lab/__pycache__/live.cpython-312.pyc", True), ("terminal/.env.local", True),
                          (".git/HEAD", True), ("requirements-test.txt", True)):
            self.assertEqual(ic.ignored(path, self.RULES), out, path)

    def test_docker_matching(self):
        rules = ic.ignore_rules("# note\n*.md\n!README.md\ndata/\n/build\na?c\n[xy].txt\n")
        for path, out in (("x.md", True), ("README.md", False), ("sub/x.md", False), ("data/a/b", True),
                          ("build/x", True), ("abc", True), ("abbc", False), ("x.txt", True), ("z.txt", False)):
            self.assertEqual(ic.ignored(path, rules), out, path)


class Plan(unittest.TestCase):
    def test_the_production_dockerfile_replays(self):
        steps = ic.plan((ROOT / "Dockerfile").read_text(), ROOT)
        kinds = [k for k, _ in steps]
        self.assertEqual(kinds.count("pip"), 1)
        self.assertIn(("python", ["-m", "lab.predmarkets.forecast_review", "--check"]), steps)
        self.assertIn(("copy", (["terminal/"], "/app/terminal/")), steps)
        self.assertIn(("copy", (["ops/jobs/"], "/app/ops/jobs/")), steps)
        self.assertLess(kinds.index("pip"), kinds.index("python"))

    def test_only_the_final_stage_counts(self):
        steps = ic.plan("FROM node:22 AS n\nRUN npm ci\nFROM python:3.12\nWORKDIR /app\n", ROOT)
        self.assertEqual(steps, [("workdir", "/app")])

    def test_what_it_cannot_replay_fails(self):
        for text in ("FROM python:3.12\nHEALTHCHECK CMD true\n",
                     "FROM python:3.12\nRUN curl -sL x | sh\n",
                     "FROM python:3.12\nRUN apt-get install -y x && pip install y\n",
                     "FROM python:3.12\nRUN pip install x && curl y\n",
                     "FROM python:3.12\nRUN python3 -c 1; curl y\n",
                     'FROM python:3.12\nCOPY ["a", "b"]\n',
                     # risk review of #1470: nothing may hide in a skipped apt line, and other stages are not seen
                     "FROM python:3.12\nRUN apt-get update; pip install evil\n",
                     "FROM python:3.12\nRUN apt-get update && apt-get install x | sh\n",
                     "FROM python:3.12\nRUN apt-get update || curl x\n",
                     "FROM python:3.12\nRUN apt-get install $(curl x)\n",
                     "FROM python:3.12\nRUN apt-get install x && rm -rf /tmp\n",
                     "FROM python:3.12\nRUN pip install x > /dev/null\n",
                     # the apt record is the one redirect, and only verbatim at the end of an apt-get RUN
                     "FROM python:3.12\nRUN apt-get install x && dpkg-query -W > /opt/other.txt\n",
                     "FROM python:3.12\nRUN pip install x && dpkg-query -W > /opt/apt-packages.txt\n",
                     "FROM python:3.12\nRUN apt-get install x && curl y && dpkg-query -W > /opt/apt-packages.txt\n",
                     "FROM python:3.12\nCOPY --from=b requirements.txt ./\n",
                     "FROM python:3.12\nUSER app\n",
                     "FROM python:3.12\nADD x /app/\n"):
            with self.subTest(text), self.assertRaises(ValueError):
                ic.plan(text, ROOT)

    def test_env_forms(self):
        steps = ic.plan('FROM python:3.12\nENV A=1 B="two words"\nENV LEGACY some value\n', ROOT)
        self.assertEqual(steps, [("env", ("A", "1")), ("env", ("B", "two words")), ("env", ("LEGACY", "some value"))])

    def test_copy_ownership_flags_are_plain_copies(self):
        steps = ic.plan("FROM python:3.12\nWORKDIR /app\nCOPY --chown=1:1 --chmod=644 lab/ ./lab/\n", ROOT)
        self.assertEqual(steps[-1], ("copy", (["lab/"], "/app/lab/")))

    def test_the_instructions_accepted_without_a_step_are_deliberate(self):
        # FROM, EXPOSE, ENTRYPOINT, CMD, ARG and LABEL plan nothing; widening this set is a decision (risk review
        # of #1470). CMD stays unchecked: the deploy's /healthz check catches a wrong start command.
        self.assertEqual(ic.KNOWN - {"RUN", "WORKDIR", "COPY", "ENV"},
                         {"FROM", "EXPOSE", "ENTRYPOINT", "CMD", "ARG", "LABEL"})
        text = 'FROM python:3.12\nARG X=1\nLABEL a=b\nEXPOSE 80\nENTRYPOINT ["tini"]\nCMD ["python3"]\n'
        self.assertEqual(ic.plan(text, ROOT), [])

    def test_continuations_and_comments(self):
        text = "FROM python:3.12\n# c\nRUN apt-get update \\\n  # inner\n  && apt-get install -y tini\n"
        self.assertEqual([k for k, _ in ic.plan(text, ROOT)], ["skip"])


class Run(unittest.TestCase):
    def tree(self, d, service, ignore="**\n!terminal/**\n"):
        root = Path(d)
        (root / "terminal").mkdir()
        (root / "lab").mkdir()
        (root / "lab" / "__init__.py").write_text("")
        (root / "lab" / "helper.py").write_text("X = 1\n")
        (root / "terminal" / "service.py").write_text(service)
        (root / ".dockerignore").write_text(ignore)
        (root / "Dockerfile").write_text("FROM python:3.12\nWORKDIR /app\nCOPY terminal/ ./terminal/\n")
        return root

    def test_the_service_imports_from_the_copied_tree(self):
        with tempfile.TemporaryDirectory() as d:
            root = self.tree(d, "JOB_FNS = {'a': 1}\n")
            ic.run(ic.plan((root / "Dockerfile").read_text(), root), root)

    def test_a_file_the_image_leaves_out_fails(self):
        # lab/ is in the checkout but not COPYd: the import must not find it.
        with tempfile.TemporaryDirectory() as d:
            root = self.tree(d, "import lab.helper\nJOB_FNS = {}\n")
            with self.assertRaises(subprocess.CalledProcessError):
                ic.run(ic.plan((root / "Dockerfile").read_text(), root), root)

    def test_the_import_has_no_network(self):
        with tempfile.TemporaryDirectory() as d:
            root = self.tree(d, "import socket\nsocket.create_connection(('127.0.0.1', 9))\nJOB_FNS = {}\n")
            with self.assertRaises(subprocess.CalledProcessError):
                ic.run(ic.plan((root / "Dockerfile").read_text(), root), root)


if __name__ == "__main__":
    unittest.main()
