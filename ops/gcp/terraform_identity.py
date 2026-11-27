#!/usr/bin/env python3
"""desk-terraform's project roles, held here and not in terraform, so the identity that applies terraform/ cannot edit
its own grants (#2233, plan .claude/plans/2026-11-11-iam-least-privilege.md step 2).

Owner only, with his own gcloud login; idempotent. Prints the change and changes nothing unless --apply is given:
    python3 ops/gcp/terraform_identity.py                       # the change to TARGET (dry run)
    python3 ops/gcp/terraform_identity.py --apply               # adds what is missing first, then removes the rest
    python3 ops/gcp/terraform_identity.py --restore [--apply]   # back to the 2026-11-11 set (rollback)

TARGET replaces roles/editor with named roles for the resource types in terraform/*.tf and iam.roleAdmin with
iam.roleViewer (with roleAdmin it could add setIamPolicy to a custom role it may grant), and binds projectIamAdmin only
under a condition: it may change the project bindings of the GRANTABLE roles alone, the roles terraform/*.tf grants to
other accounts with google_project_iam_member (ops/tests/test_terraform_identity.py keeps the two lists equal). A new
such role in terraform needs a line here and an owner run before its release, else infra.yml stops on a 403.

Reads terraform/production.tfvars for the project (PROJECT overrides); GCLOUD overrides the gcloud command (tests).
Never reads a secret. Stdlib only.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
IAM_ADMIN = "roles/resourcemanager.projectIamAdmin"
TITLE = "desk-terraform-grantable-roles"
TARGET = (
    "roles/compute.admin",                   # prod VM, CI templates and groups, disks, address, network, firewalls, VM IAM
    "roles/monitoring.editor",               # alert policies, uptime check, dashboard, channels, the SLO
    "roles/logging.configWriter",            # log-based metrics
    "roles/pubsub.editor",                   # the alerts topic and subscription
    "roles/iam.serviceAccountUser",          # actAs: the VM, the runner templates and Cloud Run run as accounts
    "roles/iam.roleViewer",                  # reads the custom roles; changing one is an owner apply
    "roles/iam.serviceAccountAdmin",         # service accounts and their IAM
    "roles/iam.workloadIdentityPoolAdmin",   # the GitHub pool and provider
    "roles/secretmanager.admin",             # secret containers and their IAM (never their values)
    "roles/storage.admin",                   # buckets, their IAM, the tfstate bucket
    "roles/serviceusage.serviceUsageAdmin",  # the enabled APIs
    "roles/run.admin",                       # the Cloud Run service and its IAM
    "roles/artifactregistry.admin",          # the registries and their IAM
)
# The roles terraform/*.tf binds to other accounts at project level; `{project}` is filled in.
GRANTABLE = (
    "roles/aiplatform.user",
    "roles/cloudbuild.builds.editor",
    "roles/logging.logWriter",
    "roles/monitoring.metricWriter",
    "roles/pubsub.publisher",
    "roles/pubsub.subscriber",
    "roles/serviceusage.serviceUsageConsumer",
)
# What terraform/global/infra_ci.tf granted until #2233; --restore puts exactly this back.
RESTORE = (
    "roles/editor", IAM_ADMIN, "roles/iam.roleAdmin", "roles/iam.serviceAccountAdmin",
    "roles/iam.workloadIdentityPoolAdmin", "roles/secretmanager.admin", "roles/storage.admin",
    "roles/serviceusage.serviceUsageAdmin", "roles/run.admin", "roles/artifactregistry.admin",
)
NEVER = {"roles/owner", "roles/editor", "roles/iam.roleAdmin", "roles/iam.securityAdmin"}


def project_id() -> str:
    if os.environ.get("PROJECT"):
        return os.environ["PROJECT"]
    text = (ROOT / "terraform" / "production.tfvars").read_text(encoding="utf-8")
    m = re.search(r'^project_id\s*=\s*"([^"]+)"', text, re.M)
    if not m:
        sys.exit("no project_id in terraform/production.tfvars")
    return m.group(1)


def grant_condition(project: str) -> dict:
    roles = ", ".join(f"'{r.format(project=project)}'" for r in GRANTABLE)
    return {"title": TITLE,
            "description": "desk-terraform may change the project bindings of these roles only "
                           "(ops/gcp/terraform_identity.py)",
            "expression": f"api.getAttribute('iam.googleapis.com/modifiedGrantsByRole', []).hasOnly([{roles}])"}


def wanted(project: str, restore: bool) -> list[tuple[str, dict | None]]:
    if restore:
        return [(r, None) for r in RESTORE]
    return [(r, None) for r in TARGET] + [(IAM_ADMIN, grant_condition(project))]


def _gcloud(*args: str) -> str:
    cmd = shlex.split(os.environ.get("GCLOUD", "gcloud"))
    cmd[0] = shutil.which(cmd[0]) or cmd[0]  # gcloud.cmd on Windows
    return subprocess.run([*cmd, *args], check=True, capture_output=True, text=True).stdout


def current(project: str, member: str) -> list[tuple[str, dict | None]]:
    policy = json.loads(_gcloud("projects", "get-iam-policy", project, "--format=json") or "{}")
    return [(b["role"], b.get("condition")) for b in policy.get("bindings", []) if member in b.get("members", [])]


def _key(binding: tuple[str, dict | None]) -> tuple[str, str]:
    role, cond = binding
    return role, (cond or {}).get("expression", "")


def diff(have: list, want: list) -> tuple[list, list]:
    have_keys, want_keys = {_key(b) for b in have}, {_key(b) for b in want}
    return [b for b in want if _key(b) not in have_keys], [b for b in have if _key(b) not in want_keys]


def check_target(add: list) -> None:
    """--apply's guard: never owner-equivalent roles, never an unconditioned projectIamAdmin."""
    for role, cond in add:
        if role in NEVER or (role == IAM_ADMIN and not cond):
            sys.exit(f"refused: {role}{'' if cond else ' unconditioned'} is not part of TARGET's design")


