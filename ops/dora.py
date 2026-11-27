"""Delivery metrics (DORA) from git, the deploy runs and the alert issues. Deterministic, stdlib only, no model.

    python3 ops/dora.py --days 28                 # table on stdout
    python3 ops/dora.py --since 2026-09-26 --json # machine-readable, for the monthly improve scoreboard

Definitions (this docstring is their one home; docs/process/autonomy.md's scoreboard reads them):

1. **Release**: a first-parent commit on ``origin/main`` whose subject starts ``Release 20`` (``ops/release.sh``
   titles them ``Release <date> <hh:mm> (#n)``), at its commit time. Its PRs are the ``(#n)`` subject suffixes (or the
   older ``Merge #n`` / ``Merge pull request #n`` prefixes) of
   ``git log <previous release>^2..<this release>^2``: the develop range the release carried. Only numbers that are
   develop PRs count (an issue number in a commit subject does not); back-merges are not PRs.
   **Deployment**: a ``deploy.yml`` run (``gh run list``), success or failure. A release whose sha no deployment
   ran for (a docs-only release, outside deploy.yml's paths) is a release, not a deployment; both counts print.
   Frequency = releases and deployments per day over the window.
2. **Lead time for changes**: per develop PR, its creation (``gh pr list``) to the time of the release that carried
   it. Median and p90 in hours, with how many of the window's merged develop PRs a release carried ("traced").
3. **Change failure rate**: failed deployments over deployments. A deployment fails, with the reason letter
   printed beside it, when (a) its run concluded ``failure``; (b) a successful run is the last deployment before a
   ``workflow_dispatch`` run within ``ROLLBACK_WINDOW`` (a hand redeploy of main, the rollback path of the
   ``deploy`` skill; the run list does not carry the dispatch's ``sha`` input, so a re-run of a healthy release
   counts too, and is visible by its letter); (c) an ``alert`` issue of a class a deploy can cause
   (``DEPLOY_ALERT_CLASSES``) opens within ``ALERT_WINDOW`` after a successful run ends.
4. **Time to restore**: per ``alert`` issue opened in the window and closed, ``fixed_at`` minus its creation when
   the issue's state marker carries ``fixed_at``; else the marker's ``last_seen`` (the last sighting: the condition
   was gone by the next hourly run), marked ``seen``; else ``closedAt`` minus ``ops.jobs.alerts.CLEAR_AFTER``, marked
   ``approx``. The plain issue close time (creation to ``closedAt``) prints beside it. Noisy alerts are not filtered.

Readers (``git``, ``gh``) are arguments, so the test suite needs neither the network nor this repository. Exit 0,
or 2 when an input cannot be read (the message names it). Nothing read is a secret; no token is printed.
"""
import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:  # run as ``python3 ops/dora.py``
    sys.path.insert(0, ROOT)
from ops.jobs.alerts import CLEAR_AFTER, MARKER  # noqa: E402

REPO = os.environ.get("GITHUB_REPOSITORY", "example-owner/polymarket-research-desk")
DEPLOY_ALERT_CLASSES = ("healthz", "jobs", "activity-errors", "watchdog")
ROLLBACK_WINDOW = dt.timedelta(days=7)
ALERT_WINDOW = dt.timedelta(hours=2)
PR_SUFFIX = re.compile(r"\(#(\d+)\)\s*$")
PR_MERGE = re.compile(r"^Merge (?:pull request )?#(\d+)\b")  # the merge subjects before the "(#n)" style


class InputError(Exception):
    """An input (git or gh) could not be read; the message names it."""


def ts(value):
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(dt.timezone.utc)


