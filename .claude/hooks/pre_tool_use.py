"""PreToolUse hook: a second line of defence behind the permission denies in `.claude/settings.json`, which stay.

Blocks (exit 2, the reason on stderr, which Claude Code shows to Claude as the denial reason):
- Edit, Write or MultiEdit of a `.env` file (`.env`, `.env.*`, `.envrc`): credentials never pass through a session.
- Edit, Write or MultiEdit that adds or changes an assignment of `LAB_LIVE_EXECUTE` (only the owner changes it,
  AGENTS.md "Execution safety"); docs (`.md`) and tests may name it.
- Bash `git push` that targets `main`: a `main` refspec, `--all` or `--mirror`, or a bare push while on `main`.
- Bash branch switch in a shared main checkout (#2176): `git switch <x>`, `git checkout <ref>` or `-b`, `gh pr
  checkout`, run in a main checkout (its git dir is the common dir) that has other worktrees, so another session's
  checkout never moves. Switching to `develop` and `git checkout -- <path>` (or an existing path) pass; so does any
  worktree, a clone with no other worktree (cloud sessions, routines) and a session started with
  `DESK_GUARD_MAIN_SWITCH=1`. A leading `cd <dir> &&` or `git -C <dir>` sets the checkout judged.
- Bash `git worktree prune`, also behind `wsl.exe`, `sudo` or `env` and inside a `bash -lc '...'` string, where the
  settings deny rules do not see it: under WSL every Windows-made worktree looks missing, so a prune drops live ones.
Everything else exits 0 with no output, so the normal permission flow decides. Input: the hook JSON on stdin
(https://code.claude.com/docs/en/hooks). Listed with the other hooks in `docs/reference/agent-guardrails.md`.
"""
import json
import os
import re
import shlex
import subprocess
import sys
from collections import Counter

EDIT_TOOLS = {"Edit", "Write", "MultiEdit"}
FLAG_SET = re.compile(r"""\bLAB_LIVE_EXECUTE\b['"]?\s*\]?\s*(?:=(?!=)|:)\s*\S|setdefault\(\s*['"]LAB_LIVE_EXECUTE""")
SEGMENT = re.compile(r"&&|\|\||[;|&\n]")
# `git worktree prune` where a command starts: the segment's start, the string a shell runs (`-c '...'`, `-lc "..."`),
# or after a `wsl`, `sudo` or `env` wrapper. Text that only names it (a grep pattern, a commit message) passes.
PRUNE = re.compile(r"""(?:^[\s(]*|-\w*c\s+['"]\s*|^\s*(?:wsl(?:\.exe)?|sudo|env)\b[^'"]*?\s)"""
                   r"""git(?:\s+-[cC]\s+\S+)*\s+worktree\s+prune\b""")


def is_env_file(path: str) -> bool:
    name = path.replace("\\", "/").rsplit("/", 1)[-1]
    return name == ".env" or name.startswith(".env.") or name == ".envrc"


def flag_lines(text: str) -> Counter:
    """The lines that set LAB_LIVE_EXECUTE, as a multiset, so an edit that keeps one unchanged adds nothing."""
    return Counter(line.strip() for line in (text or "").splitlines() if FLAG_SET.search(line))


def exempt(path: str) -> bool:
    p = path.replace("\\", "/")
    name = p.rsplit("/", 1)[-1]
    return (p.endswith(".md") or "/tests/" in f"/{p}" or name.startswith("test_") or name.endswith("-test.mjs"))


def edit_reason(tool: str, ti: dict) -> str | None:
    path = ti.get("file_path") or ""
    if is_env_file(path):
        return f"{path}: .env files hold credentials; agents never edit them (AGENTS.md rule 4)."
    if exempt(path):
        return None
    if tool == "Write":
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                old = f.read()
        except OSError:
            old = ""
        pairs = [(old, ti.get("content") or "")]
    elif tool == "MultiEdit":
        pairs = [(e.get("old_string") or "", e.get("new_string") or "") for e in ti.get("edits") or []]
    else:
        pairs = [(ti.get("old_string") or "", ti.get("new_string") or "")]
    if any(flag_lines(new) - flag_lines(old) for old, new in pairs):
        return (f"{path}: this sets LAB_LIVE_EXECUTE; only the owner changes it (AGENTS.md \"Execution safety\"). "
                "Read it, never assign it; propose the change in the PR body.")
    return None


