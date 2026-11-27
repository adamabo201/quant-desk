#!/usr/bin/env python3
"""Release-notes helpers for ops/release.sh (#475): which changed files deploy production (the "nothing deployable"
gate and the notes' "Redeploys" line) and each released PR's roles.

Watched files. Production redeploys only when a push to main touches a path that `.github/workflows/deploy.yml`
lists under `on.push.paths` (ADR 0031, #1605). GitHub's rule, which the matcher applies: the last pattern that matches
a file decides, and a "!" pattern excludes what an earlier one included; `**` crosses directories. The file is read
with the stdlib (no YAML library): the `paths:` list under `push:` under the top-level `on:`.

Redeploys. Every real release commits the `terminal/RELEASE` marker (MARKER), so the line is computed over the files
the release ships: the diff origin/main..candidate plus the release commit's own files. "yes" when any of them is
watched, saying whether only the marker is (the bot restarts on unchanged code); "no" when none is.

Roles. A PR's roles are its `role:` labels; a PR without one takes the `Role:` trailers of its own commits
(<merge>^1..<merge>^2, merges excluded), so the notes stop rendering `(branch; )` (deploy reviews, 12 flags).

Live issues (#2047). Once a release is live, each issue a released PR closes (its standalone `Closes #n` paragraph,
read with ops/github/issue_closure.py, the same rule that closed it on the develop merge) gets one comment: "Live in
production: release #N (sha), date." An issue that already holds that line for the release is skipped, so a re-run
posts nothing twice. --dry-run prints the comments and posts none. Advisory: ops/release.sh never fails on it.

Expired notes (#2292). docs/process/autonomy.md keeps release notes in the tree for KEEP_DAYS; `expired` prints the notes
files dated more than KEEP_DAYS before the newest one, and ops/release.sh deletes them in the release commit. Their
content stays in git history and in desk.sqlite (lab/core/desk_db.py imports each release once and never deletes it).
ops/github/wiki.py's Changes page covers the same window (its DAYS is KEEP_DAYS).

Usage (from the repository root; file lists one per line on stdin):
  ops/release_notes.py watched   [--workflow FILE]  print the stdin files deploy.yml watches, in input order
  ops/release_notes.py redeploys [--workflow FILE]  print the notes' "Redeploys: yes/no" line for the stdin files
  ops/release_notes.py roles LABELS RANGE           print the PR's roles: LABELS (", "-joined) when set, else the
                                                    Role: trailers of the non-merge commits in RANGE
  ops/release_notes.py live-issues [--dry-run] RELEASE SHA DATE PR...
                                                    comment once on each issue the PRs close that it is live
  ops/release_notes.py expired [DIR]                print DIR's notes files (default docs/releases) older than
                                                    KEEP_DAYS before the newest, oldest first
Stdlib only.
"""
from __future__ import annotations

import datetime as dt
import fnmatch
import os
import re
import subprocess
import sys

MARKER = "terminal/RELEASE"
NOTES_DIR = "docs/releases"
KEEP_DAYS = 14                     # docs/process/autonomy.md "Limits": release notes in the tree for the last 14 days
NOTES_NAME = re.compile(r"^(\d{4}-\d\d-\d\d)-\d{4}\.md$")   # docs/releases/YYYY-MM-DD-HHMM.md (ops/release.sh)
WORKFLOW = ".github/workflows/deploy.yml"
SHOWN = 10                                           # watched files named in the Redeploys line
ROLE_VALUE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")   # keeps `(branch; role)` parseable (lab/desk/journal.py)
NO_ROLE = "no role"
SOURCE = "deploy.yml paths"


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def parse_push_paths(text: str) -> list[str]:
    """`on.push.paths` of a workflow, in order. Raises ValueError when the list is missing or empty, so a broken
    workflow stops the release instead of reading as "nothing deployable"."""
    path: list[str] = []          # the keys we are inside: [] -> ["on"] -> ["on", "push"] -> ["on", "push", "paths"]
    levels: list[int] = []
    out: list[str] = []
    for raw in text.splitlines():
        line = raw.split(" #", 1)[0].rstrip() if not raw.lstrip().startswith("#") else ""
        if not line.strip():
            continue
        ind = _indent(line)
        while levels and ind <= levels[-1] and not (path == ["on", "push", "paths"] and ind == levels[-1]
                                                       and line.strip().startswith("- ")):
            levels.pop()
            path.pop()
        body = line.strip()
        if path == ["on", "push", "paths"]:
            if body.startswith("- "):
                out.append(body[2:].strip().strip("\"'"))
            continue
        key = body.split(":", 1)[0].strip().strip("\"'")
        if body.endswith(":") and [*path, key] in (["on"], ["on", "push"], ["on", "push", "paths"]):
            path.append(key)
            levels.append(ind)
    if not out:
        raise ValueError("no on.push.paths list in the deploy workflow")
    return out


