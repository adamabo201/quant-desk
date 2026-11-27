#!/usr/bin/env python3
"""Disable superseded Secret Manager versions (#2233, plan .claude/plans/2026-11-11-iam-least-privilege.md step 4).

Every reader asks for `latest` (terraform/prod_vm.cloud-init.yaml, Cloud Run's
`version = "latest"`), which is a secret's newest version. Older ENABLED versions are old credentials that stay
readable. Owner only, with his own gcloud login:
    python3 ops/gcp/secret_versions.py            # lists them: secret, version, created (dry run)
    python3 ops/gcp/secret_versions.py --apply    # disables them
Rollback of one: `gcloud secrets versions enable <version> --secret <secret>` (the dry run lists them).

Never destroys a version (disable is reversible) and never reads a value: the only gcloud calls are `secrets list`,
`secrets versions list` and `secrets versions disable`. A secret whose newest version is not ENABLED is left alone
(its `latest` already fails; the owner looks at it). PROJECT overrides the project in terraform/production.tfvars;
GCLOUD overrides the gcloud command (tests). Stdlib only.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def project_id() -> str:
    if os.environ.get("PROJECT"):
        return os.environ["PROJECT"]
    text = (ROOT / "terraform" / "production.tfvars").read_text(encoding="utf-8")
    m = re.search(r'^project_id\s*=\s*"([^"]+)"', text, re.M)
    if not m:
        sys.exit("no project_id in terraform/production.tfvars")
    return m.group(1)


def _gcloud(*args: str) -> str:
    cmd = shlex.split(os.environ.get("GCLOUD", "gcloud"))
    cmd[0] = shutil.which(cmd[0]) or cmd[0]  # gcloud.cmd on Windows
    return subprocess.run([*cmd, *args], check=True, capture_output=True, text=True).stdout


def superseded(versions: list[dict]) -> tuple[list[dict], str | None]:
    """The ENABLED versions older than the newest one, and a warning when the newest is not ENABLED."""
    if not versions:
        return [], None
    ordered = sorted(versions, key=lambda v: v["createTime"], reverse=True)
    if ordered[0].get("state") != "ENABLED":
        return [], f"newest version is {ordered[0].get('state')}: left alone"
    return [v for v in ordered[1:] if v.get("state") == "ENABLED"], None


def main(argv: list[str]) -> int:
    if set(argv) - {"--apply"}:
        print("usage: secret_versions.py [--apply]", file=sys.stderr)
        return 2
    apply = "--apply" in argv
    project = project_id()
    secrets = _gcloud("secrets", "list", f"--project={project}", "--format=value(name.basename())").split()
    total = 0
    for secret in secrets:
        versions = json.loads(_gcloud("secrets", "versions", "list", secret, f"--project={project}",
                                      "--format=json(name,state,createTime)") or "[]")
        old, warning = superseded(versions)
        if warning:
            print(f"{secret}: {warning}")
        for v in old:
            version = v["name"].rsplit("/", 1)[-1]
            print(f"{secret}\t{version}\t{v['createTime'][:10]}")
            if apply:
                _gcloud("secrets", "versions", "disable", version, f"--secret={secret}", f"--project={project}",
                        "--quiet", "--format=none")
            total += 1
    verb = "disabled" if apply else "to disable (dry run; --apply disables them)"
    print(f"{total} superseded version(s) {verb} across {len(secrets)} secret(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
