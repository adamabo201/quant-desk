"""Where the workflows run since the GCP runner pools went (#3484, #3502): PR jobs on the owner's PC (label pc), deploys and the
weekly hygiene run on GitHub-hosted runners."""
import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class RenderSmokeOnThePc(unittest.TestCase):
    def test_render_smoke_runs_on_ready_ui_pull_requests_within_runner_budget(self):
        smoke = (ROOT / ".github" / "workflows" / "render-smoke.yml").read_text(encoding="utf-8")
        self.assertIn("pull_request:", smoke)
        self.assertIn("- 'terminal/static/**'", smoke)
        self.assertIn("if: ${{ !github.event.pull_request.draft }}", smoke)
        self.assertIn("    runs-on: pc\n", smoke)


class DeployOffTheSharedRunner(unittest.TestCase):
    """#2513: the deploy job holds desk-deployer's token and issues: write, so it never runs on a self-hosted runner
    that also runs PR jobs (the same rule as alerts.yml)."""

    def test_deploy_runs_on_a_github_hosted_runner(self):
        text = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"(?m)^\s*runs-on:\s*(.+?)\s*$", text), ["ubuntu-24.04-arm"])
        self.assertNotIn("CI_RUNS_ON", text)
        self.assertNotIn("CI_LIGHT_RUNS_ON", text)

    def test_the_deploy_signs_in_with_githubs_oidc_token_never_a_metadata_server(self):
        text = (ROOT / "ops" / "gcp" / "cd.sh").read_text(encoding="utf-8")
        self.assertNotIn("metadata.google.internal", text)
        self.assertIn("ACTIONS_ID_TOKEN_REQUEST_TOKEN", text)


def hygiene_jobs():
    text = (ROOT / ".github" / "workflows" / "hygiene.yml").read_text(encoding="utf-8")
    return text, dict(re.findall(r"(?ms)^  ([a-z-]+):\n(.*?)(?=^  [a-z-]+:\n|\Z)", text.split("\njobs:\n", 1)[1]))


class HygieneOnThePc(unittest.TestCase):
    """#3478: hygiene runs on the owner's PC; the weekly scheduled run takes GitHub's ARM runner so it runs while the PC
    is off. The GCP pools' runner-isolation and runner-version jobs went with the pools."""

    def test_pr_and_push_runs_on_the_pc_the_weekly_run_on_arm(self):
        _, jobs = hygiene_jobs()
        self.assertEqual(sorted(jobs), ["pip-audit", "secrets", "terraform"])
        for name in ("secrets", "pip-audit"):
            self.assertIn("    runs-on: ${{ github.event_name == 'schedule' && 'ubuntu-24.04-arm' || 'pc' }}\n",
                          jobs[name], name)
        self.assertIn("    runs-on: pc\n", jobs["terraform"])
        self.assertIn("github.event_name == 'pull_request'", jobs["terraform"])   # never on the schedule

    def test_the_zips_open_without_unzip(self):
        # The PC's WSL has no unzip, and a job has no root to install it.
        _, jobs = hygiene_jobs()
        self.assertNotRegex(jobs["terraform"], r"(?m)^\s+unzip\b")
        self.assertEqual(jobs["terraform"].count("python3 -m zipfile -e"), 2)
        self.assertIn('chmod 0755 "$tf" "$lint"', jobs["terraform"])

    def test_pip_audit_and_terraform_start_only_when_their_inputs_changed(self):
        # #3170: an empty pip-audit or terraform job still held the one light runner for a full-history checkout.
        _, jobs = hygiene_jobs()
        self.assertIn("requirements: ${{ steps.diff.outputs.requirements }}", jobs["secrets"])
        self.assertIn("terraform: ${{ steps.diff.outputs.terraform }}", jobs["secrets"])
        self.assertLess(jobs["secrets"].index("id: diff"), jobs["secrets"].index("name: gitleaks"))  # set before a leak fails
        for name, flag in (("pip-audit", "requirements"), ("terraform", "terraform")):
            self.assertIn("    needs: secrets\n", jobs[name], name)
            self.assertIn("always() && ", jobs[name], name)
            self.assertIn(f"needs.secrets.outputs.{flag} == 'true'", jobs[name], name)
            self.assertNotIn("steps.diff", jobs[name], name)

    def test_the_change_detection_names_each_input(self):
        _, jobs = hygiene_jobs()
        body = jobs["secrets"].split("id: diff", 1)[1].split("name: gitleaks", 1)[0]
        script = "\n".join(line[10:] for line in body.split("run: |\n", 1)[1].splitlines())
        cases = {("requirements.txt",): ("true", "false"), ("requirements-test.txt", "README.md"): ("true", "false"),
                 ("terraform/envs/prod/main.tf",): ("false", "true"), ("docs/x.md", "lab/requirements.txt"): ("false", "false")}
        for files, (req, tf) in cases.items():
            with self.subTest(files=files), tempfile.TemporaryDirectory() as d:
                git = Path(d) / "git"
                git.write_text("#!/bin/bash\nprintf '%s\\n' " + " ".join(files) + "\n")
                git.chmod(0o755)
                out = Path(d) / "out"
                subprocess.run(["bash", "-c", script], check=True, stdout=subprocess.DEVNULL,
                               env={"PATH": f"{d}:/usr/bin:/bin", "BASE": "b", "HEAD": "h", "GITHUB_OUTPUT": str(out)})
                self.assertEqual(out.read_text().split(), [f"requirements={req}", f"terraform={tf}"])
        with tempfile.TemporaryDirectory() as d:  # not a PR: audit everything
            out = Path(d) / "out"
            subprocess.run(["bash", "-c", script], check=True, stdout=subprocess.DEVNULL,
                           env={"PATH": "/usr/bin:/bin", "BASE": "", "GITHUB_OUTPUT": str(out)})
            self.assertEqual(out.read_text().split(), ["requirements=true"])


    def test_a_push_to_develop_or_main_runs_the_secrets_scan_alone(self):
        # #3168: a cancelled or skipped PR hygiene run left merged commits unscanned until the weekly run.
        text, jobs = hygiene_jobs()
        on = text.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertIn("  push:\n    branches: [develop, main]", on)
        cond = {name: re.search(r"(?m)^    if: (.+)$", job).group(1) for name, job in jobs.items()}
        self.assertNotIn("github.event_name != 'push'", cond["secrets"])
        self.assertIn("BASE: ${{ github.event.pull_request.base.sha || github.event.before }}", jobs["secrets"])
        self.assertIn("HEAD: ${{ github.event.pull_request.head.sha || github.sha }}", jobs["secrets"])
        self.assertIn("github.event_name != 'push'", cond["pip-audit"])
        self.assertIn("github.event_name == 'pull_request'", cond["terraform"])


if __name__ == "__main__":
    unittest.main()
