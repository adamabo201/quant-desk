"""GitHub Actions minutes per workflow, job and push kind, from the runs and jobs API. Deterministic, no model.

The billing endpoints are account-level and out of reach for a repository-scoped token, so this sums the job
durations the repository can read, rounded up per job the way GitHub bills them (one minute minimum, per job,
Linux x1). The result is an upper-bound estimate of billable minutes, never the invoice. ``--days 7`` is the
default window; the devops-engineer's monthly cost review (``.claude/skills/cost-review``)
reads the table and scales it to a month.

    python3 ops/github/actions_minutes.py --days 7            # table on stdout
    python3 ops/github/actions_minutes.py --days 7 --json     # machine-readable

Pure functions take the API dicts so the test suite needs no network.
"""
import argparse
import datetime as dt
import json
import math
import os
import subprocess
import sys
import time
from collections import Counter, defaultdict

REPO = os.environ.get("GITHUB_REPOSITORY", "example-owner/polymarket-research-desk")
LIGHT_MINUTES = 3  # a run that bills this or less did no suite work (skipped, draft, inert docs, gates)


def _ts(value):
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def job_minutes(job):
    """Billable-equivalent minutes of one job: ceil of its wall time, 0 for skipped or unfinished jobs."""
    if job.get("conclusion") == "skipped" or not job.get("started_at") or not job.get("completed_at"):
        return 0
    seconds = (_ts(job["completed_at"]) - _ts(job["started_at"])).total_seconds()
    return math.ceil(seconds / 60) if seconds > 0 else 0


def runner_tier(job):
    """Runner billing tier from the job's labels: ``self_hosted`` ($0 GitHub Actions), ``arm`` ($0.005/min) or ``x64`` ($0.008/min)."""
    labels = {str(x).lower() for x in (job.get("labels") or ())}
    if "self-hosted" in labels or "gcp" in labels:
        return "self_hosted"
    if any("arm" in x for x in labels):
        return "arm"
    return "x64"


def push_kind(run):
    """A short label for what triggered the run: the PR, or the main push's commit prefix (desk:, forecasts:, Release)."""
    if run.get("event") != "push":
        return run.get("event", "?")
    title = run.get("display_title", "")
    return "push " + title.split(":")[0].split(" 2026")[0][:24].strip()


def summarize(runs, jobs_by_run):
    """Minutes per workflow, per (workflow, job), per push kind; counts of full and light runs."""
    by_workflow = Counter()
    by_job = Counter()
    job_count = Counter()
    by_kind = Counter()
    runs_by_kind = Counter()
    by_runner = Counter()
    full_ci = []
    for run in runs:
        minutes = 0
        for job in jobs_by_run.get(run["id"], []):
            m = job_minutes(job)
            if not m:
                continue
            minutes += m
            by_runner[runner_tier(job)] += m
            key = (run["name"], job["name"])
            by_job[key] += m
            job_count[key] += 1
        by_workflow[run["name"]] += minutes
        kind = (run["name"], push_kind(run), "full" if minutes > LIGHT_MINUTES else "light")
        by_kind[kind] += minutes
        runs_by_kind[kind] += 1
        if run["name"] == "ci" and minutes > LIGHT_MINUTES:
            full_ci.append(minutes)
    full_ci.sort()
    hosted_minutes = by_runner["x64"] + by_runner["arm"]
    return {
        "total_minutes": sum(by_workflow.values()),
        "hosted_minutes": hosted_minutes,
        "self_hosted_minutes": by_runner["self_hosted"],
        "by_runner": dict(by_runner),
        "runs": len(runs),
        "by_workflow": dict(by_workflow.most_common()),
        "by_job": {f"{w} / {j}": {"minutes": by_job[(w, j)], "jobs": job_count[(w, j)]}
                   for (w, j), _ in by_job.most_common()},
        "by_kind": [{"workflow": w, "kind": k, "shape": s, "runs": runs_by_kind[(w, k, s)], "minutes": m}
                    for (w, k, s), m in by_kind.most_common()],
        "full_ci_runs": len(full_ci),
        "full_ci_median_minutes": full_ci[len(full_ci) // 2] if full_ci else 0,
    }


def gh_json(path, attempts=3):
    """One `gh api` call; a transient 5xx is retried twice, then raised."""
    for attempt in range(attempts):
        try:
            return json.loads(subprocess.check_output(["gh", "api", path], text=True, timeout=60))
        except subprocess.CalledProcessError:
            if attempt == attempts - 1:
                raise
            time.sleep(2 * (attempt + 1))


def fetch(days, repo=REPO, get=gh_json):
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    runs = []
    for page in range(1, 51):
        batch = get(f"/repos/{repo}/actions/runs?per_page=100&page={page}&created=>={since}")["workflow_runs"]
        runs += [r for r in batch if r.get("conclusion") != "skipped"]
        if len(batch) < 100:
            break
    jobs = {}
    for run in runs:
        jobs[run["id"]] = get(f"/repos/{repo}/actions/runs/{run['id']}/jobs?per_page=100")["jobs"]
    return runs, jobs


def render(summary, days):
    month = summary["total_minutes"] * 30 / max(days, 1)
    lines = [f"GitHub Actions, last {days} days: {summary['runs']} runs, {summary['total_minutes']} billable-equivalent "
             f"minutes (~{month:.0f} per 30 days; the Team plan includes 3,000 free, then $0.008 per minute).",
             "", "Per workflow:"]
    lines += [f"  {w:12} {m:6} min" for w, m in summary["by_workflow"].items()]
    lines += ["", "Per job (minutes, jobs, average):"]
    lines += [f"  {k:24} {v['minutes']:6} {v['jobs']:5} {v['minutes'] / v['jobs']:5.1f}" for k, v in summary["by_job"].items()]
    lines += ["", "Per trigger (full = did suite work):"]
    lines += [f"  {r['workflow']:8} {r['kind']:30} {r['shape']:5} runs={r['runs']:4} min={r['minutes']:6}"
              for r in summary["by_kind"][:20]]
    lines += ["", f"Full ci runs: {summary['full_ci_runs']}, median {summary['full_ci_median_minutes']} minutes each."]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    runs, jobs = fetch(args.days)
    summary = summarize(runs, jobs)
    print(json.dumps(summary, indent=1) if args.json else render(summary, args.days))


if __name__ == "__main__":
    sys.exit(main())
