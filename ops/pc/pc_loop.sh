#!/usr/bin/env bash
# The owner PC's unattended loops, run inside WSL from DESK_REPO (ops/pc/pc_loop.ps1 schedules them on Windows).
# They run when there is work, not on a timer (owner, 2026-11-22):
#   ops/pc/pc_loop.sh research [max_turns]   weekly (ADR 0034): `claude -p` with docs/routines/research.md's prompt,
#                                         only when lab/experiments/QUEUE.md has a ready row (status `open`, not
#                                         `needs code`, a data check or a forward row before its look) or an
#                                         idea-loop PR is open; otherwise exit 0, no Claude call
#   ops/pc/pc_loop.sh ideas                  weekly (ADR 0036): `ops/pc/research_local.sh ideas --ideas 5`; no Claude call
#   ops/pc/pc_loop.sh ratings                nightly (#2478): `ops/pc/research_local.sh ratings`; no Claude call
#   ops/pc/pc_loop.sh okx-pull               weekly (#3652): `python -m lab.research.studies.equity_perp_funding_carry
#                                         --pull-okx` into the main checkout's data/cache (OKX keeps about three
#                                         months of funding, so a missed pull loses data); no Claude call, no PR
# Each run is a fresh detached worktree of origin/develop, removed afterwards. The research step's tool allowlist is
# research scripts, git, `gh pr`/`gh issue` and file edits: no gcloud, ssh, terraform or production access, so it can
# open PRs and nothing else; merges and money paths stay with the owner. The weekly improve step was cut on
# 2026-11-22: the monthly `cost-review` is run by hand. Output goes to stdout (pc_loop.ps1 logs it).
set -euo pipefail
MODE=${1:-}
MAX_TURNS=${2:-120}
case "$MODE" in research|ideas|ratings|okx-pull) ;; *) echo "usage: ops/pc/pc_loop.sh <research|ideas|ratings|okx-pull> [max_turns]" >&2; exit 2 ;; esac
[[ "$MAX_TURNS" =~ ^[0-9]+$ ]] || { echo "max_turns must be a number" >&2; exit 2; }
# The one checkout on the owner PC, used from WSL (docs/operations/local-pc.md): DESK_REPO (pc_loop.ps1 sets it), else
# the checkout this script sits in, else the Windows checkout's WSL path. A missing one stops here, by name.
DESK=${DESK_REPO:-$(git -C "$(dirname "${BASH_SOURCE[0]}")" rev-parse --show-toplevel 2>/dev/null ||
  echo /mnt/c/Users/owner/Documents/projects/polymarket-research-desk)}
git -C "$DESK" rev-parse --git-dir >/dev/null 2>&1 ||
  { echo "no desk checkout at $DESK: set DESK_REPO (pc_loop.ps1 -Repo) to the repo's WSL path" >&2; exit 3; }
STAMP=$(date -u +%Y%m%dT%H%MZ)
git -C "$DESK" fetch -q origin develop
WORK=$(mktemp -d)/$MODE-$STAMP
git -C "$DESK" worktree add -q --detach "$WORK" origin/develop
trap 'git -C "$DESK" worktree remove --force "$WORK" 2>/dev/null || true' EXIT
cd "$WORK"
echo "== $MODE loop $STAMP on $(git log --oneline -1)"
if [ "$MODE" = ideas ]; then RC=0; bash ops/pc/research_local.sh ideas --ideas 5 || RC=$?; exit "$RC"; fi
if [ "$MODE" = ratings ]; then RC=0; bash ops/pc/research_local.sh ratings || RC=$?; exit "$RC"; fi
# The OKX funding archive (#3652): it writes only data/cache/equity_perp_funding_carry/okx-funding.json in the main
# checkout's cache (as research_local.sh, so it outlives this worktree) and no results file, so no PR. It exits
# non-zero on a refusal (OKX lists no SPY or QQQ X-perp) or a network fault, and 5 when a name's fetch failed (the
# pull reports that name's error and keeps the others): the task's Last Run Result and the log show it.
if [ "$MODE" = okx-pull ]; then
  DESK_VENV=${DESK_VENV:-$HOME/.venvs/desk}
  [ -x "$DESK_VENV/bin/python" ] || { echo "no Linux venv at $DESK_VENV: run ops/pc/wsl_setup.sh or set DESK_VENV" >&2; exit 2; }
  RC=0
  OUT=$(LAB_CACHE=${LAB_CACHE:-$DESK/data/cache} "$DESK_VENV/bin/python" -m lab.research.studies.equity_perp_funding_carry \
    --pull-okx) || RC=$?
  echo "$OUT"
  if [ "$RC" = 0 ] && grep -q '"error"' <<<"$OUT"; then echo "== okx-pull: a name's fetch failed (above)" >&2; RC=5; fi
  exit "$RC"
