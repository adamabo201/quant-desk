#!/usr/bin/env python3
"""Which release an on-demand deploy review should review now: one review per release on main, not one per push (#37).

The routine used to fire on a GitHub push webhook on every branch, and one release produced four or five
near-identical reviews. Since the org move that webhook is gone: the orchestrator runs the routine on demand, once,
after ops/release.sh reports the release live (docs/process/deploy-review-playbook.md). This script is the routine's guard that the run
has exactly one release to review. A release is the merge of a release PR into main,
which ops/release.sh writes with the subject "Release YYYY-MM-DD HH:MM (#<pr>)". This script finds the latest such merge on main's first-parent chain and prints it as JSON unless
docs/reviews/ already holds a review of it. Printing nothing means: stop, write nothing
(docs/process/deploy-review-playbook.md).

The review file name is fixed by the release (the merge commit's UTC time and short sha), so two runs racing on the
same release write the same path, and the second push fails instead of adding a duplicate.

Usage: python3 ops/github/review_target.py [--ref origin/main] [--reviews docs/reviews]   (from the repository root,
after `git fetch origin main develop`: a record on origin/develop counts as written). Exit 0 whether or not there is a target; 2 on bad usage or a git error.
Stdlib only.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys

RELEASE = re.compile(r"^Release (\d{4}-\d{2}-\d{2} \d{2}:\d{2}) \(#(\d+)\)$")
SCAN = 500   # first-parent commits of main to look through for the latest release merge


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def latest_release(ref: str) -> dict | None:
    """The newest release merge on `ref`'s first-parent chain: sha, parents, time, title, pr."""
    out = git("log", "--first-parent", "--merges", f"-n{SCAN}", "--format=%H%x09%P%x09%ct%x09%s", ref)
    for line in out.splitlines():
        sha, parents, ct, subject = line.split("\t", 3)
        m = RELEASE.match(subject)
        if m:
            return {"sha": sha, "parents": parents.split(), "time": int(ct), "title": f"Release {m.group(1)}",
                    "pr": int(m.group(2))}
    return None


PENDING = "origin/develop"   # a review record reaches main with the next release: it is written by a PR to develop


def reviewed(reviews: str, short: str, also: str | None = None) -> list[str]:
    """Review files already written for this release (named ...-<short>.md or ...-<short>-<suffix>.md): in the
    checkout, or on ``also`` (the branch a record waits on before a release carries it to main; a ref that does not
    exist adds none)."""
    names = set(os.listdir(reviews)) if os.path.isdir(reviews) else set()
    if also:
        try:
            names |= {os.path.basename(f) for f in git("ls-tree", "-r", "--name-only", also, "--", reviews).split()}
        except subprocess.CalledProcessError:
            pass
    pat = re.compile(rf"-{re.escape(short)}(\.md$|-)")
    return sorted(os.path.join(reviews, f) for f in names if pat.search(f))


def target(ref: str = "origin/main", reviews: str = "docs/reviews", pending: str | None = PENDING) -> dict | None:
    rel = latest_release(ref)
    if rel is None:
        return None
    short = rel["sha"][:7]
    if reviewed(reviews, short, pending):
        return None
    prev = rel["parents"][0]
    stamp = dt.datetime.fromtimestamp(rel["time"], dt.timezone.utc).strftime("%Y-%m-%d-%H%M")
    notes = [f for f in git("diff", "--name-only", "--diff-filter=A", prev, rel["sha"], "--", "docs/releases/").split()]
    return {
        "release": rel["title"],
        "pr": rel["pr"],
        "merge": rel["sha"],
        "live": short,                          # what /healthz reports once the release is live
        "previous": prev[:7],                   # main before the release
        "range": f"{prev[:7]}..{short}",        # everything this release shipped
        "notes": notes[0] if notes else None,   # docs/releases/<stamp>.md from ops/release.sh
        "review_file": f"{reviews}/{stamp}-{short}.md",
    }


def main(argv: list[str]) -> int:
    opts = {"--ref": "origin/main", "--reviews": "docs/reviews"}
    it = iter(argv)
    for a in it:
        if a not in opts:
            print(__doc__)
            return 2
        opts[a] = next(it, "")
    try:
        t = target(opts["--ref"], opts["--reviews"])
    except subprocess.CalledProcessError as e:
        print(f"git failed: {e.stderr.strip()}", file=sys.stderr)
        return 2
    if t is not None:
        print(json.dumps(t, indent=2))
    else:
        print("no release on main without a review: nothing to review", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
