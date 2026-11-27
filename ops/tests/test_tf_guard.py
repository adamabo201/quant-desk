"""ops/gcp/tf_guard.py and .github/workflows/infra.yml: what applies after a release without the owner, and what waits
(run: python -m tests.parallel --start ops)."""
import base64
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'gcp'))
import tf_guard  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


def plan(*changes):
    return {"resource_changes": [{"address": a, "change": {"actions": list(acts)}} for a, acts in changes]}


class Guard(unittest.TestCase):
    def run_guard(self, p):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(p, f)
        self.addCleanup(os.unlink, f.name)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = tf_guard.main([f.name])
        return code, out.getvalue()

    def test_creates_and_updates_apply_on_their_own(self):
        code, out = self.run_guard(plan(("google_compute_firewall.prod_web", ["update"]),
                                        ("google_service_account.terraform", ["create"]),
                                        ("google_storage_bucket.data", ["no-op"])))
        self.assertEqual(code, 0, out)
        self.assertIn("2 change(s)", out)

    def test_a_runner_template_replace_waits_now_the_pools_are_gone(self):
        # #3502: the runner templates' allow-list went with the pools, so no replace applies alone in any root.
        self.assertFalse(hasattr(tf_guard, "ALLOW_REPLACE"))
        for address in ("google_compute_instance_template.ci_light[0]",
                        "module.ci_light[0].google_compute_instance_template.this"):
            self.assertEqual(tf_guard.waits(address, ["create", "delete"], "legacy"), "replace", address)

    def test_a_destroy_or_replace_elsewhere_waits(self):
        for actions in (["delete"], ["delete", "create"], ["create", "delete"]):
            code, out = self.run_guard(plan(("google_iam_workload_identity_pool.github", actions)))
            self.assertEqual(code, 3, actions)
            self.assertIn("Waits for the owner", out)

    def test_any_change_to_the_production_vm_or_its_disk_waits(self):
        for address in ("google_compute_instance.prod", "google_compute_disk.prod_data"):
            self.assertEqual(self.run_guard(plan((address, ["update"])))[0], 3, address)

    def test_an_unreadable_plan_applies_nothing(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(tf_guard.main(["/nonexistent/plan.json"]), 2)
            self.assertEqual(tf_guard.main([]), 2)
            self.assertEqual(tf_guard.main(["--root", "nowhere", "/nonexistent/plan.json"]), 2)
            self.assertEqual(tf_guard.main(["--root"]), 2)


FIXTURES = ROOT / "ops" / "tests" / "fixtures" / "tf_guard"


def fixture(name, renames=None):
    """A plan JSON made offline by Terraform 1.16.7 (fixtures/tf_guard/README.md), its terraform_data addresses
    renamed to the google addresses a test needs: the action shapes (forget, importing) are terraform's own."""
    p = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    for rc in p["resource_changes"]:
        rc["address"] = (renames or {}).get(rc["address"], rc["address"])
    return p


class Roots(unittest.TestCase):
    """Reorg T0: module prefixes, `forget`, imports and the per-root rules of `--root`."""

    def run_root(self, root, p):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(p, f)
        self.addCleanup(os.unlink, f.name)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = tf_guard.main(["--root", root, f.name])
        return code, out.getvalue()

    def test_the_fixtures_hold_terraforms_own_action_shapes(self):
        mixed = {rc["address"]: rc["change"]["actions"] for rc in fixture("mixed")["resource_changes"]}
        self.assertEqual(mixed["terraform_data.forgotten"], ["forget"])
        self.assertEqual(mixed["terraform_data.replaced"], ["delete", "create"])
        (imp,) = fixture("imports")["resource_changes"]
        self.assertEqual((imp["change"]["actions"], imp["change"]["importing"]), (["no-op"], {"id": "fixture"}))
        self.assertEqual(fixture("imports")["terraform_version"], "1.16.7")

    def test_a_forget_from_a_removed_block_waits_in_every_root(self):
        p = fixture("mixed", {"terraform_data.forgotten": "google_service_account.runtime"})
        for root in tf_guard.ROOTS:
            code, out = self.run_root(root, p)
            self.assertEqual(code, 3, root)
            self.assertIn("`google_service_account.runtime` (", out)
        self.assertEqual(tf_guard.waits("google_service_account.runtime", ["forget"], "legacy"), "forget")
        self.assertEqual(tf_guard.waits("google_service_account.runtime", ["forget"]), "forget")  # no --root: legacy

    def test_a_module_prefixed_protected_address_waits(self):
        for address in ("module.desk_vm.google_compute_instance.prod", "module.desk_vm.google_compute_disk.prod_data",
                        "module.a[0].module.b[\"x\"].google_compute_disk.d", "google_storage_bucket.backups",
                        "google_storage_bucket.tfstate", "module.x.google_storage_bucket.backups"):
            self.assertEqual(self.run_root("legacy", plan((address, ["update"])))[0], 3, address)
        # `this` is the VM only inside the prod root's modules/desk_vm.
        self.assertEqual(tf_guard.waits("module.desk_vm.google_compute_instance.this", ["update"], "prod"),
                         "production VM, disk or a protected bucket")
        self.assertIsNone(tf_guard.waits("module.x.google_compute_instance.this", ["update"], "legacy"))
        self.assertIsNone(tf_guard.waits("google_storage_bucket.data", ["update"], "legacy"))

    def test_global_and_prod_wait_on_any_change_imports_included(self):
        for root in ("global", "prod"):
            for p in (plan(("google_monitoring_dashboard.desk_health", ["update"])),
                      plan(("google_service_account.deployer", ["create"])),
                      fixture("imports", {"terraform_data.imported": "google_service_account.deployer"})):
                code, out = self.run_root(root, p)
                self.assertEqual(code, 3, (root, out))
                self.assertIn(f"any change in the {root} root", out)

    def test_a_no_changes_plan_applies_in_every_root(self):
        quiet = plan(("google_service_account.deployer", ["no-op"]), ("data.google_project.this", ["read"]))
        for root in tf_guard.ROOTS:
            code, out = self.run_root(root, quiet)
            self.assertEqual(code, 0, root)
            self.assertIn("nothing to change", out)

    def test_legacy_applies_creates_and_updates_alone(self):
        self.assertEqual(self.run_root("legacy", plan(("google_storage_bucket_iam_member.backups", ["create"]),
                                                      ("google_storage_bucket.data", ["update"])))[0], 0)

    def test_an_import_only_plan_applies_in_legacy(self):
        p = fixture("imports", {"terraform_data.imported": "google_service_account.deployer"})
        code, out = self.run_root("legacy", p)
        self.assertEqual(code, 0, out)
        self.assertIn("`google_service_account.deployer`: import", out)

    def test_the_ci_and_staging_roots_are_gone_and_apply_nothing(self):
        # Each root was deleted once its destroy was applied (2026-11-24; ci #3505, staging tag infra/staging-last):
        # `--root ci` and `--root staging` are unknown (exit 2).
        for root in ("ci", "staging"):
            self.assertNotIn(root, tf_guard.ROOTS)
            self.assertFalse((ROOT / "terraform" / "envs" / root).exists(), root)
            self.assertEqual(self.run_root(root, plan(("google_service_account.deployer", ["no-op"])))[0], 2, root)
        self.assertFalse((ROOT / "terraform" / "modules" / "cloud_run_desk").exists())
        self.assertFalse((ROOT / "terraform" / "staging_moved.tf").exists())

    def test_the_mixed_fixture_waits_and_names_each_held_change(self):
        code, out = self.run_root("legacy", fixture("mixed"))
        self.assertEqual(code, 3)
        self.assertIn("5 change(s)", out)  # created, deleted, forgotten, replaced, updated; kept is a no-op
        for held in ("`terraform_data.deleted` (destroy)", "`terraform_data.forgotten` (forget)",
                     "`terraform_data.replaced` (replace)"):
            self.assertIn(held, out)
        self.assertNotIn("`terraform_data.created` (", out)
        self.assertNotIn("`terraform_data.updated` (", out)


class RemoteApproval(unittest.TestCase):
    """#3250: the owner approves one held plan by its hash and his authenticator's code, from an infra.yml dispatch."""
    SECRET = base64.b32encode(b"12345678901234567890").decode()   # RFC 6238's test key, built here
    HELD = plan(("google_project_iam_member.deployer", ["update"]))

    def env(self, **over):
        digest = tf_guard.plan_hash(self.HELD, "global")
        base = {"APPROVE_PLAN_SHA256": digest, "APPROVE_CODE": "287082", "INFRA_APPROVAL_TOTP": self.SECRET,
                "APPROVER": "owner", "GITHUB_ACTOR": "owner", "GITHUB_TRIGGERING_ACTOR": "owner",
                "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/main", "GITHUB_RUN_ATTEMPT": "1",
                "APPROVE_RUN_CREATED": "59", "APPROVE_OTHER_DISPATCHES": "0", "APPROVE_PREVIOUS_LISTED": "1",
                "APPROVE_STEP_FREE": "1"}
        return digest, {k: v for k, v in (base | over).items() if v is not None}

    def test_the_code_is_the_authenticators(self):
        self.assertEqual(tf_guard.totp(self.SECRET, 59), "287082")          # RFC 6238 appendix B: 94287082 at T=59
        self.assertEqual(tf_guard.totp(self.SECRET, 1111111109), "081804")  # 07081804
        spaced = " ".join(self.SECRET.lower()[i:i + 4] for i in range(0, 32, 4))
        self.assertEqual(tf_guard.totp(spaced, 59), "287082")  # as an authenticator app shows a seed

    def test_the_hash_is_of_the_changes_and_the_root(self):
        a = {"resource_changes": [
            {"address": "x.a", "change": {"actions": ["update"], "before": {"n": 1}, "after": {"n": 2}}},
            {"address": "x.b", "change": {"actions": ["no-op"], "before": {"t": "09:00"}, "after": {"t": "09:00"}}}]}
        same = {"resource_changes": [{"address": "x.b", "change": {"actions": ["read"], "after": {"t": "09:05"}}}, a["resource_changes"][0]]}
        other = json.loads(json.dumps(a))
        other["resource_changes"][0]["change"]["after"]["n"] = 3
        digest = tf_guard.plan_hash(a, "global")
        self.assertRegex(digest, r"^[0-9a-f]{64}$")
        self.assertEqual(tf_guard.plan_hash(same, "global"), digest)      # order and unchanged rows do not count
        self.assertNotEqual(tf_guard.plan_hash(other, "global"), digest)  # a different value does
        self.assertNotEqual(tf_guard.plan_hash(a, "prod"), digest)        # the same changes in another root do
        for field, value in (("deposed", "byte1234"), ("provider_name", "registry.terraform.io/hashicorp/other")):
            twin = json.loads(json.dumps(a))
            twin["resource_changes"][0][field] = value   # a deposed object, another provider: not the same change
            self.assertNotEqual(tf_guard.plan_hash(twin, "global"), digest, field)

    def test_the_owners_hash_and_code_approve_exactly_this_plan(self):
        digest, env = self.env()
        self.assertEqual(tf_guard.approval(digest, env)[0], 0)
        for created in ("29", "89"):   # the phone's clock one step either side of the run's start
            self.assertEqual(tf_guard.approval(digest, self.env(APPROVE_RUN_CREATED=created)[1])[0], 0, created)

    def test_a_hash_of_another_plan_leaves_this_one_held(self):
        digest, env = self.env(APPROVE_PLAN_SHA256=tf_guard.plan_hash(self.HELD, "prod"))
        self.assertEqual(tf_guard.approval(digest, env)[0], 3)

    def test_everything_else_is_refused(self):
        digest, _ = self.env()
        refused = {
            "a prefix of the hash": {"APPROVE_PLAN_SHA256": digest[:12]},
            "the hash in capitals": {"APPROVE_PLAN_SHA256": digest.upper()},
            "a wrong code": {"APPROVE_CODE": "000000"},
            "no code": {"APPROVE_CODE": None},
            "a code that is not six digits": {"APPROVE_CODE": "287082 "},
            "a code from five minutes away": {"APPROVE_RUN_CREATED": "359"},
            "no secret": {"INFRA_APPROVAL_TOTP": None},
            "a secret that is not base32": {"INFRA_APPROVAL_TOTP": "not base32!"},
            "a push": {"GITHUB_EVENT_NAME": "push"},
            "a branch": {"GITHUB_REF": "refs/heads/develop"},
            "a re-run of an approved run": {"GITHUB_RUN_ATTEMPT": "2"},
            "another actor": {"GITHUB_ACTOR": "someone"},
            "a re-run started by another": {"GITHUB_TRIGGERING_ACTOR": "someone"},
            "no approver configured": {"APPROVER": None},
            "a second dispatch typed after the first": {"APPROVE_OTHER_DISPATCHES": "1"},
            "an unread run list": {"APPROVE_RUN_CREATED": None},
            "a code already used": {"APPROVE_STEP_FREE": None},
            "a marker that could not be written": {"APPROVE_STEP_FREE": "0"},
            "a deleted run just before this one": {"APPROVE_PREVIOUS_LISTED": "0"},
            "an unread previous run": {"APPROVE_PREVIOUS_LISTED": None},
        }
        for name, over in refused.items():
            with self.subTest(name):
                self.assertEqual(tf_guard.approval(digest, self.env(**over)[1])[0], 4)

    def cli(self, p, *args, env=None):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(p, f)
        self.addCleanup(os.unlink, f.name)
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("APPROVE", "INFRA_APPROVAL", "GITHUB_"))}
        return subprocess.run([sys.executable, str(ROOT / "ops" / "gcp" / "tf_guard.py"), *args, f.name],
                              capture_output=True, text=True, env=clean | (env or {}))

    def test_a_held_plan_prints_its_hash_and_the_command_decides(self):
        digest, env = self.env()
        held = self.cli(self.HELD, "--root", "global")
        self.assertEqual(held.returncode, 3)
        self.assertIn(f"Plan sha256 (global): `{digest}`", held.stdout)
        self.assertEqual(self.cli(self.HELD, "--root", "global", "--approve", env=env).returncode, 0)
        refused = self.cli(self.HELD, "--root", "global", "--approve", env=env | {"APPROVE_CODE": "111111"})
        self.assertEqual(refused.returncode, 4)
        self.assertNotIn("111111", refused.stdout + refused.stderr)   # the code is never printed
        self.assertNotIn(self.SECRET, refused.stdout + refused.stderr)
        self.assertEqual(self.cli(self.HELD, "--root", "global", "--approve").returncode, 4)  # nothing typed
        free = plan(("google_storage_bucket.logs", ["create"]))
        self.assertEqual(self.cli(free, "--root", "legacy", "--approve", env=env).returncode, 4)  # not a held plan
        self.assertNotIn("Plan sha256", self.cli(free, "--root", "legacy").stdout)

    def test_the_workflow_puts_the_approval_in_no_env_and_no_secret(self):
        # the runner prints a step's env in the log, and a repository secret is readable from any branch's workflow
        text = (ROOT / ".github" / "workflows" / "infra.yml").read_text(encoding="utf-8")
        for name in ("approve_plan_sha256", "approve_code"):
            self.assertIn(f"      {name}:\n", text)
        self.assertIn("  APPROVER: example-user", text)
        jobs = text.split("\njobs:\n", 1)[1]
        for word in ("inputs.", "secrets.", "APPROVE_", "INFRA_APPROVAL_TOTP"):
            self.assertNotIn(word, jobs)
        sh = (ROOT / "ops" / "gcp" / "infra.sh").read_text(encoding="utf-8")
        self.assertIn("jq -r '.inputs.approve_code // \"\" | tostring' \"$GITHUB_EVENT_PATH\"", sh)
        self.assertLess(sh.index('[[ "$APPROVE_CODE" =~ ^[0-9]{6}$ ]]'), sh.index('echo "::add-mask::$APPROVE_CODE"'))
        tf = (ROOT / "terraform" / "global" / "infra_ci.tf").read_text(encoding="utf-8")
        self.assertIn('secret_id = "desk-infra-approval-totp"', tf)
        self.assertIn('member    = "serviceAccount:${google_service_account.terraform.email}"', tf)
        self.assertIn("TOTP_SECRET=desk-infra-approval-totp", sh)


