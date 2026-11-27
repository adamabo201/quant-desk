#!/usr/bin/env bash
# Batch ready PRs into one branch so CI runs once for all of them (owner, 2026-10-30; docs/process/work-as-code.md "Batches").
# GitHub's merge queue is not available to this repository's plan, so this is the merge train by hand:
#   ops/github/batch.sh <name> <pr> [<pr> ...]
# creates `batch/<name>` from origin/develop, merges each PR's head with --no-ff in the order given (a PR that
# conflicts is skipped and named), pushes the branch and prints the `gh pr create` line for one PR into develop.
# When that PR merges on green CI, GitHub marks every included PR merged (their heads are in develop).
# Money-path PRs (ops/review_gates.py MONEY_PATHS) stay out of a batch: each keeps its own risk verdict on its head.
set -euo pipefail
name=${1:?usage: ops/github/batch.sh <name> <pr> [<pr> ...]}; shift
[ $# -gt 0 ] || { echo "usage: ops/github/batch.sh <name> <pr> [<pr> ...]"; exit 2; }
repo=example-owner/polymarket-research-desk
git fetch -q origin
git checkout -q -B "batch/$name" origin/develop
merged=(); skipped=()
for n in "$@"; do
  ref=$(gh api "repos/$repo/pulls/$n" --jq .head.ref)
  git fetch -q origin "$ref"
  if git merge -q --no-ff -m "Merge #$n ($ref) into batch $name" -m "Role: devops-engineer" "origin/$ref" >/dev/null 2>&1; then
    merged+=("#$n")
  else
    git merge --abort; skipped+=("#$n")
  fi
done
echo "merged: ${merged[*]:-none}"; echo "skipped (conflict): ${skipped[*]:-none}"
[ ${#merged[@]} -gt 0 ] || exit 1
git push -q -u origin "batch/$name"
echo "gh pr create --base develop --head batch/$name --title \"Batch $name: ${merged[*]}\" --body \"Batch of ${merged[*]} (ops/github/batch.sh): one CI run for all.\""
