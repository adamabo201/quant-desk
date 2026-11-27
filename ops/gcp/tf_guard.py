#!/usr/bin/env python3
"""Decide whether a terraform plan may apply without the owner (.github/workflows/infra.yml, terraform/global/infra_ci.tf).

Reads `terraform show -json <plan>` and prints the plan's changes as Markdown (for the job summary). Exit codes:
0 the plan may apply on its own; 3 it waits for the owner's click on the `infra-approval` environment; 2 the input
is unreadable or the root unknown (the workflow then applies nothing).

What waits (owner decision 2026-10-30, "auto, but stop on destroy"; roots: .claude/plans/2026-11-11-repo-organization-
terraform.md, default 6):
- any change at all to PROTECTED, in any root and inside any module: an in-place update of the production VM can stop
  it (allow_stopping_for_update) and restarts the desk, its data disk holds desk.sqlite, and the backups and state
  buckets hold the only copies of both;
- any action but no-op, read, create and update (so delete, a replace, and `forget` from a `removed` block; the CI
  runner templates' replace allow-list went with the runner pools, #3502);
- in the `global` and `prod` roots, any change at all, imports included: only a "No changes" plan applies alone.
An import into `legacy` applies alone: it changes state, never the resource.

A held plan prints its SHA-256 (``plan_hash``). ``--approve`` is the owner's remote approval of one held plan (#3250,
docs/operations/gcp.md): it reads the hash and the one-time code he typed into an ``infra.yml`` dispatch from the
environment and exits 0 when they approve this plan, 3 when the hash names another plan (this one stays held), 4 when
the approval is refused. It fails closed: anything missing or unreadable refuses.

Stdlib only. Usage: tf_guard.py [--root legacy|global|prod] [--approve] <plan.json>
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import struct
import sys

# `legacy` is today's flat root, terraform/ (state prefix `desk`), until reorg phase T5 deletes it.
ROOTS = ("legacy", "global", "prod")
STRICT_ROOTS = {"global", "prod"}  # the owner approves any change there
SAFE_ACTIONS = {"no-op", "read", "create", "update"}

_MODULE = r"^(?:module\.[\w-]+(?:\[[^\]]+\])?\.)*"  # any module prefix, keyed or not
_KEY = r"(?:\[[^\]]+\])?$"
# Any change at all waits: production's VM, every persistent disk, the backups and state buckets.
PROTECTED = (re.compile(_MODULE + r"google_compute_instance\.prod" + _KEY),
             re.compile(_MODULE + r"google_compute_disk\."),
             re.compile(_MODULE + r"google_storage_bucket\.(?:backups|tfstate)" + _KEY))
# The VM is `this` inside modules/desk_vm, which only the prod root calls.
PROTECTED_IN = {"prod": (re.compile(_MODULE + r"google_compute_instance\.this" + _KEY),)}


def changes(plan: dict) -> list[tuple[str, list[str]]]:
    """(address, actions) of every resource the plan changes or imports; an import adds the action `import`."""
    out = []
    for rc in plan.get("resource_changes") or []:
        change = rc.get("change") or {}
        actions = [a for a in change.get("actions") or [] if a not in ("no-op", "read")]
        if change.get("importing") is not None:
            actions.insert(0, "import")
        if actions:
            out.append((rc["address"], actions))
    return out


def waits(address: str, actions: list[str], root: str = "legacy") -> str | None:
    """Why this change needs the owner, or None."""
    if any(p.match(address) for p in PROTECTED + PROTECTED_IN.get(root, ())):
        return "production VM, disk or a protected bucket"
    if root in STRICT_ROOTS:
        return f"any change in the {root} root"
    unsafe = set(actions) - SAFE_ACTIONS - {"import"}
    if not unsafe:
        return None
    if unsafe == {"delete"}:
        return "replace" if "create" in actions else "destroy"
    return "/".join(sorted(unsafe))


HASHED = ("actions", "before", "after", "after_unknown", "before_sensitive", "after_sensitive", "importing", "replace_paths")


def plan_hash(plan: dict, root: str) -> str:
    """SHA-256 of what the plan would do in this root: every change and import (``changes``' rows) with its before and
    after values, sorted by address, plus the root's name. Two plans share a hash only when they change the same
    things the same way, so an approval of one never applies another."""
    rows = []
    for rc in plan.get("resource_changes") or []:
        change = rc.get("change") or {}
        if change.get("importing") is None and not [a for a in change.get("actions") or [] if a not in ("no-op", "read")]:
            continue
        rows.append({"address": rc.get("address"), "deposed": rc.get("deposed"), "provider_name": rc.get("provider_name"),
                     "action_reason": rc.get("action_reason"), "change": {k: change.get(k) for k in HASHED}})
    rows.sort(key=lambda r: (str(r["address"]), str(r["deposed"])))
    text = json.dumps({"root": root, "changes": rows}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


TOTP_STEP = 30          # seconds, RFC 6238 with SHA-1 and six digits: what an authenticator app shows
APPROVAL_QUIET = 300    # seconds before the approving dispatch in which no other infra.yml dispatch may have started


def totp(secret: str, at: float) -> str:
    """The six-digit code an authenticator app shows for a base32 ``secret`` at epoch second ``at``."""
    key = base64.b32decode(secret.replace(" ", "").upper() + "=" * (-len(secret.replace(" ", "")) % 8))
    mac = hmac.new(key, struct.pack(">Q", int(at // TOTP_STEP)), "sha1").digest()
    offset = mac[-1] & 15
    return f"{(struct.unpack('>I', mac[offset:offset + 4])[0] & 0x7FFFFFFF) % 10 ** 6:06d}"


def approval(digest: str, env: dict) -> tuple[int, str]:
    """(exit code, why) for the owner's remote approval of the held plan whose hash is ``digest`` (#3250).

    3: the dispatch names another plan, so this one stays held as if nothing was typed. 0 only when all of this
    holds, else 4: the hash is this plan's, exactly (64 lowercase hex); the run is the first attempt of a
    ``workflow_dispatch`` on main by ``APPROVER``, who also triggered it; the code has not been used (infra.sh marked
    its 30 s steps in the state bucket, ``APPROVE_STEP_FREE``: dispatch inputs are readable, so a code seen in one run
    must never approve another); no other ``infra.yml`` dispatch started in the ``APPROVAL_QUIET`` seconds before it
    and the run numbered just before it is still listed (a deleted run leaves a gap), a second check of the same; and
    the code is the authenticator's for ``INFRA_APPROVAL_TOTP`` at the time the run was created, one step either way.
    The time is the run's, not the clock's: a plan takes minutes."""
    given = env.get("APPROVE_PLAN_SHA256") or ""
    if not re.fullmatch(r"[0-9a-f]{64}", given):
        return 4, "the approval hash is not 64 lowercase hex characters"
    if not hmac.compare_digest(given, digest):
        return 3, "the approval names another plan"
    approver = env.get("APPROVER") or ""
    if not (env.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and env.get("GITHUB_REF") == "refs/heads/main"
            and env.get("GITHUB_RUN_ATTEMPT") == "1"):
        return 4, "an approval counts only on the first attempt of a workflow_dispatch run on main"
    if not approver or env.get("GITHUB_ACTOR") != approver or env.get("GITHUB_TRIGGERING_ACTOR") != approver:
        return 4, "the run was not started by the approver"
    try:
        created, others = float(env["APPROVE_RUN_CREATED"]), int(env["APPROVE_OTHER_DISPATCHES"])
        previous = int(env["APPROVE_PREVIOUS_LISTED"])
    except (KeyError, ValueError):
        return 4, "the run's start time or the earlier runs could not be read"
    if env.get("APPROVE_STEP_FREE") != "1":
        return 4, "this code's time step is already used, or could not be marked used: type a new code"
    if previous != 1:
        return 4, "the infra.yml run before this one is no longer listed (a deleted run): type a new code in a new run"
    if others:
        return 4, f"another infra.yml dispatch started within {APPROVAL_QUIET} s before this one: wait and type a new code"
    secret, code = env.get("INFRA_APPROVAL_TOTP") or "", env.get("APPROVE_CODE") or ""
    try:
        good = [totp(secret, created + k * TOTP_STEP) for k in (-1, 0, 1) if created + k * TOTP_STEP >= 0] if secret else []
    except (ValueError, TypeError):
        good = []
    if not good:
        return 4, "the approval seed is not set or not base32 (Secret Manager desk-infra-approval-totp): nothing can be approved remotely"
    if not re.fullmatch(r"[0-9]{6}", code) or not any(hmac.compare_digest(code, g) for g in good):
        return 4, "the one-time code is not the authenticator's for the time this run started"
    return 0, "approved by the owner's one-time code for exactly this plan"


def main(argv: list[str]) -> int:
    root, approve = "legacy", False
    if argv[:1] == ["--root"] and len(argv) >= 2:
        root, argv = argv[1], argv[2:]
    if argv[:1] == ["--approve"]:
        approve, argv = True, argv[1:]
    if len(argv) != 1 or root not in ROOTS:
        print(__doc__.strip().splitlines()[-1])
        return 2
    try:
        with open(argv[0], encoding="utf-8") as f:
            plan = json.load(f)
    except (OSError, ValueError) as e:
        print(f"tf_guard: unreadable plan: {e}")
        return 2
    rows = changes(plan)
    held = [(a, act, why) for a, act in rows if (why := waits(a, act, root))]
    if approve:
        code, why = approval(plan_hash(plan, root), os.environ) if held else (4, "this plan is not held")
        print(f"\nRemote approval ({root}): {why}.")
        return code
    print(f"## terraform plan ({root}): {len(rows)} change(s)\n")
    for address, actions in rows:
        print(f"- `{address}`: {'/'.join(actions)}")
    if not rows:
        print("- nothing to change")
    if held:
        print("\n**Waits for the owner** (`infra-approval` environment): "
              + "; ".join(f"`{a}` ({why})" for a, _, why in held))
        print(f"\nPlan sha256 ({root}): `{plan_hash(plan, root)}` (remote approval: docs/operations/gcp.md)")
        return 3
    print("\nApplies on its own: no destroy, replace or forget outside the allow-list; production VM, disks and "
          "protected buckets untouched.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