def git_reader(*args):
    try:
        return subprocess.check_output(["git", *args], text=True, encoding="utf-8", timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        raise InputError(f"git {args[0]}: {type(exc).__name__}") from None


def gh_reader(*args):
    try:
        return json.loads(subprocess.check_output(["gh", *args], text=True, encoding="utf-8", timeout=120))
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise InputError(f"gh {' '.join(args[:2])}: {type(exc).__name__}") from None


def releases(git=git_reader, main="origin/main"):
    """Every release on ``main`` oldest first: sha, develop tip (second parent), time, subject, previous develop tip."""
    out = []
    for line in git("log", "--first-parent", "--reverse", "--format=%H%x09%P%x09%cI%x09%s", main).splitlines():
        sha, parents, when, subject = line.split("\t", 3)
        parents = parents.split()
        if not subject.startswith("Release 20") or len(parents) < 2:
            continue
        out.append({"sha": sha, "tip": parents[1], "time": ts(when), "subject": subject,
                    "prev_tip": out[-1]["tip"] if out else None})
    return out


def release_prs(release, git=git_reader):
    """PR numbers from the ``(#n)`` subject suffixes of the develop range the release carried."""
    rng = f"{release['prev_tip']}..{release['tip']}" if release["prev_tip"] else release["tip"]
    nums = []
    for subject in git("log", "--format=%s", rng).splitlines():
        m = PR_MERGE.match(subject) or PR_SUFFIX.search(subject)
        if m and not subject.startswith(("Back-merge", "Release 20")):
            nums.append(int(m.group(1)))
    return nums


def develop_prs(since, gh=gh_reader, repo=REPO):
    """Develop PRs merged since ``since``: number, createdAt, mergedAt, title (back-merges dropped)."""
    rows = gh("pr", "list", "--repo", repo, "--base", "develop", "--state", "merged", "--limit", "5000",
              "--json", "number,title,createdAt,mergedAt")  # no --search: the search API stops at 1,000 results
    return [r for r in rows if not r["title"].startswith("Back-merge") and ts(r["mergedAt"]) >= since]


def deployments(since, gh=gh_reader, repo=REPO):
    """Completed ``deploy.yml`` runs created since ``since``."""
    rows = gh("run", "list", "--repo", repo, "--workflow", "deploy.yml", "--limit", "1000",
              "--json", "databaseId,event,headSha,conclusion,status,createdAt,updatedAt")
    return [r for r in rows if r.get("status") == "completed" and r.get("conclusion") in ("success", "failure")
            and ts(r["createdAt"]) >= since]


def alert_issues(since, gh=gh_reader, repo=REPO):
    """``alert`` issues opened since ``since``."""
    rows = gh("issue", "list", "--repo", repo, "--label", "alert", "--state", "all", "--limit", "1000",
              "--json", "number,title,labels,createdAt,closedAt,body")
    return [r for r in rows if ts(r["createdAt"]) >= since]


def alert_class(issue):
    for label in issue.get("labels") or ():
        name = label.get("name", "") if isinstance(label, dict) else str(label)
        if name.startswith("alert:"):
            return name.split(":", 1)[1]
    return None


def quantile(values, q):
    """Linear-interpolated quantile of a non-empty list; None when empty."""
    if not values:
        return None
    s = sorted(values)
    pos = q * (len(s) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def hours(delta):
    return delta.total_seconds() / 3600


def restore_time(issue):
    """(hours, basis) for a closed alert issue, basis ``fixed_at``, ``seen`` or ``approx``; None while open."""
    opened = ts(issue["createdAt"])
    m = MARKER.search(issue.get("body") or "")
    try:
        state = json.loads(m.group(1)) if m else {}
    except ValueError:
        state = {}
    if state.get("fixed_at"):
        return hours(ts(state["fixed_at"]) - opened), "fixed_at"
    if not issue.get("closedAt"):
        return None
    if state.get("last_seen") and ts(state["last_seen"]) >= opened:
        return hours(ts(state["last_seen"]) - opened), "seen"
    return max(0.0, hours(ts(issue["closedAt"]) - CLEAR_AFTER - opened)), "approx"


def failure_reasons(runs, alerts):
    """{run id: sorted reason letters} for each failed deployment (rules a, b, c of the docstring)."""
    runs = sorted(runs, key=lambda r: r["createdAt"])
    reasons = {}
    for i, run in enumerate(runs):
        letters = set()
        if run["conclusion"] == "failure":
            letters.add("a")
        else:
            end = ts(run["updatedAt"])
            nxt = runs[i + 1] if i + 1 < len(runs) else None
            if nxt and nxt["event"] == "workflow_dispatch" and ts(nxt["createdAt"]) - end <= ROLLBACK_WINDOW:
                letters.add("b")
            if any(alert_class(a) in DEPLOY_ALERT_CLASSES and end <= ts(a["createdAt"]) <= end + ALERT_WINDOW
                   for a in alerts):
                letters.add("c")
        if letters:
            reasons[run["databaseId"]] = "".join(sorted(letters))
    return reasons


def metrics(rels, prs, runs, alerts, since, now):
    """The four metrics and their inputs from already-read lists. Pure: same input, same output.

    ``rels`` are releases with a ``prs`` list (``release_prs``), any age: a release before ``since`` is only the
    base of the next one's range. ``prs``, ``runs`` and ``alerts`` are the window's develop PRs, deploy runs and
    alert issues."""
    days = max(hours(now - since) / 24, 1e-9)
    in_window = [r for r in rels if since <= r["time"] <= now]
    created = {p["number"]: ts(p["createdAt"]) for p in prs}
    lead, traced = [], set()
    for rel in in_window:
        for n in rel["prs"]:
            if n in created and n not in traced:
                traced.add(n)
                lead.append(hours(rel["time"] - created[n]))
    deployed = {r["headSha"] for r in runs}
    first_run = min((ts(r["createdAt"]) for r in runs), default=None)
    covered = [r for r in in_window if first_run and r["time"] >= first_run - ALERT_WINDOW]
    not_deployed = [r for r in covered if r["sha"] not in deployed]
    reasons = failure_reasons(runs, alerts)
    by_letter = {k: sum(k in v for v in reasons.values()) for k in "abc"}
    restore = [x for x in (restore_time(a) for a in alerts) if x]
    closed = [hours(ts(a["closedAt"]) - ts(a["createdAt"])) for a in alerts if a.get("closedAt")]

    def rnd(x):
        return None if x is None else round(x, 1)

    return {
        "window": {"since": since.isoformat(), "until": now.isoformat(), "days": round(days, 1)},
        "deploy_frequency": {"releases": len(in_window), "releases_per_day": rnd(len(in_window) / days),
                             "deployments": len(runs), "deployments_per_day": rnd(len(runs) / days),
                             "releases_without_deployment": len(not_deployed),
                             "releases_since_first_deploy_run": len(covered)},
        "lead_time_hours": {"median": rnd(quantile(lead, 0.5)), "p90": rnd(quantile(lead, 0.9)),
                            "prs_traced": len(traced), "prs_merged": len(prs)},
        "change_failure_rate": {"rate": rnd(100 * len(reasons) / len(runs)) if runs else None,
                                "failed_run_rate": rnd(100 * by_letter["a"] / len(runs)) if runs else None,
                                "failed": len(reasons), "deployments": len(runs), "by_reason": by_letter,
                                "failed_runs": {str(k): v for k, v in sorted(reasons.items())}},
        "time_to_restore_hours": {"median": rnd(quantile([h for h, _ in restore], 0.5)),
                                  "p90": rnd(quantile([h for h, _ in restore], 0.9)),
                                  "alerts": len(alerts), "measured": len(restore),
                                  "basis": {b: sum(1 for _, x in restore if x == b) for b in ("fixed_at", "seen", "approx")},
                                  "close_median": rnd(quantile(closed, 0.5))},
    }


def render(m):
    w, f, lt, cf, tr = (m["window"], m["deploy_frequency"], m["lead_time_hours"], m["change_failure_rate"],
                        m["time_to_restore_hours"])
    rate = "n/a" if cf["rate"] is None else f"{cf['rate']}% ({cf['failed_run_rate']}% failed runs alone)"
    reasons = ", ".join(f"{k}={v}" for k, v in cf["by_reason"].items())
    basis = ", ".join(f"{k}={v}" for k, v in tr["basis"].items())
    rows = [
        ("Deploy frequency", f"{f['releases_per_day']} releases/day, {f['deployments_per_day']} deployments/day",
         f"{f['releases']} releases, {f['deployments']} deploy runs; {f['releases_without_deployment']} of "
         f"{f['releases_since_first_deploy_run']} releases since the first deploy run had none"),
        ("Lead time for changes", f"median {lt['median']} h, p90 {lt['p90']} h",
         f"{lt['prs_traced']} of {lt['prs_merged']} merged develop PRs traced to a release"),
        ("Change failure rate", rate, f"{cf['failed']} of {cf['deployments']} deployments ({reasons})"),
        ("Time to restore", f"median {tr['median']} h, p90 {tr['p90']} h",
         f"{tr['measured']} of {tr['alerts']} alerts closed ({basis}); close median {tr['close_median']} h"),
    ]
    lines = [f"Delivery metrics {w['since'][:10]} .. {w['until'][:10]} ({w['days']} days)", ""]
    lines += [f"{name:22} {value:44} {inputs}" for name, value, inputs in rows]
    return "\n".join(lines)


def collect(since, now, git=git_reader, gh=gh_reader, main="origin/main"):
    rels = releases(git, main)
    for rel in rels:
        rel["prs"] = release_prs(rel, git) if rel["time"] >= since else []
    return metrics(rels, develop_prs(since, gh), deployments(since, gh), alert_issues(since, gh), since, now)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--days", type=int, default=28)
    ap.add_argument("--since", help="window start, YYYY-MM-DD (UTC); overrides --days")
    ap.add_argument("--main", default="origin/main", help="the main ref to read releases from")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    now = dt.datetime.now(dt.timezone.utc)
    since = (dt.datetime.fromisoformat(args.since).replace(tzinfo=dt.timezone.utc) if args.since
             else now - dt.timedelta(days=args.days))
    try:
        m = collect(since, now, main=args.main)
    except InputError as exc:
        print(f"dora: cannot read input: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(m, indent=1) if args.json else render(m))
    return 0


if __name__ == "__main__":
    sys.exit(main())
