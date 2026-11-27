#!/usr/bin/env bash
# Run a research command on the owner's PC (WSL Ubuntu, docs/operations/local-pc.md) and open its results PR: the desk's one
# research runner (ADR 0034; the hosted research.yml was retired in #1801). One commit (lab/results; the PR title is its
# CHANGELOG.md entry), the research rules: every trial lands in lab/results/trials.jsonl, nothing is deleted.
#
# Usage, in WSL from the repo (DESK_REPO, docs/operations/local-pc.md), with the Linux venv DESK_VENV (default ~/.venvs/desk):
#   ops/pc/research_local.sh develop <experiment>
#   ops/pc/research_local.sh reassess                               # live sleeves' forward records vs their backtests
#   ops/pc/research_local.sh ideas [--ideas N]                      # the local model's idea loop (lab/research/local_ideas.py)
#   ops/pc/research_local.sh ratings [--limit N] [--dry-run]         # the nightly ratings (ops/pc/ratings_local.py, #2478):
#                                                                    # pushed to the desk, nothing committed
#   ops/pc/research_local.sh study <study> [args...]               # python -m lab.research.studies.<study> [args]
#   HOLDOUT_REVIEW=<review link> ops/pc/research_local.sh holdout <experiment>
#   NO_PR=1 ops/pc/research_local.sh ...                            # commit on a local branch, push nothing
#
# It runs on the current branch when there is one (a new experiment's .toml committed there), else on
# origin/develop; the results commit goes on a new branch from that ref, and its PR into develop carries both.
# A branch that does not contain origin/develop is refused: merge develop into it first.
#
# A holdout is looked at once, ever (AGENTS.md): it is refused here unless HOLDOUT_REVIEW names the independent
# research-review of its pre-registration. Needs: WSL Ubuntu-24.04 set up by ops/pc/wsl_setup.sh and `gh` logged in.
# It runs in a throwaway worktree of the checkout it is called from and pushes from there.
set -euo pipefail
usage() { echo "usage: ops/pc/research_local.sh <develop|holdout|study> <name> [args...] | reassess | ideas [args...] | ratings [args...]" >&2; exit 2; }
[ $# -ge 1 ] || usage
COMMAND=$1; shift
case "$COMMAND" in develop|holdout|study) [ $# -ge 1 ] || usage; NAME=$1; shift ;; reassess|ideas|ratings) NAME= ;; *) usage ;; esac
[ -z "$NAME" ] || [[ "$NAME" =~ ^[A-Za-z0-9_.-]+$ ]] || { echo "name must match [A-Za-z0-9_.-]+" >&2; exit 2; }
for a in "$@"; do [[ "$a" =~ ^[A-Za-z0-9_./=-]+$ ]] || { echo "arg '$a' must match [A-Za-z0-9_./=-]+" >&2; exit 2; }; done
LOOK=; [ "$COMMAND" = holdout ] && LOOK=1
# A study's own one-time looks are the same: --holdout and --look, and any prefix argparse would accept (--hold).
for a in "$@"; do case "$a" in --h|--ho|--hol*|--l|--lo|--loo*) LOOK=1 ;; esac; done
if [ -n "$LOOK" ] && [ -z "${HOLDOUT_REVIEW:-}" ]; then
  echo "refused: a holdout is looked at once; set HOLDOUT_REVIEW to its research-review link" >&2; exit 3
fi

