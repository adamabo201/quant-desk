#!/bin/bash
# SessionStart hook (CLAUDE.md "How a session works").
# 0. Every session (Mac, Windows, cloud): print .claude/STATE.md and the top three `in-progress` issues (gh, 5 s, or
#    nothing: issues are the to-do list).
#    Hook stdout becomes session context, so a session starts from the handover state instead of scanning the repo.
# Cloud sessions only:
# 1. A .venv on the Dockerfile's Python (3.12 when installed, else python3) with both requirements files and ruff,
#    so the lab, service and ops suites and the lint run exactly as in `ci`.
# 2. PATH for the session: the venv first, then ops/github/ghrest (the `gh` REST adapter: cloud sessions cannot use
#    GraphQL, which the release and verdict scripts' gh subcommands need), then the rest.
# Idempotent: a second run only re-checks the installs. Synchronous: the session starts once this is done.
set -euo pipefail
cd "$CLAUDE_PROJECT_DIR"
if [ -f .claude/STATE.md ]; then
  echo "=== .claude/STATE.md ==="
  cat .claude/STATE.md
fi
if command -v gh >/dev/null 2>&1 && command -v timeout >/dev/null 2>&1; then
  ISSUES=$(timeout 5 gh issue list --label in-progress --limit 3 --json number,title \
    --jq '.[] | "- #\(.number) \(.title)"' 2>/dev/null) || ISSUES=""
  if [ -n "$ISSUES" ]; then
    echo "=== in-progress issues (top 3; gh issue list for the rest) ==="
    echo "$ISSUES"
  fi
fi
# A worktree one side of WSL/Windows made looks missing from the other, so gc must never expire its registration
# (#3021); session worktrees are also made with --lock (docs/operations/local-pc.md), which stops an explicit prune.
[ "$(git config --get gc.worktreePruneExpire 2>/dev/null)" = never ] || git config gc.worktreePruneExpire never 2>/dev/null || true
[ "${CLAUDE_CODE_REMOTE:-}" = "true" ] || exit 0
PY=$(command -v python3.12 || command -v python3)
[ -x .venv/bin/python ] || "$PY" -m venv .venv
.venv/bin/pip install -q --require-hashes --no-deps -r requirements-test.lock && .venv/bin/pip install -q ruff==0.16.8
# The adapter is copied outside the checkout: ops/release.sh checks out other branches while it runs, and a branch
# without ops/github/ghrest/ would otherwise drop the adapter from PATH mid-release.
mkdir -p "$HOME/.local/ghrest"
install -m 755 ops/github/ghrest/gh "$HOME/.local/ghrest/gh"
if [ -n "${CLAUDE_ENV_FILE:-}" ]; then
  echo "export PATH=\"$CLAUDE_PROJECT_DIR/.venv/bin:$HOME/.local/ghrest:\$PATH\"" >> "$CLAUDE_ENV_FILE"
  echo 'export GH_PAGER=cat' >> "$CLAUDE_ENV_FILE"
fi
echo "session-start: venv on $(.venv/bin/python --version), ruff $(.venv/bin/ruff --version | cut -d' ' -f2), gh REST adapter on PATH"