fi

# Work to do: a QUEUE.md row the prompt's step 2 can take, or an open idea-loop PR, whose rows the prompt merges first
# (ADR 0036 item 4). A row is ready when its status starts `open` and it is none of the open rows step 2 cannot
# advance: `needs code` (counted, so the backlog shows), a data or venue check, or an `open (forward)` row before
# the date of its one look ("on or after YYYY-MM-DD").
READY=0 NEEDS_CODE=0
[ -f lab/experiments/QUEUE.md ] && read -r READY NEEDS_CODE < <(awk -F'|' -v today="$(date -u +%F)" '
  /^\| *[0-9]+ *\|/ { s = tolower($(NF-1)); gsub(/^[ *]+/, "", s)
    if (s !~ /^open/) next
    if (s ~ /needs code/) { code++; next }
    if (s ~ /(data|venue) check/) next
    if (s ~ /^open \(forward\)/ && (!match(s, /on or after [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]/) ||
                                    substr(s, RSTART + 12, 10) > today)) next
    n++ }
  END { print n + 0, code + 0 }' lab/experiments/QUEUE.md)
IDEA_PRS=$(gh pr list --state open --json headRefName \
  -q '[.[] | select(.headRefName | startswith("research/local-ideas-"))] | length' 2>/dev/null || echo 0)
echo "== QUEUE.md: $READY ready row(s), $NEEDS_CODE 'needs code' row(s); $IDEA_PRS open idea-loop PR(s)"
if [ "$READY" = 0 ] && [ "${IDEA_PRS:-0}" = 0 ]; then
  echo "== no ready idea in lab/experiments/QUEUE.md (forward rows wait for their look, data checks and 'needs code' rows for a builder) and no open idea-loop PR: nothing to research"
  exit 0
fi

command -v claude >/dev/null || { echo "claude (Claude Code) is not installed in WSL: run ops/pc/wsl_setup.sh" >&2; exit 4; }
PROMPT=$(sed -n '/^## Prompt[[:space:]]*$/,$p' docs/routines/research.md | tail -n +2)
[ -n "$PROMPT" ] || { echo "docs/routines/research.md has no '## Prompt' section" >&2; exit 4; }
PREFACE="You run headless on the owner's PC in WSL (docs/operations/local-pc.md, ADR 0034), in a fresh worktree of origin/develop
at $WORK. ops/pc/research_local.sh runs each research command the prompt names (it runs here and opens the
results PR). A holdout needs HOLDOUT_REVIEW: first run the research-review skill on the pre-registration PR, post
its verdict as a PR comment, and pass that comment's URL. Never run gcloud, ssh, terraform or anything that reads or
changes production. If something needs the owner, open or update an issue and stop.
Before step 1, merge each open PR from the weekly idea loop (branch research/local-ideas-*, ADR 0036) whose
required checks are green (gh pr merge --merge); leave a red one with one comment. QUEUE rows it added are open
rows like any other: before a holdout, the research-review also checks the hypothesis's citation is real."
ALLOWED='Read,Edit,Write,Glob,Grep,Bash(bash ops/pc/research_local.sh:*),Bash(ops/pc/research_local.sh:*),Bash(git:*),Bash(gh pr:*),Bash(gh issue:*),Bash(gh run list:*)'
RC=0
claude -p "$PREFACE

$PROMPT" --max-turns "$MAX_TURNS" --allowedTools "$ALLOWED" --output-format text < /dev/null || RC=$?
exit "$RC"