def _change(verb: str, project: str, member: str, binding: tuple[str, dict | None]) -> None:
    role, cond = binding
    if not cond:
        _gcloud("projects", verb, project, f"--member={member}", f"--role={role}", "--condition=None", "--quiet",
                "--format=none")
        return
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump({k: cond[k] for k in ("title", "description", "expression") if k in cond}, f)
    try:
        _gcloud("projects", verb, project, f"--member={member}", f"--role={role}", f"--condition-from-file={f.name}",
                "--quiet", "--format=none")
    finally:
        os.unlink(f.name)


def main(argv: list[str]) -> int:
    unknown = set(argv) - {"--apply", "--restore"}
    if unknown:
        print("usage: terraform_identity.py [--restore] [--apply]", file=sys.stderr)
        return 2
    apply, restore = "--apply" in argv, "--restore" in argv
    project = project_id()
    member = f"serviceAccount:desk-terraform@{project}.iam.gserviceaccount.com"
    add, remove = diff(current(project, member), wanted(project, restore))
    if not restore:
        check_target(add)
    print(f"desk-terraform on {project}: {len(add)} to add, {len(remove)} to remove{'' if apply else ' (dry run)'}")
    for sign, items in (("+", add), ("-", remove)):
        for role, cond in items:
            print(f"  {sign} {role}{' if ' + cond.get('title', '?') if cond else ''}")
    if not apply:
        if add or remove:
            print("run again with --apply to change it")
        return 0
    for b in add:  # adds first: the identity never lacks a role it holds now
        _change("add-iam-policy-binding", project, member, b)
    for b in remove:
        _change("remove-iam-policy-binding", project, member, b)
    print("done; check: gh workflow run infra.yml --ref main (a plan with no permission error)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
