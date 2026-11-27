"""Stop hook: catches a `LAB_LIVE_EXECUTE` assignment that reached the branch by any route, Bash included (#3090).

`pre_tool_use.py` judges Edit, Write and MultiEdit, but a Bash `sed -i`, heredoc or script changes files unseen. So
when Claude is about to stop, this diffs the branch (its commits, the working tree and untracked files) against
`origin/develop` (else `HEAD`) and, when an added line sets the flag outside docs and tests (the same pattern and
exemptions as `pre_tool_use.py`), returns `{"decision": "block"}` with the files, which Claude Code shows to Claude
so it reverts them before stopping. Exits 0 with no output when `stop_hook_active` is set (no loop), outside a git
repo, or when nothing new sets the flag. Listed in `docs/reference/agent-guardrails.md`.
"""
import json
import os
import subprocess
import sys
from collections import Counter

from pre_tool_use import exempt, flag_lines

MAX_UNTRACKED_BYTES = 1_000_000


def git(cwd: str, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd or None, capture_output=True, text=True, timeout=20,
                          check=True).stdout


def base(cwd: str) -> str:
    try:
        return git(cwd, "merge-base", "HEAD", "origin/develop").strip()
    except subprocess.CalledProcessError:
        return "HEAD"


def tracked_changes(cwd: str) -> dict[str, tuple[str, str]]:
    """Per file, the removed and added lines between the base and the working tree."""
    out: dict[str, tuple[list[str], list[str]]] = {}
    path = ""
    for line in git(cwd, "diff", "-U0", "--no-color", "--no-ext-diff", base(cwd)).splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else ""
        elif line.startswith("--- "):
            continue
        elif path and line[:1] in "+-":
            out.setdefault(path, ([], []))[line[0] == "+"].append(line[1:])
    return {p: ("\n".join(old), "\n".join(new)) for p, (old, new) in out.items()}


def untracked(cwd: str) -> dict[str, tuple[str, str]]:
    root = git(cwd, "rev-parse", "--show-toplevel").strip()
    out = {}
    for rel in git(cwd, "ls-files", "--others", "--exclude-standard", "--full-name", "-z", ":/").split("\0"):
        full = os.path.join(root, rel)
        if rel and os.path.isfile(full) and os.path.getsize(full) <= MAX_UNTRACKED_BYTES:
            with open(full, encoding="utf-8", errors="replace") as f:
                out[rel] = ("", f.read())
    return out


def offenders(cwd: str) -> list[str]:
    changes = {**tracked_changes(cwd), **untracked(cwd)}
    found = []
    for path, (old, new) in sorted(changes.items()):
        if exempt(path):
            continue
        found += [f"{path}: {line}" for line in (flag_lines(new) - flag_lines(old))]
    return found


def main() -> int:
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return 0
    if event.get("stop_hook_active"):
        return 0
    try:
        found = offenders(event.get("cwd") or os.getcwd())
    except (OSError, subprocess.SubprocessError):
        return 0  # not a repo or git failed: the CI suites and review stay the gate
    if found:
        reason = ("Blocked by .claude/hooks/stop.py: this branch sets LAB_LIVE_EXECUTE; only the owner changes it "
                  "(AGENTS.md \"Execution safety\"). Revert these lines before stopping, and propose the change in "
                  "the PR body instead:\n" + "\n".join(found))
        print(json.dumps({"decision": "block", "reason": reason}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
