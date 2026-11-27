#!/usr/bin/env python3
"""Re-judge PRs whose `review-gates` status never followed their finished `ci` run (.github/workflows/gates.yml).

The gate normally runs when a PR head's ci run completes (`workflow_run`). On 2026-11-09 that left PRs red or without
a status for many minutes: the run sat in the self-hosted queue, or a hand re-run cancelled it in its concurrency
group (#2026, #2035, #2038). This sweep, run by gates.yml's schedule, finds every open, ready, same-repo PR whose head
has a finished, non-skipped `ci` check run older than MIN_AGE_MIN minutes and a `review-gates` status that is missing
or still says it waits for ci, and dispatches gates.yml on main for it (`gh workflow run gates.yml --ref main -f
pr=<n>`). The dispatched run judges the PR exactly like the ci-completion run: the head and base read through the
API, the rules from the base commit. The sweep itself judges nothing and posts no status.

    python3 ops/github/gate_sweep.py [--dry-run]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys

MIN_AGE_MIN = 8          # the ci-completion run normally posts within a few minutes; this is the backstop
MAX_DISPATCH = 10        # per sweep, so a GitHub outage cannot fan out into a burst of runs
WAITING = ("waiting for ci", "ci has not started")  # the descriptions gates.yml posts before ci's result is seen


def stale(prs: list[dict], now: dt.datetime, min_age_min: int = MIN_AGE_MIN) -> list[int]:
    """The PR numbers to re-judge. Each PR: number, draft, same_repo, ci_completed_at (aware datetime or None: no
    finished, non-skipped ci check run on the head) and gate (the newest `review-gates` status as
    {"state", "description"}, or None)."""
    out = []
    for pr in prs:
        if pr["draft"] or not pr["same_repo"] or pr["ci_completed_at"] is None:
            continue
        if now - pr["ci_completed_at"] < dt.timedelta(minutes=min_age_min):
            continue
        gate = pr["gate"]
        if gate is None or (gate["state"] != "success"
                            and gate["description"].startswith(WAITING)):
            out.append(pr["number"])
    return out[:MAX_DISPATCH]


def _gh(*args: str) -> str:
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=True).stdout


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _when(stamp: str | None) -> dt.datetime | None:
    return dt.datetime.fromisoformat(stamp.replace("Z", "+00:00")) if stamp else None


def collect(repo: str) -> list[dict]:
    """Open PRs into develop or main with their head's ci completion time and newest review-gates status."""
    prs = json.loads(_gh("api", f"repos/{repo}/pulls?state=open&per_page=100"))
    out = []
    for p in prs:
        if p["base"]["ref"] not in ("develop", "main"):
            continue
        sha = p["head"]["sha"]
        runs = json.loads(_gh("api", f"repos/{repo}/commits/{sha}/check-runs?check_name=ci&per_page=20"))
        done = [r["completed_at"] for r in runs["check_runs"]
                if r["status"] == "completed" and r["conclusion"] != "skipped" and r["completed_at"]]
        statuses = json.loads(_gh("api", f"repos/{repo}/commits/{sha}/statuses?per_page=100"))
        gate = next((s for s in statuses if s["context"] == "review-gates"), None)  # newest first
        out.append({"number": p["number"], "draft": p["draft"],
                    "same_repo": (p["head"]["repo"] or {}).get("full_name") == repo,
                    "ci_completed_at": _when(max(done)) if done else None,
                    "gate": gate and {"state": gate["state"], "description": gate.get("description") or ""}})
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--repo", default=None, help="owner/name (default: $GITHUB_REPOSITORY)")
    ap.add_argument("--dry-run", action="store_true", help="list the PRs, dispatch nothing")
    a = ap.parse_args(argv)
    repo = a.repo or os.environ.get("GITHUB_REPOSITORY", "")
    if not repo:
        print("gate_sweep: no repository (--repo or GITHUB_REPOSITORY)", file=sys.stderr)
        return 2
    todo = stale(collect(repo), _now())
    for n in todo:
        print(f"gate_sweep: #{n}: ci finished, review-gates still waiting: dispatching gates.yml")
        if not a.dry_run:
            _gh("workflow", "run", "gates.yml", "--repo", repo, "--ref", "main", "-f", f"pr={n}")
    if not todo:
        print("gate_sweep: every ready PR with a finished ci run has its review-gates verdict")
    return 0


if __name__ == "__main__":
    sys.exit(main())