def current_branch(cwd: str) -> str:
    try:
        out = subprocess.run(["git", "symbolic-ref", "--short", "-q", "HEAD"], cwd=cwd or None, capture_output=True,
                             text=True, timeout=5)
        return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def pushes_main(segment: str, cwd: str) -> bool:
    try:
        words = shlex.split(segment)
    except ValueError:
        words = segment.split()
    if "git" not in words or "push" not in words[words.index("git"):]:
        return False
    i = words.index("git") + 1
    while i < len(words) and words[i] != "push":  # git -C <dir> / -c k=v before the subcommand
        if words[i] in ("-C", "-c"):
            if words[i] == "-C" and i + 1 < len(words):
                cwd = os.path.join(cwd or "", words[i + 1])
            i += 1
        i += 1
    args = words[i + 1:]
    if any(a in ("--all", "--mirror") for a in args):
        return True
    positional = [a for a in args if not a.startswith("-")]
    refspecs = positional[1:]  # the first is the remote
    for spec in refspecs:
        dst = spec.lstrip("+").split(":")[-1].removeprefix("refs/heads/")
        if dst == "main" or (dst == "HEAD" and current_branch(cwd) == "main"):
            return True
    return not refspecs and current_branch(cwd) == "main"


def git(cwd: str, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd or None, capture_output=True, text=True, timeout=5,
                          check=True).stdout


def shared_main_checkout(cwd: str) -> bool:
    """A main checkout (git dir == common dir) with at least one other worktree registered."""
    dirs = git(cwd, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir").split()
    if len(dirs) != 2 or os.path.normcase(dirs[0]) != os.path.normcase(dirs[1]):
        return False
    return "\nworktree " in git(cwd, "worktree", "list", "--porcelain")  # a second entry


def native(path: str) -> str:
    """A Git Bash path (`/c/Users/...`) as Windows Python opens it (`c:/Users/...`); unchanged elsewhere."""
    m = re.match(r"^/([a-zA-Z])(/|$)", path) if os.name == "nt" else None
    return f"{m.group(1)}:/{path[3:]}" if m else path


def switches_branch(words: list[str], cwd: str) -> tuple[bool, str]:
    """Whether a command moves HEAD to another branch, and the dir it runs in (after `git -C`)."""
    if words[:3] == ["gh", "pr", "checkout"]:
        return True, cwd
    if not words or words[0] != "git":
        return False, cwd
    i = 1
    while i < len(words) and words[i].startswith("-"):  # git -C <dir> / -c k=v before the subcommand
        if words[i] == "-C" and i + 1 < len(words):
            cwd = os.path.join(cwd or "", native(words[i + 1]))
        i += 2 if words[i] in ("-C", "-c") else 1
    sub, args = (words[i], words[i + 1:]) if i < len(words) else ("", [])
    if sub not in ("switch", "checkout") or "--" in args:
        return False, cwd
    if any(a in ("-c", "-C", "-b", "-B", "--create", "--force-create", "--orphan", "--detach", "-") for a in args):
        return True, cwd
    positional = [a for a in args if not a.startswith("-")]
    if not positional or positional[0] == "develop":
        return False, cwd
    if sub == "checkout" and os.path.exists(os.path.join(cwd or ".", positional[0])):
        return False, cwd  # `git checkout <path>` restores a file
    return True, cwd


def switch_reason(segments: list[str], cwd: str) -> str | None:
    if os.environ.get("DESK_GUARD_MAIN_SWITCH") == "1":
        return None
    try:
        for segment in segments:
            words = shlex.split(segment)
            if words[:1] == ["cd"] and len(words) == 2:
                cwd = os.path.join(cwd or "", native(os.path.expanduser(words[1])))
                continue
            moves, where = switches_branch(words, cwd)
            if moves and shared_main_checkout(where):
                return ("a branch switch in the shared main checkout moves every session using it (AGENTS.md "
                        "\"Session start and leases\"). Work in your own worktree: git worktree add "
                        ".claude/worktrees/<topic> -b <branch> origin/develop. The owner may start a session with "
                        "DESK_GUARD_MAIN_SWITCH=1.")
    except (OSError, ValueError, subprocess.SubprocessError):
        return None  # unsure: let the permission flow decide
    return None


def bash_reason(ti: dict, cwd: str) -> str | None:
    segments = [s.strip() for s in SEGMENT.split(ti.get("command") or "") if s.strip()]
    for segment in segments:
        if PRUNE.search(segment):
            return ("git worktree prune is blocked: under WSL every Windows-made worktree looks missing, so it deletes "
                    "live sessions' registrations (docs/operations/local-pc.md). Remove only your own worktree: "
                    "git worktree unlock <path> && git worktree remove <path>.")
        if pushes_main(segment, cwd):
            return ("git push to main is blocked: main changes only through ops/release.sh (AGENTS.md \"Shipping\"). "
                    "Push your branch and open a PR to develop.")
    return switch_reason(segments, cwd)


def main() -> int:
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return 0
    tool, ti = event.get("tool_name"), event.get("tool_input") or {}
    reason = None
    if tool in EDIT_TOOLS:
        reason = edit_reason(tool, ti)
    elif tool == "Bash":
        reason = bash_reason(ti, event.get("cwd") or "")
    if reason:
        print(f"Blocked by .claude/hooks/pre_tool_use.py: {reason}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
