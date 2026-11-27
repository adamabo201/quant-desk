"""Agent scorecard: first-pass CI, rework and reverts per role and per model, from git and the ci runs. No model.

    python3 ops/github/agent_scorecard.py --days 30          # table on stdout
    python3 ops/github/agent_scorecard.py --days 30 --json   # machine-readable

The evidence ADR 0016 asks for before a model change and `skill-audit` step 4 reads (#2176). Definitions (this
docstring is their one home):

- **PR**: a first-parent merge commit on ``origin/develop`` in the window whose subject ends ``(#n)`` (or reads
  ``Merge pull request #n``); back-merges of main are not PRs. Its commits are the second parent's first-parent chain
  back to the first commit already on develop's first-parent line: the branch as pushed.
- **Role** and **model**: the ``Role:`` and ``Co-Authored-By:`` trailers (the name before ``<``) of those commits,
  the most frequent one; ``unknown`` when none carries it.
- **First pass**: the first ``ci`` run on one of the PR's commits that concluded success or failure was a success.
  Skipped (draft) and cancelled runs do not count. A PR with no such run is left out of the percentage.
- **Rework**: the PR's ``ci`` runs that concluded failure. Risk BLOCK verdicts are not counted (a call per PR).
- **Reverted**: a develop commit in the window whose subject is ``Revert "... (#n)"``.

git is read locally (one call for the commits, one for develop's line); GitHub is read through ``gh api`` (REST,
so the cloud adapter works), one ``ci`` run list per day because a filtered list stops at 1,000 results. Pure
functions take the text and the dicts, so the test suite needs neither the network nor this repository.
"""
import argparse
import datetime as dt
import json
import re
import statistics
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ops.github.actions_minutes import REPO, gh_json  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
REC, FLD = "\x1e", "\x1f"
PR_SUBJECT = re.compile(r"\(#(\d+)\)\s*$|^Merge pull request #(\d+)")
TRAILER = re.compile(r"^(Role|Co-Authored-By):\s*(.+?)\s*$", re.M)
REVERT = re.compile(r'^Revert "(.+)"')
CONCLUSIVE =("success", "failure")


def parse_log(text):
    """`git log --format=%H%x1f%P%x1f%cI%x1f%B%x1e` into {sha: (parents, committed_at, message)}."""
    commits = {}
    for rec in text.split(REC):
        parts = rec.strip("\n").split(FLD, 3)
        if len(parts) == 4:
            commits[parts[0]] = (parts[1].split(), parts[2], parts[3])
    return commits


def trailers(message):
    """The Role and Co-Authored-By values of the message's last paragraph (git reads trailers only there)."""
    last = message.strip().split("\n\n")[-1]
    found = defaultdict(list)
    for key, value in TRAILER.findall(last):
        found[key].append(value.split("<")[0].strip() if key == "Co-Authored-By" else value)
    return found


def when(iso):
    return dt.datetime.fromisoformat(iso.replace("Z", "+00:00"))


def most_common(values):
    return Counter(values).most_common(1)[0][0] if values else "unknown"


def merged_prs(commits, line, since):
    """The PRs merged into develop on or after `since` (aware datetime), newest first; `line` is develop's
    first-parent shas."""
    on_line = set(line)
    prs = []
    for sha in line:
        parents, at, message = commits.get(sha, ([], "", ""))
        subject = message.split("\n", 1)[0]
        m = PR_SUBJECT.search(subject)
        if len(parents) != 2 or not m or subject.startswith("Back-merge") or when(at) < since:
            continue
        shas, cur = [], parents[1]
        while cur in commits and cur not in on_line:
            shas.append(cur)
            cur = commits[cur][0][0] if commits[cur][0] else None
        found = [trailers(commits[s][2]) for s in shas]
        prs.append({"pr": int(m.group(1) or m.group(2)), "merged_at": at, "shas": shas,
                    "role": most_common([r for f in found for r in f["Role"]]),
                    "model": most_common([c for f in found for c in f["Co-Authored-By"]])})
    return prs


