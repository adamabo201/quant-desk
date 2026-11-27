"""ops/gcp/terraform_identity.py, desk-terraform's project roles outside terraform (#2233, IAM plan step 2).

A fake gcloud keeps a policy in a JSON file and logs every call, so the tests see what the script would do to the
project: the dry run only reads, --apply adds before it removes and never grants an owner-equivalent role or an
unconditioned projectIamAdmin, a second run changes nothing, --restore puts the 2026-11-11 set back, and the
condition's role list matches what terraform/*.tf grants to other accounts.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "ops" / "gcp" / "terraform_identity.py"
sys.path.insert(0, str(SCRIPT.parent))
import terraform_identity as ti  # noqa: E402

PROJECT = "proj-test"
MEMBER = f"serviceAccount:desk-terraform@{PROJECT}.iam.gserviceaccount.com"
FAKE = r'''import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(args) + "\n")
path = os.environ["FAKE_POLICY"]
policy = json.load(open(path, encoding="utf-8"))
if args[:2] == ["projects", "get-iam-policy"]:
    print(json.dumps(policy))
    sys.exit(0)
opt = dict(a[2:].split("=", 1) for a in args if a.startswith("--") and "=" in a)
cond = None
if "condition-from-file" in opt:
    cond = json.load(open(opt["condition-from-file"], encoding="utf-8"))
key = lambda b: (b["role"], (b.get("condition") or {}).get("expression", ""))
want = (opt["role"], (cond or {}).get("expression", ""))
match = [b for b in policy["bindings"] if key(b) == want]
if args[1] == "add-iam-policy-binding":
    if match:
        match[0]["members"].append(opt["member"])
    else:
        policy["bindings"].append({"role": opt["role"], "members": [opt["member"]], **({"condition": cond} if cond else {})})
elif args[1] == "remove-iam-policy-binding":
    if not match or opt["member"] not in match[0]["members"]:
        sys.exit("ERROR: policy binding with the specified principal, role, and condition not found!")
    match[0]["members"].remove(opt["member"])
    policy["bindings"] = [b for b in policy["bindings"] if b["members"]]
json.dump(policy, open(path, "w", encoding="utf-8"))
'''


class TerraformIdentity(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "gcloud.py").write_text(FAKE, encoding="utf-8")
        self.policy = self.tmp / "policy.json"
        self.log = self.tmp / "calls.log"
        self.write_policy([(r, None) for r in ti.RESTORE] + [("roles/logging.logWriter", None, "other@x")])

    def write_policy(self, bindings):
        out = [{"role": b[0], "members": [b[2] if len(b) > 2 else MEMBER], **({"condition": b[1]} if b[1] else {})}
               for b in bindings]
        self.policy.write_text(json.dumps({"bindings": out}), encoding="utf-8")
        self.log.write_text("", encoding="utf-8")

    def run_script(self, *args):
        env = {**os.environ, "PROJECT": PROJECT, "FAKE_LOG": str(self.log), "FAKE_POLICY": str(self.policy),
               "GCLOUD": f'"{Path(sys.executable).as_posix()}" "{(self.tmp / "gcloud.py").as_posix()}"'}
        return subprocess.run([sys.executable, str(SCRIPT), *args], env=env, capture_output=True, text=True)

    def calls(self):
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def held(self):
        policy = json.loads(self.policy.read_text(encoding="utf-8"))
        return {(b["role"], (b.get("condition") or {}).get("title")) for b in policy["bindings"]
                if MEMBER in b["members"]}

    def test_dry_run_only_reads(self):
        p = self.run_script()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("7 to add, 3 to remove (dry run)", p.stdout)
        self.assertEqual([c[:2] for c in self.calls()], [["projects", "get-iam-policy"]])

    def test_apply_reaches_target_adds_first_and_never_grants_owner_equivalents(self):
        p = self.run_script("--apply")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.held(), {(r, None) for r in ti.TARGET} | {(ti.IAM_ADMIN, ti.TITLE)})
        verbs = [c[1] for c in self.calls() if c[1] != "get-iam-policy"]
        self.assertEqual(verbs, sorted(verbs))  # every add-... before any remove-...
        for c in self.calls():
            if c[1] != "add-iam-policy-binding":
                continue
            role = next(a.split("=", 1)[1] for a in c if a.startswith("--role="))
            self.assertNotIn(role, {"roles/owner", "roles/editor", "roles/iam.roleAdmin"})
            if role == ti.IAM_ADMIN:
                self.assertTrue(any(a.startswith("--condition-from-file=") for a in c), c)
        policy = json.loads(self.policy.read_text(encoding="utf-8"))
        others = [b for b in policy["bindings"] if "other@x" in b["members"]]
        self.assertEqual(len(others), 1)  # another account's binding is untouched
        self.assertEqual(self.run_script("--apply").stdout.splitlines()[0],
                         f"desk-terraform on {PROJECT}: 0 to add, 0 to remove")

    def test_restore_puts_the_old_set_back(self):
        self.run_script("--apply")
        p = self.run_script("--restore", "--apply")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.held(), {(r, None) for r in ti.RESTORE})

    def test_a_changed_role_list_replaces_the_old_condition(self):
        old = {**ti.grant_condition(PROJECT), "expression": "api.getAttribute('x', []).hasOnly(['roles/a'])"}
        self.write_policy([(r, None) for r in ti.TARGET] + [(ti.IAM_ADMIN, old)])
        p = self.run_script("--apply")
        self.assertEqual(p.returncode, 0, p.stderr)
        policy = json.loads(self.policy.read_text(encoding="utf-8"))
        exprs = [b["condition"]["expression"] for b in policy["bindings"] if b["role"] == ti.IAM_ADMIN]
        self.assertEqual(exprs, [ti.grant_condition(PROJECT)["expression"]])

    def test_guard_refuses_an_unconditioned_iam_admin_or_editor(self):
        for bad in ([(ti.IAM_ADMIN, None)], [("roles/editor", None)], [("roles/owner", None)]):
            with self.assertRaises(SystemExit):
                ti.check_target(bad)
        ti.check_target([(ti.IAM_ADMIN, ti.grant_condition(PROJECT))])

    def test_grantable_matches_the_project_roles_terraform_grants_to_others(self):
        # Every root (project IAM lives in terraform/global since reorg T3a), never a local .terraform cache.
        files = [p for p in sorted((ROOT / "terraform").rglob("*.tf")) if ".terraform" not in p.parts]
        text = "\n".join(p.read_text(encoding="utf-8") for p in files)
        custom = dict(re.findall(r'resource "google_project_iam_custom_role" "(\w+)" \{[^}]*?role_id\s*=\s*"(\w+)"',
                                 text, re.S))
        granted = set()
        for body in re.findall(r'resource "google_project_iam_member" "\w+" \{(.*?)\n\}', text, re.S):
            self.assertNotIn("google_service_account.terraform.", body,
                             "desk-terraform's own project roles belong in ops/gcp/terraform_identity.py")
            each = re.search(r"for_each\s*=\s*toset\(\[(.*?)\]\)", body, re.S)
            roles = re.findall(r'"(roles/[\w.]+)"', each.group(1)) if each else []
            literal = re.search(r'role\s*=\s*"(roles/[\w.]+)"', body)
            ref = re.search(r"role\s*=\s*google_project_iam_custom_role\.(\w+)\.id", body)
            granted |= set(roles) | ({literal.group(1)} if literal else set())
            if ref:
                granted.add(f"projects/{{project}}/roles/{custom[ref.group(1)]}")
        self.assertEqual(granted, set(ti.GRANTABLE))


if __name__ == "__main__":
    unittest.main()
