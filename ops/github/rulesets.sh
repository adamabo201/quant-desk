#!/usr/bin/env bash
# Apply the branch rulesets for main, develop and record-hashes (docs/process/github.md "Rulesets"). Idempotent: an
# existing ruleset with the same name is updated in place. Needs repo admin and a plan that enforces rulesets on
# private repos (the org example-owner is on Team). Usage: ops/github/rulesets.sh [--print]
set -euo pipefail
repo=$(gh repo view --json nameWithOwner -q .nameWithOwner)
ACTIONS=15368   # the GitHub Actions app: only checks it reports satisfy the rule
# Required: `ci` (the aggregate), its four jobs, and the `review-gates` status. The four jobs are listed because `ci`
# only appears once they finish, while a draft's skipped `ci` counts as passing; their check runs exist, queued, from
# the moment a run starts, so a PR just marked ready stays blocked until its suites pass (QA on #128, D1). They are
# skipped on a back-merge, which counts as passing there (its content passed ci on the release PR).

ruleset() {  # name, branch, bypass-actors JSON
  cat <<JSON
{
  "name": "$1",
  "target": "branch",
  "enforcement": "active",
  "conditions": {"ref_name": {"include": ["refs/heads/$2"], "exclude": []}},
  "bypass_actors": $3,
  "rules": [
    {"type": "deletion"},
    {"type": "non_fast_forward"},
    {"type": "pull_request", "parameters": {
      "required_approving_review_count": 0, "dismiss_stale_reviews_on_push": false,
      "require_code_owner_review": false, "require_last_push_approval": false,
      "required_review_thread_resolution": false, "allowed_merge_methods": ["merge"]}},
    {"type": "required_status_checks", "parameters": {
      "strict_required_status_checks_policy": false, "do_not_enforce_on_create": false,
      "required_status_checks": [{"context": "ci", "integration_id": $ACTIONS},
                                 {"context": "suites", "integration_id": $ACTIONS},
                                 {"context": "service", "integration_id": $ACTIONS},
                                 {"context": "ops", "integration_id": $ACTIONS},
                                 {"context": "docker", "integration_id": $ACTIONS},
                                 {"context": "review-gates", "integration_id": $ACTIONS}]}}
  ]
}
JSON
}

# Admins may bypass on main only: the owner's break-glass (docs/decisions/LEDGER.md, trunk step 3 not taken). No routine
# commits to main through it any more: the analyst and forecaster push to the `data` branch (no ruleset, no ci;
# docs/routines/README.md), the product critic is retired and the deploy review runs only on demand (2026-11-12, #2307).
# Removing the bypass is an owner action (docs/process/github.md "Owner actions"): drop ADMINS from the main ruleset here.
ADMINS='[{"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"},
         {"actor_id": 1, "actor_type": "OrganizationAdmin", "bypass_mode": "always"}]'

# The record-hashes branch (#3263, owner decision 2026-11-23): the daily curve hashes that
# .github/workflows/record-hashes.yml appends. Two rulesets, because a bypass actor skips every rule of its ruleset:
# the first refuses a force-push or deletion from anyone, with no bypass at all; the second refuses every push but the
# GitHub Actions app's (that workflow's job token). Nothing here changes the main or develop rulesets.
record_hashes() {  # name, rules JSON, bypass-actors JSON
  cat <<JSON
{
  "name": "$1",
  "target": "branch",
  "enforcement": "active",
  "conditions": {"ref_name": {"include": ["refs/heads/record-hashes"], "exclude": []}},
  "bypass_actors": $3,
  "rules": $2
}
JSON
}
WORKFLOW_ONLY='[{"actor_id": '$ACTIONS', "actor_type": "Integration", "bypass_mode": "always"}]'

apply() {  # name, branch, bypass
  apply_body "$1" "$(ruleset "$1" "$2" "$3")"
}

apply_body() {  # name, body
  local body=$2 id
  if [ "${PRINT:-}" = 1 ]; then echo "$body"; return; fi
  id=$(gh api "repos/$repo/rulesets" -q ".[] | select(.name == \"$1\") | .id")
  if [ -n "$id" ]; then
    printf '%s' "$body" | gh api -X PUT "repos/$repo/rulesets/$id" --input - -q '"updated \(.name) (id \(.id))"'
  else
    printf '%s' "$body" | gh api -X POST "repos/$repo/rulesets" --input - -q '"created \(.name) (id \(.id))"'
  fi
}

[ "${1:-}" = "--print" ] && PRINT=1
apply "main: release PRs + checks" main "$ADMINS"
apply "develop: PRs + checks" develop "[]"
apply_body "record-hashes: append-only" \
  "$(record_hashes "record-hashes: append-only" '[{"type": "deletion"}, {"type": "non_fast_forward"}]' "[]")"
apply_body "record-hashes: workflow pushes only" \
  "$(record_hashes "record-hashes: workflow pushes only" \
     '[{"type": "update", "parameters": {"update_allows_fetch_and_merge": false}}]' "$WORKFLOW_ONLY")"
