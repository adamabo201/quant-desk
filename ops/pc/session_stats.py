#!/usr/bin/env python3
"""What Claude Code sessions on this PC actually did, from their local transcripts: skills loaded, roles started,
repeated command families, and what filled the context. The evidence step of the `skill-audit` skill (step 2).

Usage:
    python3 ops/pc/session_stats.py                 # the last 30 days, this repo's transcripts
    python3 ops/pc/session_stats.py --days 7 --top 15
    python3 ops/pc/session_stats.py --dir <transcripts dir>

Reads `~/.claude/projects/<this checkout's slug>/**/*.jsonl` (subagent transcripts included; a tool call seen twice is
counted once). Prints counts and sizes only: no prompt, file content or command output, so the report is safe to
paste into a PR. Sizes are characters of tool results as stored (an image is stored base64, so screenshots count
for more bytes than tokens). Read-only; stdlib only.

Why (2026-11-13 audit): skills were invoked 16 times in a month while roles were started 465 times, and sessions ran
the suites by hand about 2,000 times through improvised WSL commands; `Role:` trailers alone showed neither.
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import sys
import time
from pathlib import Path

REPO_MARK = "polymarket-research-desk/"


def family(cmd: str) -> str:
    """A shell command's family: `gh pr checks`, `git worktree add`, `suite:lab`, `read:sed -n`, `wsl` ..."""
    cmd = re.sub(r"^\s*(cd [^&;]+(&&|;)\s*)+", "", cmd.strip())
    cmd = re.sub(r"^(export \w+=\S+;?\s*|\w+=\S+\s+)+", "", cmd)
    if re.search(r"\bwsl(\.exe)?\b", cmd):
        return "wsl (suites or git through WSL)"
    if "ops/check.py" in cmd:
        return "ops/check.py"
    if "tests.parallel" in cmd:
        return "suite: tests.parallel"
    if "unittest" in cmd:
        return "suite: unittest"
    if "node --test" in cmd:
        return "suite: node --test"
    cmd = re.sub(r"^git -C \S+", "git", cmd)
    t = cmd.split()
    if not t:
        return ""
    if t[0] in ("sed", "cat", "head", "tail", "grep", "rg", "wc", "awk") and "-i" not in t[:3]:
        return f"read: {t[0]}"
    if t[0] in ("gh", "git") and len(t) > 2:
        return " ".join(t[:3] if not t[2].startswith("-") else t[:2])
    return " ".join(t[:2])


def default_dir(cwd: Path) -> Path:
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(cwd.resolve()))
    return Path.home() / ".claude" / "projects" / slug


def collect(root: Path, since: float) -> dict:
    seen: set[str] = set()
    pending: dict[str, tuple[str, dict]] = {}
    c = {k: collections.Counter() for k in ("tools", "skills", "agents", "bash", "bash_chars", "read_chars",
                                            "result_chars", "slash")}
    sessions = compactions = 0
    for f in root.glob("**/*.jsonl"):
        if f.stat().st_mtime < since:
            continue
        sessions += "subagents" not in f.parts
        for line in f.open(encoding="utf-8", errors="replace"):
            if '"compact_boundary"' in line:
                compactions += 1
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            content = (d.get("message") or {}).get("content")
            if isinstance(content, str):
                for name in re.findall(r"<command-name>/?([\w:-]+)</command-name>", content):
                    c["slash"][name] += 1
                continue
            for b in content if isinstance(content, list) else []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_use" and b.get("id") not in seen:
                    seen.add(b.get("id"))
                    name, inp = b.get("name", "?"), b.get("input") or {}
                    pending[b.get("id")] = (name, inp)
                    c["tools"][name] += 1
                    if name == "Skill":
                        c["skills"][inp.get("skill", "?")] += 1
                    if name in ("Agent", "Task"):
                        c["agents"][inp.get("subagent_type") or "general-purpose"] += 1
                    if name == "Bash":
                        c["bash"][family(inp.get("command", ""))] += 1
                    for skill in re.findall(r"skills/([a-z0-9-]+)/SKILL\.md", json.dumps(inp)):
                        c["skills"][f"{skill} (file read)"] += 1
                elif b.get("type") == "tool_result" and b.get("tool_use_id") in pending:
                    name, inp = pending.pop(b["tool_use_id"])
                    body = b.get("content")
                    size = len(body) if isinstance(body, str) else len(json.dumps(body))
                    c["result_chars"][name] += size
                    if name == "Bash":
                        c["bash_chars"][family(inp.get("command", ""))] += size
                    if name == "Read":
                        path = str(inp.get("file_path", "")).replace("\\", "/")
                        path = path.split(REPO_MARK)[-1]
                        path = re.sub(r"^.*?/(\.claude/worktrees/[^/]+|desk-[^/]+|wt-[^/]+)/", "", path)
                        kind = "image" if re.search(r"\.(png|jpe?g|gif|webp)$", path, re.I) else path
                        c["read_chars"][kind] += size
    return {"sessions": sessions, "compactions": compactions, **c}


def report(stats: dict, top: int) -> str:
    out = [f"{stats['sessions']} sessions, {stats['compactions']} context compactions"]
    titles = [("tools", "Tool calls"), ("skills", "Skills (Skill tool, or SKILL.md opened by path)"),
              ("slash", "Slash commands"), ("agents", "Subagents started, by type"),
              ("bash", "Shell command families, by calls"), ("bash_chars", "Shell command families, by output chars"),
              ("result_chars", "Tool output chars, by tool"), ("read_chars", "Read output chars, by file (images pooled)")]
    for key, title in titles:
        out.append(f"\n{title}")
        out += [f"  {n:>10,}  {k}" for k, n in stats[key].most_common(top)] or ["  none"]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=float, default=30)
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--dir", type=Path, help="transcripts directory (default: this checkout's)")
    args = ap.parse_args(sys.argv[1:] if argv is None else argv)
    root = args.dir or default_dir(Path.cwd())
    if not root.is_dir():
        print(f"session_stats: no transcripts at {root}", file=sys.stderr)
        return 2
    print(report(collect(root, time.time() - args.days * 86400), args.top))
    return 0


if __name__ == "__main__":
    sys.exit(main())