def load_patterns(path: str = WORKFLOW) -> list[str]:
    """deploy.yml's `on.push.paths`: the files whose change redeploys production."""
    with open(path, encoding="utf-8") as fh:
        return parse_push_paths(fh.read())


def watched(path: str, patterns: list[str]) -> bool:
    """Whether a push to main that changes `path` deploys production: the last matching pattern decides."""
    hit = False
    for p in patterns:
        if fnmatch.fnmatch(path, p.lstrip("!").lstrip("/").replace("**", "*")):
            hit = not p.startswith("!")
    return hit


def deployable(files: list[str], patterns: list[str]) -> list[str]:
    """The files deploy.yml watches, in input order (blank lines dropped)."""
    return [f for f in files if f and watched(f, patterns)]


def redeploy_line(files: list[str], patterns: list[str]) -> str:
    """The notes' Redeploys line for the files a release ships (its diff plus the release commit's files)."""
    hits = list(dict.fromkeys(deployable(files, patterns)))
    if not hits:
        return (f"**Redeploys: no.** No file in this release matches the {SOURCE}, so production is not rebuilt "
                "and the bot is not restarted.")
    code = [f for f in hits if f != MARKER]
    if not code:
        return (f"**Redeploys: yes**, through the `{MARKER}` marker only: no other change in this release matches "
                f"the {SOURCE}, so production is rebuilt and the bot restarts on unchanged code.")
    shown = ", ".join(f"`{f}`" for f in code[:SHOWN])
    more = f" and {len(code) - SHOWN} more" if len(code) > SHOWN else ""
    marker = f", plus the `{MARKER}` marker" if MARKER in hits else ""
    return (f"**Redeploys: yes.** Production is rebuilt and the bot restarts: the {SOURCE} match "
            f"{len(code)} changed file{'s' if len(code) != 1 else ''} ({shown}{more}){marker}.")


def parse_roles(trailer_text: str) -> list[str]:
    """Unique Role: trailer values (one per line, as `git log --format=%(trailers:key=Role,valueonly)` prints them),
    sorted. A value that is not a plain role name (spaces, parentheses, markup) is dropped, not rendered."""
    vals = {v.strip() for v in trailer_text.splitlines()}
    return sorted(v for v in vals if v and ROLE_VALUE.match(v))


def pr_roles(labels: str, trailer_text: str) -> str:
    """The roles a release lists for a PR: its role: labels when it has any, else its commits' Role: trailers."""
    if labels.strip():
        return labels.strip()
    return ", ".join(parse_roles(trailer_text)) or NO_ROLE