def reverted(commits, since):
    """PR numbers inside the quoted subject of a `Revert "...(#n)"` commit on or after `since` (not the revert
    PR's own number after the quote)."""
    out = set()
    for _, at, message in commits.values():
        m = REVERT.match(message.split("\n", 1)[0])
        if m and when(at) >= since:
            out.update(int(n) for n in re.findall(r"#(\d+)", m.group(1)))
    return out


def score(prs, runs, reverts):
    """Per PR: first_pass (True, False, None when no conclusive ci run), rework (failed runs), reverted."""
    by_sha = defaultdict(list)
    for run in runs:
        if run.get("conclusion") in CONCLUSIVE:
            by_sha[run["head_sha"]].append(run)
    rows = []
    for pr in prs:
        mine = sorted((r for s in pr["shas"] for r in by_sha.get(s, [])), key=lambda r: r["created_at"])
        rows.append({**{k: pr[k] for k in ("pr", "role", "model", "merged_at")},
                     "first_pass": mine[0]["conclusion"] == "success" if mine else None,
                     "rework": sum(r["conclusion"] == "failure" for r in mine), "reverted": pr["pr"] in reverts})
    return rows


def group(rows, key):
    out = []
    for name in sorted({r[key] for r in rows}):
        mine = [r for r in rows if r[key] == name]
        judged = [r["first_pass"] for r in mine if r["first_pass"] is not None]
        out.append({key: name, "prs": len(mine), "with_ci": len(judged),
                    "first_pass_pct": round(100 * sum(judged) / len(judged)) if judged else None,
                    "median_rework": statistics.median(r["rework"] for r in mine),
                    "reverts": sum(r["reverted"] for r in mine)})
    return sorted(out, key=lambda g: -g["prs"])


def summarize(rows, days):
    return {"window_days": days, "prs": len(rows), "by_role": group(rows, "role"), "by_model": group(rows, "model")}


def render(summary):
    lines = [f"Agent scorecard, last {summary['window_days']} days: {summary['prs']} PRs merged into develop."]
    for key, title in (("role", "By role"), ("model", "By model")):
        lines += ["", f"{title}:", f"  {'':24} {'PRs':>5} {'with ci':>8} {'1st pass':>9} {'rework':>7} {'reverts':>8}"]
        for g in summary[f"by_{key}"]:
            pct = "-" if g["first_pass_pct"] is None else f"{g['first_pass_pct']}%"
            lines.append(f"  {g[key][:24]:24} {g['prs']:5} {g['with_ci']:8} {pct:>9} {g['median_rework']:7g} "
                         f"{g['reverts']:8}")
    return "\n".join(lines)


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=True,
                          encoding="utf-8").stdout


def fetch_runs(start, end, repo=REPO, get=gh_json):
    """Every pull_request `ci` run created from `start` to `end` (dates), one list per day."""
    runs, day = [], start
    while day <= end:
        for page in range(1, 11):
            batch = get(f"/repos/{repo}/actions/workflows/ci.yml/runs?event=pull_request&per_page=100&page={page}"
                        f"&created={day.isoformat()}")["workflow_runs"]
            runs += batch
            if len(batch) < 100:
                break
        day += dt.timedelta(days=1)
    return runs


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--ref", default="origin/develop")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    now = dt.datetime.now(dt.timezone.utc)
    since = now - dt.timedelta(days=args.days)
    reach = f"--since={args.days + 30}.days"  # branch bases and first runs predate the merge
    commits = parse_log(git("log", reach, f"--format=%H{FLD}%P{FLD}%cI{FLD}%B{REC}", args.ref))
    line = git("rev-list", "--first-parent", reach, args.ref).split()
    prs = merged_prs(commits, line, since)
    runs = fetch_runs((now - dt.timedelta(days=args.days + 14)).date(), now.date())
    summary = summarize(score(prs, runs, reverted(commits, since)), args.days)
    print(json.dumps(summary, indent=1) if args.json else render(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