# The repo's own .venv is a Windows venv on the owner PC; the Linux one lives outside the checkout.
DESK_VENV=${DESK_VENV:-$HOME/.venvs/desk}
# GITDIR is the checkout's own git dir. A worktree made by Windows git (.claude/worktrees/agent-*) has a .git file
# naming a C:/ gitdir that WSL git cannot read (#2768): read it through wslpath, and run every git step against the
# main checkout (ROOT), which WSL git reads. Nothing on disk changes, and no GIT_DIR is exported (#2183).
if ! GITDIR=$(git rev-parse --absolute-git-dir 2>/dev/null); then
  top=$PWD; while [ "$top" != / ] && [ ! -e "$top/.git" ]; do top=$(dirname "$top"); done
  GITDIR=$(sed -n 's/^gitdir: \([A-Za-z]:\/.*\)/\1/p' "$top/.git" 2>/dev/null | tr -d '\r')
  [ -n "$GITDIR" ] && GITDIR=$(wslpath -u "$GITDIR" 2>/dev/null) && git --git-dir="$GITDIR" rev-parse -q --verify HEAD >/dev/null || {
    echo "WSL git cannot read this checkout (a Windows-made worktree?): make it with git worktree add inside WSL, or run from the main checkout" >&2
    exit 2; }
fi
ROOT=$(dirname "$(git --git-dir="$GITDIR" rev-parse --path-format=absolute --git-common-dir)")
STAMP=$(date -u +%Y%m%dT%H%MZ)
BRANCH="research/local-$COMMAND${NAME:+-$NAME}-$STAMP"
CMDLINE="python -m lab $COMMAND $NAME $*"
[ "$COMMAND" = study ] && CMDLINE="python -m lab.research.studies.$NAME $*"
# The idea loop pre-registers its experiments, so its commit carries lab/experiments too (ADR 0036), and the explore
# roster's no-holdout exclusion it writes for each (lab/explore/cohort-*.toml, #2310); never code under lab/explore.
[ "$COMMAND" = ideas ] && CMDLINE="python -m lab.research.local_ideas $*"
# The ratings push to the desk (POST /api/ingest/ratings) and write only under DESK_RATINGS_DIR: nothing to commit.
[ "$COMMAND" = ratings ] && CMDLINE="python ops/pc/ratings_local.py $*"

# The results commit, the same from either path. Runs in the checkout that ran the command. Returns 1 when nothing
# changed, 4 when trials.jsonl was edited, reordered or shrunk rather than appended (ops/pc/trials_guard.py against
# the branch point): then nothing is committed. Called under `||`, so set -e is off here: a failed add or commit (a
# hook, a lock, no identity) returns 5 explicitly, never 1, or the results would be cleaned up as "nothing changed".
commit_results() {
  git status --porcelain lab/results lab/experiments | grep -q . || return 1
  local base
  base=$(mktemp)
  git show HEAD:lab/results/trials.jsonl > "$base" 2>/dev/null || : > "$base"
  if ! python3 ops/pc/trials_guard.py "$base" lab/results/trials.jsonl; then
    rm -f "$base"; echo "refused: lab/results/trials.jsonl is not append-only against the branch point; nothing committed" >&2
    return 4
  fi
  rm -f "$base"
  git add lab/results lab/experiments || return 5
  git add -- ':(glob)lab/explore/cohort-*.toml' 2>/dev/null || :
  # The idea loop stamps a new toml's registered with the local day the run starts (lab/research/local_ideas.py run),
  # and spent_windows refuses a registered before the author date of the toml's first commit: its commit is authored
  # at the run's start, so a run that crosses local midnight is not refused (#3611). Other commands keep git's date.
  local when=()
  [ "$COMMAND" = ideas ] && when=(--date="$START")
  { echo "research: $COMMAND $NAME (local $STAMP)"; echo; tail -n 12 "$1" | cut -c1-200; echo;
    echo "Role: quant-researcher"; echo "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"; } |
    git -c user.name="research-local" -c user.email="research-local@users.noreply.github.com" commit -q "${when[@]}" -F - || return 5
}
open_pr() {
  local body
  body=$(mktemp)
  { echo "Ran \`$CMDLINE\` on the owner PC (WSL Ubuntu, \`ops/pc/research_local.sh\`) at $STAMP; exit $CODE."
    [ -n "${HOLDOUT_REVIEW:-}" ] && echo "Holdout review: $HOLDOUT_REVIEW"
    echo; echo '```'; printf '%s\n' "$OUT" | tail -n 12; echo '```'; echo
    echo "Research rules: AGENTS.md. Trials are appended, never deleted."; echo
    echo "🤖 Generated with [Claude Code](https://claude.com/claude-code)"; } > "$body"
  (cd "$ROOT" && gh pr create --base develop --head "$BRANCH" --title "research: $COMMAND $NAME (local $STAMP)" --body-file "$body")
  rm -f "$body"
}