def trailer_text(rev_range: str) -> str:
    """The Role: trailers of the non-merge commits in `rev_range` (git log, run in the current repository)."""
    return subprocess.run(["git", "log", "--no-merges", "--format=%(trailers:key=Role,valueonly)", rev_range],
                          check=True, capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout


def live_line(release: str, sha: str, day: str) -> str:
    """The first line of the live comment; also the marker that makes a re-run skip the issue."""
    return f"Live in production: release #{release} ({sha}), {day}."


def _gh(args: list[str]) -> str:
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout


def live_issues(release: str, sha: str, day: str, prs: list[str], dry_run: bool = False, gh=_gh) -> list[str]:
    """Comment once on each issue the released PRs close; returns one line per issue (posted, skipped or failed)."""
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'github')
    if here not in sys.path:
        sys.path.insert(0, here)
    from issue_closure import closing_issues   # the rule that closed the issue on the develop merge
    line = live_line(release, sha, day)
    shipped: dict[int, list[str]] = {}
    out: list[str] = []
    for n in prs:
        try:
            body = gh(["api", "-q", '.body // ""', f"repos/{{owner}}/{{repo}}/pulls/{n}"])
        except subprocess.CalledProcessError:
            out.append(f"#{n}: could not read the PR body; its issues get no live comment")
            continue
        for issue in closing_issues(body):
            shipped.setdefault(issue, []).append(f"#{n}")
    for issue, by in sorted(shipped.items()):
        text = f"{line} Shipped by {', '.join(by)}; notes in `docs/releases/`."
        if dry_run:
            out.append(f"#{issue}: would comment: {text}")
            continue
        try:
            seen = gh(["api", "--paginate", "-q", ".[].body", f"repos/{{owner}}/{{repo}}/issues/{issue}/comments"])
            if line in seen:
                out.append(f"#{issue}: already told")
                continue
            gh(["api", "-X", "POST", "-f", f"body={text}", f"repos/{{owner}}/{{repo}}/issues/{issue}/comments"])
            out.append(f"#{issue}: commented")
        except subprocess.CalledProcessError:
            out.append(f"#{issue}: comment failed")
    return out


def expired(folder: str = NOTES_DIR, keep_days: int = KEEP_DAYS) -> list[str]:
    """The notes files in `folder` dated more than `keep_days` before the newest one, oldest first; files not named
    like notes are never listed."""
    try:
        names = sorted(n for n in os.listdir(folder) if NOTES_NAME.match(n))
    except FileNotFoundError:
        return []
    if not names:
        return []
    newest = dt.date.fromisoformat(NOTES_NAME.match(names[-1]).group(1))
    cutoff = (newest - dt.timedelta(days=keep_days)).isoformat()
    return [f"{folder}/{n}" for n in names if NOTES_NAME.match(n).group(1) < cutoff]


def main(argv: list[str]) -> int:
    if argv[:1] in (["watched"], ["redeploys"]):
        workflow = WORKFLOW
        if len(argv) == 3 and argv[1] == "--workflow":
            workflow = argv[2]
        elif len(argv) != 1:
            print(__doc__, file=sys.stderr)
            return 2
        try:
            patterns = load_patterns(workflow)
        except (OSError, ValueError) as e:
            print(f"release_notes: cannot read the deploy paths from {workflow}: {e}", file=sys.stderr)
            return 1
        files = [f for f in sys.stdin.read().splitlines() if f]
        if argv[0] == "watched":
            out = deployable(files, patterns)
            if out:
                print("\n".join(out))
        else:
            print(redeploy_line(files, patterns))
        return 0
    if argv[:1] == ["roles"] and len(argv) == 3:
        labels, rev_range = argv[1], argv[2]
        print(pr_roles(labels, "" if labels.strip() else trailer_text(rev_range)))
        return 0
    if argv[:1] == ["live-issues"]:
        rest = argv[1:]
        dry = "--dry-run" in rest
        rest = [a for a in rest if a != "--dry-run"]
        if len(rest) < 3:
            print(__doc__, file=sys.stderr)
            return 2
        for row in live_issues(rest[0], rest[1], rest[2], rest[3:], dry_run=dry):
            print(f"live issue {row}")
        return 0
    if argv[:1] == ["expired"] and len(argv) <= 2:
        for path in expired(*argv[1:]):
            print(path)
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
