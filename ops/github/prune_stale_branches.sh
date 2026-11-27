#!/usr/bin/env bash
# Find, and with --execute delete, remote branches whose work is finished: merged into develop or main, or the exact
# head of a merged PR. Dry run by default. Never touches main, develop, data, staging, record-hashes, release/*,
# agy/*, archive/* or a branch with an open pull request; unmerged stale branches go only with --include-stale. ops/github/prune_branches.py
# holds the rules (and their tests, ops/tests/test_prune_branches.py); this is the entry point.
#
#   ops/github/prune_stale_branches.sh [--execute] [--include-stale] [--stale-days N] [--protect GLOB] [--json]
#   ops/github/prune_stale_branches.sh --worktrees [--recent-hours H] [--json]   # finished local worktrees; --execute is the owner's
set -euo pipefail
cd "$(dirname "$0")/../.."
exec python3 ops/github/prune_branches.py "$@"
