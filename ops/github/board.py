#!/usr/bin/env python3
"""The desk's work in flight on one screen: open PRs with their checks, files two open PRs both change (a lease
clash, AGENTS.md "Session start and leases"), in-progress issues with no open PR, open alerts, and local worktrees
holding work that is not on GitHub. Read-only: it changes nothing.

Usage:
    python3 ops/github/board.py              # all five sections
    python3 ops/github/board.py --no-local   # GitHub only (a cloud session has no sibling worktrees)

Why: sessions rebuilt this view by hand with about 1,000 `gh pr view` / `gh pr checks` / `gh issue view` calls a month,
and the owner asks for it often ("how are we doing on PRs and issues", "pick up the sessions that crashed"). The
`triage`, `handoff` and `next-task` skills start here. One line per item; a worktree line is marked LIVE when a file
in it changed in the last LIVE_MINUTES (another session is probably working there: leave it alone), else ORPHAN when
it holds uncommitted files or commits that no open PR carries (a crashed or ended session left them).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

LIVE_MINUTES = 30
GREEN = {"SUCCESS", "NEUTRAL", "SKIPPED"}
RED = {"FAILURE", "ERROR", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE"}
CLOSES = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#(\d+)", re.I)


def sh(*args: str, cwd: str | None = None) -> str:
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True, encoding="utf-8").stdout


def gh_json(*args: str) -> list[dict]:
    return json.loads(sh("gh", *args) or "[]")


def _started(check: dict) -> str:
    """Sort key: when a check started; a queued run with no start time is the newest."""
    started = check.get("startedAt") or ""
    return "9999" if not started or started.startswith("0001") else started


def checks_summary(rollup: list[dict]) -> str:
    """`statusCheckRollup` -> 'green', 'red: ci, ops', 'pending 2' or 'no checks'.

    The rollup can hold several runs of one check (a rerun, a re-posted status) in any order; only the newest
    run of each (workflow, name) counts, so a stale success or pending never hides a newer result (#2649)."""
    if not rollup:
        return "no checks"
    state: dict[tuple[str, str], str] = {}
    for c in sorted(rollup, key=_started):
        name = c.get("name") or c.get("context") or "?"
        state[(c.get("workflowName") or "", name)] = (c.get("conclusion") or c.get("state") or "PENDING").upper()
    red = sorted({n for (_, n), s in state.items() if s in RED})
    pending = [n for (_, n), s in state.items() if s not in RED | GREEN]
    if red:
        return "red: " + ", ".join(red)
    return f"pending {len(pending)}" if pending else "green"


def age(iso: str, now: float | None = None) -> str:
    secs = (now or time.time()) - datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    return f"{secs / 3600:.0f}h" if secs < 172800 else f"{secs / 86400:.0f}d"


def closed_by(prs: list[dict]) -> set[int]:
    return {int(n) for pr in prs for n in CLOSES.findall(pr.get("body") or "")}


def overlaps(prs: list[dict]) -> dict[str, list[int]]:
    """Each file that two or more open PRs change -> their numbers, sorted (a lease clash)."""
    seen: dict[str, set[int]] = {}
    for pr in prs:
        for f in pr.get("files") or []:
            seen.setdefault(f["path"], set()).add(pr["number"])
    return {path: sorted(nums) for path, nums in sorted(seen.items()) if len(nums) > 1}


def classify_worktree(dirty: int, unpushed: int, has_pr: bool, newest_change_age_s: float | None) -> str | None:
    """LIVE, ORPHAN or None (clean, or everything it holds is already in an open PR)."""
    if newest_change_age_s is not None and newest_change_age_s < LIVE_MINUTES * 60 and (dirty or unpushed):
        return "LIVE"
    if dirty or (unpushed and not has_pr):
        return "ORPHAN"
    return None


def worktrees(pr_branches: set[str]) -> list[str]:
    lines, path, branch = [], None, None
    for raw in sh("git", "worktree", "list", "--porcelain").splitlines() + [""]:
        if raw.startswith("worktree "):
            path, branch = raw[9:], None
        elif raw.startswith("branch "):
            branch = raw[7:].removeprefix("refs/heads/")
        elif not raw and path:
            if Path(path).is_dir():
                lines += [describe_worktree(path, branch, pr_branches)]
            path = None
    return [x for x in lines if x]


def describe_worktree(path: str, branch: str | None, pr_branches: set[str]) -> str | None:
    try:
        status = [ln[3:].strip('"') for ln in sh("git", "status", "--porcelain", cwd=path).splitlines()]
        unpushed = int(sh("git", "rev-list", "--count", "HEAD", "--not", "--remotes=origin", cwd=path).strip())
    except subprocess.CalledProcessError as e:
        # Say why (#2768): usually a worktree made by the other side's git (a C:/ gitdir seen from WSL, a /mnt/c one
        # from Windows; list it from there) or a corrupt index.
        why = (e.stderr or "").strip().splitlines()
        return f"  ?       {path}: git cannot read it{': ' + why[-1] if why else ''}"
    newest = None
    for rel in status:
        try:
            newest = max(newest or 0, Path(path, rel).stat().st_mtime)
        except OSError:
            pass
    newest_age = time.time() - newest if newest else None
    kind = classify_worktree(len(status), unpushed, bool(branch) and branch in pr_branches, newest_age)
    if not kind:
        return None
    seen = f", last change {newest_age / 60:.0f} min ago" if newest_age is not None else ""
    return f"  {kind:<7} {path} [{branch or 'detached'}]: {len(status)} uncommitted, {unpushed} unpushed{seen}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--no-local", action="store_true", help="skip the local worktrees")
    args = ap.parse_args(sys.argv[1:] if argv is None else argv)
    os.environ.setdefault("GH_PAGER", "cat")
    prs = gh_json("pr", "list", "--state", "open", "--limit", "100", "--json",
                  "number,title,headRefName,isDraft,updatedAt,mergeable,statusCheckRollup,body,files")
    print(f"Open PRs ({len(prs)})")
    for pr in sorted(prs, key=lambda p: p["number"]):
        draft = "draft" if pr["isDraft"] else "ready"
        conflict = " CONFLICT" if pr.get("mergeable") == "CONFLICTING" else ""
        print(f"  #{pr['number']} {draft:<5} {checks_summary(pr.get('statusCheckRollup') or [])}{conflict}"
              f"  {age(pr['updatedAt'])}  {pr['headRefName']}: {pr['title'][:70]}")
    clash = overlaps(prs)
    print(f"\nFiles changed by two or more open PRs ({len(clash)}; leased: coordinate before touching)")
    for path, nums in clash.items():
        print(f"  {path}: " + ", ".join(f"#{n}" for n in nums))
    covered = closed_by(prs)
    issues = gh_json("issue", "list", "--state", "open", "--label", "in-progress", "--limit", "100",
                     "--json", "number,title,updatedAt")
    bare = [i for i in issues if i["number"] not in covered]
    print(f"\nIn progress with no open PR ({len(bare)} of {len(issues)})")
    for i in sorted(bare, key=lambda i: i["updatedAt"]):
        print(f"  #{i['number']}  {age(i['updatedAt'])}  {i['title'][:90]}")
    alerts = gh_json("issue", "list", "--state", "open", "--label", "alert", "--json", "number,title,updatedAt")
    print(f"\nOpen alerts ({len(alerts)})")
    for a in alerts:
        print(f"  #{a['number']}  {age(a['updatedAt'])}  {a['title'][:90]}")
    if not args.no_local:
        lines = worktrees({p["headRefName"] for p in prs})
        print(f"\nLocal worktrees holding work ({len(lines)}; LIVE: leave it, ORPHAN: pick it up or ask)")
        print("\n".join(lines) if lines else "  none")
    print(f"\nas of {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC")
    return 0


if __name__ == "__main__":
    sys.exit(main())