git -C "$ROOT" fetch -q origin develop
CURRENT=$(git --git-dir="$GITDIR" symbolic-ref -q --short HEAD || true)
REF=refs/remotes/origin/develop
[ -n "$CURRENT" ] && [ "$CURRENT" != develop ] && REF="refs/heads/$CURRENT"
# The results commit branches from REF, and its PR goes into develop: a branch that lacks develop's commits (a checkout
# left on main, an old feature branch) would pin the trials to stale code and conflict in trials.jsonl (2026-11-23).
if ! git --git-dir="$GITDIR" merge-base --is-ancestor refs/remotes/origin/develop "$REF"; then
  echo "refused: ${CURRENT:-this checkout} does not contain origin/develop; merge origin/develop into it, or run from a worktree on origin/develop" >&2
  exit 2
fi

# From Git Bash on Windows: refused; the desk runs from WSL (docs/operations/local-pc.md).
if command -v cygpath >/dev/null 2>&1; then
  echo "run it in WSL: wsl -d Ubuntu-24.04 -- bash -lc 'cd /mnt$(cygpath -u "$ROOT") && ops/pc/research_local.sh ...'" >&2
  exit 2
fi

# Run here, in a throwaway worktree on the new branch, and push from here. The data cache is the main checkout's,
# shared by every worktree; the venv is DESK_VENV.
[ -x "$DESK_VENV/bin/python" ] || { echo "no Linux venv at $DESK_VENV: run ops/pc/wsl_setup.sh or set DESK_VENV" >&2; exit 2; }
WORK=$(mktemp -d)/run
LOG=$(mktemp)
git -C "$ROOT" worktree add -q -b "$BRANCH" "$WORK" "$REF"
# KEEP: results that are not safely committed and pushed are never removed (a lost trial or holdout look, #3530).
KEEP=
trap '[ -n "$KEEP" ] || { git -C "$ROOT" worktree remove --force "$WORK" 2>/dev/null || true; rm -f "$LOG"; }' EXIT
cd "$WORK"
"$DESK_VENV/bin/pip" install -q --require-hashes --no-deps -r requirements-research.lock
START=$(date '+%s %z')  # the run's start in git's own format, with the local offset (commit_results)
set +e
# shellcheck disable=SC2086  # CMDLINE is words (checked against [A-Za-z0-9_./=-] above)
PYTHONUNBUFFERED=1 LAB_CACHE=${LAB_CACHE:-$ROOT/data/cache} $DESK_VENV/bin/$CMDLINE > "$LOG" 2>&1
CODE=$?
set -e
OUT=$(tail -n 12 "$LOG")
printf '%s\n' "$OUT"
RC=0; commit_results "$LOG" || RC=$?
if [ "$RC" = 5 ]; then
  KEEP=1
  echo "the results commit failed (run exit $CODE): kept worktree $WORK on branch $BRANCH, log $LOG; commit and push them from there by hand" >&2
  exit 5
fi
if [ "$RC" != 0 ]; then
  git -C "$ROOT" worktree remove --force "$WORK"; git -C "$ROOT" branch -q -D "$BRANCH"
  [ "$RC" = 4 ] && exit 4
  echo "no change under lab/results (exit $CODE): nothing to commit" >&2
  exit "$CODE"
fi
[ -n "${NO_PR:-}" ] && { echo "committed on local branch $BRANCH (NO_PR set)"; exit "$CODE"; }
if ! git -C "$ROOT" push -q origin "$BRANCH"; then
  KEEP=1
  echo "the push failed (run exit $CODE): the results are committed on local branch $BRANCH, worktree $WORK kept; push it and open the PR by hand" >&2
  exit 6
fi
open_pr
exit "$CODE"
