"""Status line: model, git branch, context use and the session's estimated cost.

Reads the status line JSON on stdin (https://code.claude.com/docs/en/statusline) and prints one line, for example
`Opus | claude/topic | ctx 23% | $0.42`. The branch comes from `.git/HEAD`, no git process, so it stays fast at
every refresh. `cost.total_cost_usd` is Claude Code's client-side estimate at list price, not the bill
(`docs/strategy/costs.md` holds the real figures). Listed in `docs/reference/agent-guardrails.md`.
"""
import json
import os
import sys


def branch(start: str) -> str:
    d = os.path.abspath(start or ".")
    while True:
        git = os.path.join(d, ".git")
        if os.path.isfile(git):  # a worktree: ".git" names the real git dir
            with open(git, encoding="utf-8") as f:
                line = f.read().strip()
            git = os.path.join(d, line.removeprefix("gitdir:").strip())
        if os.path.isdir(git):
            try:
                with open(os.path.join(git, "HEAD"), encoding="utf-8") as f:
                    head = f.read().strip()
            except OSError:
                return ""
            return head.removeprefix("ref: refs/heads/") if head.startswith("ref:") else head[:8]
        parent = os.path.dirname(d)
        if parent == d:
            return ""
        d = parent


def line(data: dict) -> str:
    model = (data.get("model") or {}).get("display_name") or "?"
    ws = data.get("workspace") or {}
    parts = [model, branch(ws.get("current_dir") or data.get("cwd") or "") or "no git"]
    pct = (data.get("context_window") or {}).get("used_percentage")
    parts.append(f"ctx {int(pct)}%" if isinstance(pct, (int, float)) else "ctx -")
    cost = (data.get("cost") or {}).get("total_cost_usd") or 0
    parts.append(f"${cost:.2f}")
    return " | ".join(parts)


def main() -> int:
    try:
        data = json.load(sys.stdin)
    except ValueError:
        data = {}
    print(line(data))
    return 0


if __name__ == "__main__":
    sys.exit(main())