class Workflow(unittest.TestCase):
    TEXT = (ROOT / ".github" / "workflows" / "infra.yml").read_text(encoding="utf-8")

    def test_it_runs_after_a_release_and_on_github_hosted_runners_only(self):
        self.assertIn("branches: [main]", self.TEXT)
        self.assertIn('"terraform/**"', self.TEXT)
        self.assertNotIn("CI_RUNS_ON", self.TEXT)          # never the self-hosted runner: it holds project rights
        self.assertIn("cancel-in-progress: false", self.TEXT)

    # Reorg phase T1: one job per root, in apply order; the flat root (legacy) last (.claude/plans/
    # 2026-11-11-repo-organization-terraform.md, defaults 5 and 6).
    ROOTS = (("global", "terraform/global"), ("prod", "terraform/envs/prod"), ("legacy", "terraform"))

    def jobs(self):
        body = self.TEXT.split("\njobs:\n", 1)[1]
        parts = re.split(r"^  ([a-z_]+):\n", body, flags=re.M)[1:]
        return dict(zip(parts[::2], parts[1::2]))

    def test_every_root_plans_in_apply_order_with_legacy_last(self):
        jobs = self.jobs()
        self.assertEqual([j for j in jobs if not j.endswith("_approved")], [r for r, _ in self.ROOTS])
        for root, path in self.ROOTS:
            self.assertIn(f"bash ops/gcp/infra.sh auto {path}\n", jobs[root])
        self.assertIn("needs: [global, global_approved]", jobs["prod"])
        self.assertIn("needs: [prod, prod_approved]", jobs["legacy"])
        for root in ("prod", "legacy"):  # a held root before it must be approved, not skipped past
            self.assertIn("|| needs.%s_approved.result == 'success')" % {"prod": "global", "legacy": "prod"}[root],
                          jobs[root])

    def test_a_held_plan_applies_only_through_the_owners_environment(self):
        jobs = self.jobs()
        self.assertEqual(sorted(j for j in jobs if j.endswith("_approved")),
                         ["global_approved", "legacy_approved", "prod_approved"])
        for root, path in self.ROOTS:
            approved = jobs[f"{root}_approved"]
            self.assertIn(f"needs.{root}.outputs.needs_approval == 'true' && vars.INFRA_APPROVAL_READY == 'true'",
                          approved)
            self.assertIn("name: infra-approval", approved)
            self.assertIn(f"bash ops/gcp/infra.sh approved {path}\n", approved)
        for name, job in jobs.items():
            if not name.endswith("_approved"):
                self.assertNotIn("infra-approval", job)
                self.assertNotIn("ops/gcp/infra.sh approved", job)

    def test_a_held_plan_turns_the_run_red_while_approval_is_off(self):
        # #2568: with INFRA_APPROVAL_READY false the approval job is skipped; a held plan must not end the run green.
        jobs = self.jobs()
        for root in ("global", "prod", "legacy"):
            step = jobs[root].split("Stop on a held plan while the approval job is off", 1)
            self.assertEqual(len(step), 2, root)
            self.assertIn("if: steps.apply.outputs.needs_approval == 'true' && vars.INFRA_APPROVAL_READY != 'true'",
                          step[1], root)
            self.assertIn(f"tf_guard holds the {root} plan", step[1])
            self.assertIn("exit 1", step[1], root)

    def test_each_root_has_its_own_state_prefix_and_tfvars(self):
        for root, path in self.ROOTS[:2]:
            d = ROOT / path
            prefix = "global" if root == "global" else f"envs/{root}"
            self.assertIn(f'prefix = "{prefix}"', (d / "versions.tf").read_text(encoding="utf-8"))
            self.assertTrue((d / f"{root}.tfvars").is_file(), d)
        self.assertIn('prefix = "desk"', (ROOT / "terraform" / "versions.tf").read_text(encoding="utf-8"))

    def test_the_script_maps_each_root_to_its_tfvars_and_guard_and_refuses_others(self):
        sh = (ROOT / "ops" / "gcp" / "infra.sh").read_text(encoding="utf-8")
        self.assertIn("terraform) ROOT=legacy; VARS=production.tfvars;;", sh)
        self.assertIn("terraform/global) ROOT=global; VARS=global.tfvars;;", sh)
        self.assertIn('tf_guard.py --root "$ROOT"', sh)
        self.assertIn('-var-file="$VARS"', sh)
        for args, said in ((["auto"], "usage"), (["auto", "terraform/modules"], "unknown terraform root"),
                           (["auto", "terraform/envs/ci"], "unknown terraform root"),  # the ci root is gone (#3505)
                           (["auto", "terraform/envs/staging"], "unknown terraform root"),  # staging's too
                           (["sometimes", "terraform"], "unknown mode")):  # refused before any sign-in
            r = subprocess.run(["bash", "ops/gcp/infra.sh", *args], cwd=ROOT, capture_output=True, text=True,
                               env={k: v for k, v in os.environ.items() if k != "GITHUB_OUTPUT"})
            self.assertEqual(r.returncode, 1, args)
            self.assertIn(said, r.stdout + r.stderr, args)

    def test_only_infra_yml_may_act_as_desk_terraform(self):
        tf = (ROOT / "terraform" / "global" / "infra_ci.tf").read_text(encoding="utf-8")
        self.assertIn("attribute.workflow_ref/${var.github_repo}/.github/workflows/infra.yml@refs/heads/main", tf)
        self.assertIn('"attribute.workflow_ref" = "assertion.job_workflow_ref"',
                      (ROOT / "terraform" / "global" / "deploy.tf").read_text(encoding="utf-8"))

    def test_the_script_applies_only_what_the_guard_allows(self):
        sh = (ROOT / "ops" / "gcp" / "infra.sh").read_text(encoding="utf-8")
        self.assertIn("auto/0/*|approved/0/*|approved/3/*|auto/3/0)", sh)  # the last: the owner's remote approval (#3250)
        self.assertIn('echo "needs_approval=true"', sh)
        self.assertIn("sha256sum -c", sh)

    def test_infra_waits_for_any_active_deploy_run_before_planning_or_applying(self):
        sh = (ROOT / "ops" / "gcp" / "infra.sh").read_text(encoding="utf-8")
        self.assertIn("actions: read", self.TEXT)
        self.assertIn("GH_TOKEN: ${{ github.token }}", self.TEXT)
        self.assertIn("actions/workflows/deploy.yml/runs", sh)
        self.assertLess(sh.index("wait_for_deploy\n"), sh.index("tf plan"))

    def test_prod_vm_enables_deletion_protection_and_rollback_doc_explains_replacement(self):
        vm = (ROOT / "terraform" / "prod_vm.tf").read_text(encoding="utf-8")
        block = vm[vm.index('resource "google_compute_instance" "prod"'):]
        self.assertIn("deletion_protection       = true", block)
        doc = (ROOT / "docs" / "operations" / "gcp.md").read_text(encoding="utf-8")
        self.assertIn("--no-deletion-protection", doc)


if __name__ == "__main__":
    unittest.main()
